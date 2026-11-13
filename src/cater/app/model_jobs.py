"""模型建议 durable 作业队列（plan/ai-integration 阶段 P3.2/P3.4/P3.6，
contracts.md §5）。

状态机（终态不可复活，显式重分析=新作业）::

    pending --acquire(租约)--> running --complete--> succeeded
      |  ^--recover(仅过期租约)--  |--fail_attempt(退避/超限)--> pending/failed
      +--cancel--> cancelled       +--cancel--> cancelled

- **幂等**：缺省键 = 完整规范化上下文（批次/方案版本/fingerprint/候选/
  角色/模式/provider 身份/提示与 schema/提取器/验证器版本/packet 摘要）
  的 sha256；显式同 key 不同上下文 → Conflict，零新作业，绝不悄悄返回
  另一请求的结果；
- **租约**：acquire 原子签发随机 token；complete/fail_attempt 以
  ``UPDATE ... WHERE status='running' AND lease_token=?`` 复核；取消/终态/
  换 token/过期 deadline/过期租约的晚到响应一律 :class:`StaleResponseError`
  ——只追加审计事件，零业务状态变更；
- **模式**：提交与每次执行前都复核 ``ai.mode``；off 零 provider 调用、
  零网络；shadow/assisted 只写作业/提案/审计，绝不改 plan、确认、规则、
  hold 或 outbox（本服务没有任何这些写入口）；
- **重试**：transport/临时故障有限指数退避；坏 schema/越权输出/假引用等
  非重试错误立即 ``suggestion_status='rejected'`` 留痕，绝不重试；
- **provider 调用在 DB 事务/全局锁外**；结果与异常先脱敏（哨兵模式）
  再有界入库；作业执行状态与提案验证状态分列（status /
  suggestion_status）。
"""
from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any, Callable, Optional

from cater.core.model import (
    DOCUMENT_UNDERSTANDING, ISSUE_EXPLANATION, SEMANTIC_REVIEW,
    MODEL_ROLES, PROMPT_VERSIONS, FakeModelProvider, ModelOutputError,
    build_prompt_request, check_evidence_closure, check_output_bounds,
    minimize_bundle, packet_closure, redact_tree, validate_model_output)
from cater.core.model.minimize import MINIMIZER_VERSION
from cater.core.mapping import (ADAPTER_SCHEMA_VERSION, MappingRejectedError,
                                build_standard_records, profile_catalog_digest,
                                validate_mapping)

from .db import Database
from .errors import ValidationError
from .util import new_id, parse_utc, sha256_text, utc_now

JOB_STATUSES = ("pending", "running", "succeeded", "failed", "cancelled")
# pending_record = 结果已权威落库、提案发布尚未完成的明确中间态
# （可恢复：重启只补发布，绝不重调模型、绝不复活终态）。
SUGGESTION_STATUSES = ("none", "pending_record", "recorded", "rejected")
JOB_ROLES = MODEL_ROLES

MAX_INPUT_BYTES = 262_144
MAX_RESULT_BYTES = 131_072
BACKOFF_BASE_SECONDS = 5
BACKOFF_MAX_SECONDS = 300


class ModelJobError(ValidationError):
    """作业操作非法（模式 off、终态、缺依赖等）。"""


class ModelJobConflict(ModelJobError):
    """幂等键冲突：同 key 不同上下文，零新作业。"""


class StaleResponseError(ModelJobError):
    """晚到/过期/越权响应：只追加审计，零业务状态变更。"""


def _canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _json(text: Any, default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


def _row(row) -> Optional[dict]:
    return dict(row) if row is not None else None


def _profile_catalog_digest() -> str:
    """已实现 profile 语义目录摘要（完整幂等版本绑定的一部分）。"""
    try:
        return profile_catalog_digest()
    except Exception:  # 目录不可用时绝不静默降级为无版本
        return "catalog-unavailable"


def _clamp_text(value: Any, limit: int = 200) -> str:
    """metadata/错误文本统一有界字符串化（ logger/事件/CLI 出口同约束）。"""
    text = str(value if value is not None else "")
    return text if len(text) <= limit else text[:limit] + "…[truncated]"


def _clamp_int(value: Any, *, limit: int = 10**12) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(number, limit))


class ModelJobService:
    """SQLite 持久模型作业队列 + shadow/assisted 建议接线。"""

    def __init__(self, db: Database, *, provider=None, batches=None,
                 proposal_store=None, registry=None, logger=None,
                 mode_provider: Optional[Callable[[], str]] = None,
                 clock: Optional[Callable[[], str]] = None,
                 max_attempts: int = 3, lease_seconds: int = 60,
                 max_running: int = 2, deadline_seconds: int = 300) -> None:
        self.db = db
        self.provider = provider if provider is not None \
            else FakeModelProvider()
        self.batches = batches
        self.proposal_store = proposal_store
        self.registry = registry
        self.logger = logger
        self._mode_provider = mode_provider or (lambda: "off")
        # 统一注入时钟：provider 返回后完成路径重新读时钟，绝不沿用
        # pump 入口时间（长调用/时钟推进下 deadline/lease 判定失真）。
        self._clock = clock or utc_now
        self.max_attempts = int(max_attempts)
        self.lease_seconds = int(lease_seconds)
        self.max_running = int(max_running)
        self.deadline_seconds = int(deadline_seconds)

    # ------------------------------------------------------------------
    # mode
    # ------------------------------------------------------------------
    def current_mode(self) -> str:
        mode = str(self._mode_provider() or "off").strip().lower()
        return mode if mode in ("off", "shadow", "assisted") else "off"

    def _require_mode_on(self, action: str) -> str:
        mode = self.current_mode()
        if mode == "off":
            raise ModelJobError(
                f"ai.mode=off，禁止{action}：零 provider 调用、零网络"
                "（显式 set-mode shadow/assisted 并留理由后才可用）")
        return mode

    # ------------------------------------------------------------------
    # 提交（幂等 + 最小化 packet + 秘密扫描）
    # ------------------------------------------------------------------
    def _submit(self, *, role: str, actor: str, mode: Optional[str],
                packet: dict, redactions: int,
                idempotency_key: Optional[str],
                context: dict,
                batch_id=None, plan_id=None, plan_fingerprint=None,
                plan_version=None, candidate_key=None, task_id=None,
                bundle_id=None, bundle_digest=None,
                evidence_index: Optional[dict]) -> dict:
        if role not in JOB_ROLES:
            raise ModelJobError(f"未知作业角色：{role!r}")
        if not isinstance(actor, str) or not actor.strip():
            raise ModelJobError("必须提供真实 actor")
        # 模式权威永远来自当前全局 ai.mode：调用者传入的 mode 不能提升
        # 权限，也不能把 shadow 请求伪装成 assisted（P3 初审§1）。
        current_mode = self._require_mode_on("提交模型作业")
        if mode is None:
            effective_mode = current_mode
        else:
            effective_mode = str(mode).strip().lower()
            if effective_mode != current_mode:
                raise ModelJobError(
                    f"请求模式 {effective_mode!r} 与当前全局模式 "
                    f"{current_mode!r} 不一致：模式只能由全局设置提升"
                    "（显式 set-mode 并留审计理由），调用者参数不得"
                    "越权或伪装")
        context = dict(context)
        context.update({
            "role": role, "mode": effective_mode,
            "provider_id": str(getattr(self.provider, "provider_id", "fake")),
            "model_id": str(getattr(self.provider, "model_id", "unknown")),
            "provider_revision": str(
                getattr(self.provider, "revision", "") or ""),
            "prompt_version": int(PROMPT_VERSIONS[role]),
            "validator_version": _validator_version(),
            "extractor_version": _extractor_version(),
            "minimizer_version": int(MINIMIZER_VERSION),
            "adapter_version": int(ADAPTER_SCHEMA_VERSION),
            "profile_catalog_digest": _profile_catalog_digest(),
        })
        context_json = _canonical(context)
        key = idempotency_key or ("ai:" + sha256_text(context_json))
        packet_json = json.dumps(packet, ensure_ascii=False,
                                 sort_keys=True, default=str)
        if len(packet_json.encode("utf-8")) > MAX_INPUT_BYTES:
            raise ModelJobError(
                f"最小化 packet 超上限 {MAX_INPUT_BYTES} 字节，拒绝提交"
                "（闭包过大必须显式拆分，绝不截断后宣称完整）")
        now = self._clock()
        deadline = _shift(now, self.deadline_seconds)
        index_json = json.dumps(
            {k: sorted(v) for k, v in (evidence_index or {}).items()},
            ensure_ascii=False, sort_keys=True)
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT id, idempotency_context FROM model_jobs"
                " WHERE idempotency_key = ?", (key,)).fetchone()
            if existing is not None:
                if str(existing["idempotency_context"]) == context_json:
                    # 幂等：同 key 同上下文（默认键=上下文哈希，天然如此）
                    # 返回既有作业，零新作业零新事件。
                    return self.get(str(existing["id"]))
                raise ModelJobConflict(
                    f"幂等键 {key!r} 已用于不同提交上下文"
                    "（同 key 不同 context = Conflict，零新作业）："
                    "请更换显式键或复用原作业")
            conn.execute(
                """
                INSERT INTO model_jobs (
                    id, idempotency_key, idempotency_context, role, mode,
                    status, suggestion_status, batch_id, plan_id,
                    plan_fingerprint, plan_version, candidate_key, task_id,
                    bundle_id, bundle_digest, provider_id, model_id,
                    model_revision, prompt_version, input_json, input_digest,
                    input_complete, redactions, evidence_index_json,
                    attempts, max_attempts, run_after, deadline_at,
                    created_by, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', 'none', ?, ?, ?, ?, ?,
                          ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?,
                          ?, ?, ?)
                """,
                (new_id("job"), key, context_json, role, effective_mode,
                 batch_id, plan_id, plan_fingerprint, plan_version,
                 candidate_key, task_id, bundle_id, bundle_digest,
                 str(getattr(self.provider, "provider_id", "fake")),
                 str(getattr(self.provider, "model_id", "unknown")),
                 int(PROMPT_VERSIONS[role]), packet_json,
                 sha256_text(packet_json),
                 1 if packet.get("complete") else 0, int(redactions),
                 index_json, self.max_attempts, now, deadline,
                 actor.strip(), now, now),
            )
            conn.execute(
                "INSERT INTO model_job_events (job_id, action, actor,"
                " detail_json, created_at) VALUES (?, 'created', ?, ?, ?)",
                (self._last_job_id(conn), actor.strip(),
                 json.dumps({"role": role, "mode": effective_mode,
                             "idempotency_key": key,
                             "input_complete": bool(packet.get("complete")),
                             "redactions": int(redactions)},
                            ensure_ascii=False), now),
            )
        job = self.get(_row(self.db.fetchone(
            "SELECT id FROM model_jobs WHERE idempotency_key = ?",
            (key,)))["id"])
        if self.logger:
            self.logger.info("model_job_created", job_id=job["id"], role=role,
                             mode=effective_mode, batch_id=batch_id,
                             candidate_key=candidate_key, actor=actor)
        return job

    @staticmethod
    def _last_job_id(conn) -> str:
        return str(conn.execute(
            "SELECT id FROM model_jobs ORDER BY created_at DESC, id DESC"
            " LIMIT 1").fetchone()[0])

    def submit_document_understanding(self, *, batch_id: str,
                                      plan_id: str, candidate_key: str,
                                      actor: str,
                                      mode: Optional[str] = None,
                                      idempotency_key: Optional[str] = None,
                                      ) -> dict:
        """应用绑定提交：服务端权威推导 bundle + 票域（P3 初审§4）。

        调用者只给批次/方案/候选 ID；证据束与授权白名单由服务端从当前
        可信 plan/候选/资产 hash 推导，packet 只含授权闭包。调用者不得
        自带 bundle/allowed_ids（探索入口与应用绑定入口分离，
        :meth:`_submit_document_understanding_packet` 仅供内部路由）。
        """
        self._require_mode_on("提交模型作业")  # 模式闸先于任何解析
        resolved = self.authorized_scope_for_candidate(
            batch_id=batch_id, plan_id=plan_id, candidate_key=candidate_key)
        if not resolved["scope"].get("region_ids"):
            # ADV-1B：服务端票域为空 = 拒绝全部访问，绝不创建作业
            # （显式空授权不得走到 provider 调用后再拒）。
            raise ModelJobError(
                "服务端票域白名单为空：未知归属不自动扩大到整个文件，"
                "拒绝提交（零 provider 调用），待人工确认票域")
        return self._submit_document_understanding_packet(
            bundle=resolved["bundle"], actor=actor, mode=mode,
            batch_id=batch_id, plan_id=plan_id,
            plan_fingerprint=str(resolved["plan"]["source_fingerprint"]),
            plan_version=int(resolved["plan"]["version"]),
            candidate_key=candidate_key,
            idempotency_key=idempotency_key,
            allowed_source_ids=set(resolved["scope"]["source_ids"]),
            allowed_region_ids=set(resolved["scope"]["region_ids"]))

    def _submit_document_understanding_packet(self, *, bundle, actor: str,
                                      mode: Optional[str] = None,
                                      batch_id: Optional[str] = None,
                                      plan_id: Optional[str] = None,
                                      plan_fingerprint: Optional[str] = None,
                                      plan_version: Optional[int] = None,
                                      candidate_key: Optional[str] = None,
                                      idempotency_key: Optional[str] = None,
                                      allowed_source_ids: Optional[set] = None,
                                      allowed_region_ids: Optional[set] = None,
                                      ) -> dict:
        """packet 级提交（私有）：bundle/allowed_ids 必须由服务端推导后
        传入（route_candidate 内部），外部调用请用 id-based 公开入口。

        ADV-1A/1B 纵深防线：批次绑定的文档理解作业必须带非空服务端
        授权集；显式空 region 集 = 拒绝全部访问，提交即拒（零调用）。
        """
        if batch_id and not allowed_region_ids:
            raise ModelJobError(
                "批次绑定提交缺服务端 region 授权（显式空集=拒绝全部"
                "访问）：拒绝提交，零 provider 调用")
        packet = minimize_bundle(
            bundle, allowed_source_ids=allowed_source_ids,
            allowed_region_ids=allowed_region_ids)
        packet, redactions = redact_tree(packet)
        closure = packet_closure(packet)
        closure["source_shas"] = sorted({
            str(source.sha256) for source in bundle.sources
            if str(source.sha256 or "").strip()})
        context = {
            "batch_id": batch_id, "plan_id": plan_id,
            "plan_fingerprint": plan_fingerprint,
            "plan_version": plan_version, "candidate_key": candidate_key,
            "bundle_id": bundle.bundle_id, "bundle_digest": bundle.digest(),
            "packet_digest": packet["digest"],
        }
        return self._submit(
            role=DOCUMENT_UNDERSTANDING, actor=actor, mode=mode,
            packet=packet, redactions=redactions,
            idempotency_key=idempotency_key, context=context,
            batch_id=batch_id, plan_id=plan_id,
            plan_fingerprint=plan_fingerprint, plan_version=plan_version,
            candidate_key=candidate_key,
            bundle_id=bundle.bundle_id, bundle_digest=bundle.digest(),
            evidence_index=closure)

    def submit_issue_explanation(self, *, task_id: str, issues: list,
                                 actor: str, mode: Optional[str] = None,
                                 idempotency_key: Optional[str] = None,
                                 ) -> dict:
        """提交问题解释作业（纯旁路建议，绝不写 task_issues）。"""
        snapshot = []
        for index, issue in enumerate(list(issues)[:200]):
            if not isinstance(issue, dict):
                raise ModelJobError(f"issues[{index}] 必须是对象")
            snapshot.append({
                "code": str(issue.get("code") or "")[:120],
                "record_key": str(issue.get("record_key") or "")[:200],
                "field": str(issue.get("field") or "")[:120],
                "message": str(issue.get("message") or "")[:1000],
                "blocking": bool(issue.get("blocking")),
                "required_action": str(issue.get("required_action") or "")[:500],
            })
        if not snapshot:
            raise ModelJobError("issues 快照不能为空")
        packet, redactions = redact_tree({"task_id": task_id,
                                          "issues": snapshot})
        context = {"task_id": task_id,
                   "issues_digest": sha256_text(_canonical(snapshot))}
        return self._submit(
            role=ISSUE_EXPLANATION, actor=actor, mode=mode, packet=packet,
            redactions=redactions, idempotency_key=idempotency_key,
            context=context, task_id=task_id,
            evidence_index={"evidence_ids": set(), "region_ids": set(),
                            "source_ids": set()})

    def submit_semantic_review(self, *, bundle, focus: str, actor: str,
                               mode: Optional[str] = None,
                               idempotency_key: Optional[str] = None,
                               allowed_source_ids: Optional[set] = None,
                               allowed_region_ids: Optional[set] = None,
                               ) -> dict:
        """旁路语义抽检：结果只记录与评测，永不进入业务路径。"""
        packet = minimize_bundle(
            bundle, allowed_source_ids=allowed_source_ids,
            allowed_region_ids=allowed_region_ids)
        packet, redactions = redact_tree(packet)
        closure = packet_closure(packet)
        context = {"focus": str(focus)[:200],
                   "bundle_id": bundle.bundle_id,
                   "bundle_digest": bundle.digest(),
                   "packet_digest": packet["digest"]}
        return self._submit(
            role=SEMANTIC_REVIEW, actor=actor, mode=mode, packet=packet,
            redactions=redactions, idempotency_key=idempotency_key,
            context=context, bundle_id=bundle.bundle_id,
            bundle_digest=bundle.digest(), evidence_index=closure)

    # ------------------------------------------------------------------
    # 路由（P3.4：已审核规则优先，未知/歧义才建议；模型不是规则裁判）
    # ------------------------------------------------------------------
    def authorized_scope_for_candidate(self, *, batch_id: str,
                                       plan_id: str,
                                       candidate_key: str) -> dict:
        """当前 plan/候选 + 实际资产 → (bundle, scope, manifest, candidate)。

        scope 含服务端 region 白名单（与提交/登记/stage/confirm/重放同一条
        推导路径）；单工作簿票约束同 P2 stage（恰好 1 个工作簿）。
        """
        plan = self.batches.require_plan(plan_id)
        if str(plan["batch_id"]) != batch_id:
            raise KeyError(plan_id)
        preview = json.loads(str(plan["preview_json"]))
        candidate = next(
            (c for c in preview.get("candidates", [])
             if str(c.get("candidate_id")) == candidate_key), None)
        if candidate is None:
            raise ModelJobError(f"候选 {candidate_key!r} 不在当前方案中")
        from cater.core.mapping import authorized_ticket_scope
        bundle, manifest = self._load_candidate_bundle(batch_id, candidate)
        scope = authorized_ticket_scope(bundle, candidate)
        return {"bundle": bundle, "scope": scope, "manifest": manifest,
                "candidate": candidate, "plan": plan}

    def _load_candidate_bundle(self, batch_id: str, candidate: dict):
        from pathlib import Path
        from cater.core.evidence import extract_workbook
        from .util import sha256_file
        refs = [r for r in candidate.get("source_refs") or []
                if str(r.get("sha256") or "").strip()]
        if not refs:
            raise ModelJobError("候选未引用任何材料资产")
        bundles: list = []
        manifest: list[str] = []
        for ref in refs:
            sha = str(ref["sha256"]).strip().lower()
            asset = self.db.fetchone(
                "SELECT filename, path FROM batch_assets"
                " WHERE batch_id = ? AND sha256 = ?", (batch_id, sha))
            if asset is None:
                raise ModelJobError("候选引用的材料不在批次资产中")
            path = Path(str(asset["path"]))
            if not path.is_file() or sha256_file(path) != sha:
                raise ModelJobError(
                    f"批次材料 {asset['filename']} 校验失败（缺失或被篡改）")
            bundle = extract_workbook(str(path), filename=str(asset["filename"]))
            if not bundle.coverage.get("complete"):
                raise ModelJobError(f"{asset['filename']}: 证据束不完整")
            bundles.append(bundle)
            manifest.append(sha)
        if len(bundles) != 1:
            raise ModelJobError(
                f"候选工作簿数量 {len(bundles)}（首版只支持恰好 1 个）")
        return bundles[0], sorted(manifest)

    def route_candidate(self, *, batch_id: str, candidate_key: str,
                        actor: str, mode: Optional[str] = None,
                        idempotency_key: Optional[str] = None) -> dict:
        """规则优先路由：唯一已启用规则命中不调用模型；0/多匹配才建议。

        profile 钉死的规则**不得**因"候选没有 profile"被跳过（P3 初审§5）：
        由 :func:`detect_profiles` 从可信证据束的结构前件（受控别名表 +
        kit 费用 label 词表）确定可实例化 profile 集合，再逐规则判定
        ``applies_to.profile ∈ 检出集合``。不猜 profile、不放宽规则约束。
        模型意见绝不改写规则匹配条件、绝不充当多匹配胜出决定；已知唯一
        规则在 off/模型故障时仍返回 rule_matched（零模型作业/调用）。
        """
        if self.registry is None or self.batches is None:
            raise ModelJobError("服务未配置 registry/batches，不能路由")
        batch = self.batches.require_batch(batch_id)
        if batch["status"] != "open":
            raise ModelJobError(
                f"批次状态 {batch['status']} 不允许模型建议路由")
        plan = self.batches.require_plan(str(batch["current_plan_id"]))
        resolved = self.authorized_scope_for_candidate(
            batch_id=batch_id, plan_id=str(plan["id"]),
            candidate_key=candidate_key)
        candidate = resolved["candidate"]
        scope = resolved["scope"]
        from cater.core.mapping import detect_profiles
        from .mapping_confirm import _candidate_conditions
        from .registry import rule_applies
        detected = detect_profiles(resolved["bundle"])
        conditions = _candidate_conditions(candidate)
        kind = str(candidate.get("kind") or "unknown")
        # 逐规则受控匹配：profile 钉死的规则要求可信源可实例化该 profile。
        rules = []
        for rule in self.registry.list_rules(status="enabled"):
            applies = rule.get("applies_to") or {}
            pinned = applies.get("profile")
            if pinned is not None and pinned not in detected:
                continue
            if rule_applies(rule, kind=kind, profile=pinned,
                            conditions=conditions) is None:
                rules.append(rule)
        if len(rules) == 1:
            # 规则命中路径与模式无关：off/模型故障下已知唯一规则仍零调用返回。
            return {"action": "rule_matched", "model_calls": 0,
                    "rule": f"{rules[0]['rule_key']}@{rules[0]['version']}"}
        if not scope.get("region_ids"):
            return {"action": "scope_pending", "model_calls": 0,
                    "rules_considered": len(rules),
                    "reason": "服务端票域白名单为空：未知归属不自动扩大"
                              "到整个文件，待人工确认票域"}
        job = self._submit_document_understanding_packet(
            bundle=resolved["bundle"], actor=actor, mode=mode,
            batch_id=batch_id, plan_id=str(plan["id"]),
            plan_fingerprint=str(plan["source_fingerprint"]),
            plan_version=int(plan["version"]),
            candidate_key=candidate_key,
            idempotency_key=idempotency_key,
            allowed_source_ids=set(scope.get("source_ids") or []),
            allowed_region_ids=set(scope.get("region_ids") or []))
        return {"action": "suggested", "model_calls": 0,
                "rules_considered": len(rules),
                "ambiguous_rules": len(rules) > 1,
                "job_id": job["id"],
                "job_status": job["status"],
                "scope_regions": len(scope.get("region_ids") or [])}

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def get(self, job_id: str) -> dict:
        row = _row(self.db.fetchone(
            "SELECT * FROM model_jobs WHERE id = ?", (job_id,)))
        if row is None:
            raise KeyError(job_id)
        return self._decode(row)

    def maybe_get(self, job_id: str) -> Optional[dict]:
        row = _row(self.db.fetchone(
            "SELECT * FROM model_jobs WHERE id = ?", (job_id,)))
        return self._decode(row) if row is not None else None

    def list_jobs(self, *, status: Optional[str] = None,
                  role: Optional[str] = None,
                  batch_id: Optional[str] = None,
                  limit: int = 100) -> list[dict]:
        sql = "SELECT * FROM model_jobs"
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if role:
            clauses.append("role = ?")
            params.append(role)
        if batch_id:
            clauses.append("batch_id = ?")
            params.append(batch_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at, id LIMIT ?"
        params.append(max(1, min(int(limit), 500)))
        return [self._decode(dict(row))
                for row in self.db.fetchall(sql, params)]

    def events(self, job_id: str) -> list[dict]:
        return [dict(row) for row in self.db.fetchall(
            "SELECT * FROM model_job_events WHERE job_id = ? ORDER BY id",
            (job_id,))]

    def usage_summary(self) -> dict:
        rows = self.db.fetchall(
            "SELECT role, status, COUNT(*) AS n, COALESCE(SUM(tokens_used),0)"
            " AS tokens, COALESCE(SUM(latency_ms),0) AS latency"
            " FROM model_jobs GROUP BY role, status")
        by_status: dict[str, int] = {}
        tokens_total = 0
        for row in rows:
            by_status[str(row["status"])] = by_status.get(
                str(row["status"]), 0) + int(row["n"])
            tokens_total += int(row["tokens"])
        return {"jobs": by_status, "tokens_total": tokens_total,
                "by_role_status": [dict(row) for row in rows]}

    @staticmethod
    def _decode(row: dict) -> dict:
        row = dict(row)
        row["input"] = _json(row.pop("input_json", None), {})
        row["evidence_index"] = _json(row.pop("evidence_index_json", None), {})
        row["result"] = _json(row.pop("result_json", None), None)
        row["reject_reasons"] = _json(row.pop("reject_reasons_json", None), None)
        row["error"] = _json(row.pop("error_json", None), None)
        return row

    # ------------------------------------------------------------------
    # 租约与执行（provider 调用在事务/锁外）
    # ------------------------------------------------------------------
    def acquire(self, owner: str, *, now: Optional[str] = None,
                lease_seconds: Optional[int] = None) -> Optional[dict]:
        """原子获取下一个到期 pending 作业（并发上限 max_running）。

        计数与 claim 在**同一** BEGIN IMMEDIATE 事务内复核：两进程并发
        时第二个事务在计数处即被串行化，绝不在 count 之后双取作业。
        """
        now = now or self._clock()
        token = secrets.token_hex(16)
        expires = _shift(now, lease_seconds or self.lease_seconds)
        with self.db.transaction() as conn:
            running = int(conn.execute(
                "SELECT COUNT(*) FROM model_jobs"
                " WHERE status = 'running'").fetchone()[0])
            if running >= self.max_running:
                return None
            row = conn.execute(
                "SELECT id FROM model_jobs WHERE status = 'pending'"
                " AND run_after <= ? AND deadline_at > ?"
                " ORDER BY created_at, id LIMIT 1", (now, now)).fetchone()
            if row is None:
                return None
            cursor = conn.execute(
                """
                UPDATE model_jobs
                   SET status = 'running', lease_owner = ?, lease_token = ?,
                       lease_expires_at = ?, started_at = COALESCE(started_at, ?),
                       updated_at = ?
                 WHERE id = ? AND status = 'pending'
                """,
                (owner, token, expires, now, now, str(row["id"])),
            )
            if cursor.rowcount != 1:
                return None  # 并发抢走：绝无双租约
            conn.execute(
                "INSERT INTO model_job_events (job_id, action, actor,"
                " detail_json, created_at) VALUES (?, 'leased', ?, ?, ?)",
                (str(row["id"]), owner,
                 json.dumps({"lease_expires_at": expires},
                            ensure_ascii=False), now))
        job = self.get(str(row["id"]))
        job["_lease_token"] = token
        return job

    def _preflight_job(self, job: dict, *, now: str) -> None:
        """调 provider 前复核：批次/当前 plan/fingerprint/资产 hash。

        撤销或漂移任务不再发送旧 packet（P3 初审§4）；任何不符由调用方
        转入受控拒绝（一致终态 + 审计），绝不"先调用 provider 再拒绝"。
        """
        if not job.get("batch_id"):
            return  # 非批次绑定作业（旁路）无漂移面
        batch = self.batches.require_batch(str(job["batch_id"])) \
            if self.batches is not None else None
        if batch is None:
            raise ModelJobError("批次绑定作业无批次服务：拒绝执行")
        if batch["status"] != "open":
            raise ModelJobError(
                f"批次状态 {batch['status']} 已变化：旧 packet 不再发送")
        if str(batch.get("current_plan_id")) != str(job.get("plan_id")):
            raise ModelJobError("方案已更新：旧 plan 作业不再执行")
        if self.batches is not None:
            plan = self.batches.get_plan(str(job.get("plan_id")))
            if plan is None:
                raise ModelJobError("作业绑定方案不存在：拒绝执行")
            if job.get("plan_fingerprint") and \
                    str(plan.get("source_fingerprint")) != \
                    str(job["plan_fingerprint"]):
                raise ModelJobError("方案 fingerprint 漂移：旧来源响应不执行")
            if job.get("plan_version") and \
                    int(plan.get("version") or 0) != int(job["plan_version"]):
                raise ModelJobError("方案版本漂移：旧来源响应不执行")
        for sha in sorted((job.get("evidence_index") or {})
                          .get("source_shas") or []):
            asset = self.db.fetchone(
                "SELECT filename, path FROM batch_assets"
                " WHERE batch_id = ? AND sha256 = ?",
                (str(job["batch_id"]), str(sha)))
            from pathlib import Path as _Path
            from .util import sha256_file
            asset_path = _Path(str(asset["path"])) if asset is not None \
                else None
            if asset is None or not asset_path.is_file() \
                    or sha256_file(asset_path) != str(sha):
                raise ModelJobError(
                    f"批次材料 {asset['filename'] if asset else sha} 缺失或"
                    "被篡改：拒绝发送旧 packet")

    def _drift_reject(self, job_id: str, *, error: Exception, actor: str,
                      now: str) -> dict:
        """漂移/坏源任务：一致终态 + 审计，零 provider 调用后果。"""
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE model_jobs
                   SET status = 'failed',
                       error_json = ?, suggestion_status = 'rejected',
                       lease_owner = NULL, lease_token = NULL,
                       lease_expires_at = NULL, finished_at = ?, updated_at = ?
                 WHERE id = ? AND status = 'running'
                """,
                (json.dumps({"type": type(error).__name__,
                             "code": "source_or_plan_drift",
                             "message": _clamp_text(error, 500)},
                            ensure_ascii=False), now, now, job_id),
            )
            if cursor.rowcount == 1:
                conn.execute(
                    "INSERT INTO model_job_events (job_id, action, actor,"
                    " detail_json, created_at) VALUES (?, 'drift_rejected',"
                    " ?, ?, ?)",
                    (job_id, actor, json.dumps(
                        {"code": "source_or_plan_drift",
                         "message": _clamp_text(error, 500)},
                        ensure_ascii=False), now))
        return self.get(job_id)

    def pump(self, *, owner: str = "worker", limit: Optional[int] = None,
             now: Optional[str] = None) -> dict:
        """执行到期作业：off 模式零调用；每步执行前复核模式。

        provider 返回后 complete/fail_attempt 用**当时真实时钟**判定
        租约/deadline（绝不沿用本入口 now）；发布扫尾补完 pending_record。
        """
        now = now or self._clock()
        if self.current_mode() == "off":
            return {"mode": "off", "processed": [], "provider_calls": 0}
        self.expire_deadlines(now)
        self.recover_expired_leases(now)
        published = self.publish_pending_records(now=now)
        processed: list[str] = []
        calls = 0
        while limit is None or len(processed) < int(limit):
            if self.current_mode() == "off":
                break  # 执行中途切 off：立即停止调用 provider
            job = self.acquire(owner, now=now)
            if job is None:
                break
            token = job.pop("_lease_token")
            try:
                self._preflight_job(job, now=now)
            except (ModelJobError, KeyError) as exc:
                self._drift_reject(job["id"], error=exc, actor=owner,
                                   now=self._clock())
                continue
            calls += 1
            try:
                response = self._call_provider(job)
            except Exception as exc:  # transport/临时故障：有限退避重试
                try:
                    self.fail_attempt(job["id"], token, error=exc,
                                      actor=owner)
                except StaleResponseError:
                    pass  # 调用期间租约/deadline 已过期：恢复流程处理
            else:
                try:
                    self.complete(job["id"], token, response=response,
                                  actor=owner)
                except StaleResponseError:
                    pass  # 过期/取消发生在调用期间：结果已零写入并留审计
                else:
                    processed.append(job["id"])
        return {"mode": self.current_mode(), "processed": processed,
                "provider_calls": calls, "published": published}

    def _call_provider(self, job: dict):
        request = build_prompt_request(
            role=job["role"], minimized=job["input"],
            constraints={
                "bundle_id": job.get("bundle_id") or "",
                "bundle_digest": job.get("bundle_digest") or "",
                "source_ids": list(
                    (job.get("evidence_index") or {}).get("source_ids") or []),
            })
        return self.provider.complete(request)

    # ------------------------------------------------------------------
    # 完成 / 失败 / 取消（同一组原子条件 + token 复核）
    # ------------------------------------------------------------------
    def _guarded_update(self, job_id: str, lease_token: Optional[str], *,
                        now: str, action: str, actor: str = "system",
                        detail: Optional[dict] = None) -> dict:
        """按 (status='running', lease_token) 原子复核后由调用方继续。

        晚到/换 token/取消/终态：只追加审计事件并抛 StaleResponseError，
        零业务状态变更。
        """
        job = self.maybe_get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job["status"] != "running":
            self._event(job_id, "late_response_discarded", actor,
                        {"action": action, "status": job["status"]}, now)
            raise StaleResponseError(
                f"作业 {job_id} 状态为 {job['status']}（非 running），"
                f"{action} 被拒绝：晚到响应只留审计，零业务状态变更")
        if lease_token is None or job.get("lease_token") != lease_token:
            self._event(job_id, "lease_token_mismatch", actor,
                        {"action": action}, now)
            raise StaleResponseError(
                f"作业 {job_id} 租约 token 不匹配，{action} 被拒绝")
        expires = parse_utc(str(job.get("lease_expires_at") or ""))
        if expires is not None and expires <= parse_utc(now):
            # 等于截止也视为过期（与落库 SQL 条件一致的有界规则）。
            self._event(job_id, "late_response_discarded", actor,
                        {"action": action, "reason": "lease_expired"}, now)
            raise StaleResponseError(
                f"作业 {job_id} 租约已过期（含边界等于），{action} 被拒绝"
                "（由恢复流程处理）")
        return job

    def complete(self, job_id: str, lease_token: str, *, response, now=None,
                 actor: str = "system") -> dict:
        """完成执行：有界检查先行，结果权威落库，提案幂等发布。

        - **时钟**：``now`` 缺省取完成时刻真实时钟（绝不沿用 pump 入口
          时间）；租约/deadline 终判在落库 SQL 条件内（
          ``lease_expires_at > now AND deadline_at > now``，等于即过期）。
        - **有界**：原始 payload 先做预算结构检查（深度/键数/条目/
          字符），超限只留有界摘要与原因，绝不递归转换/脱敏/序列化
          无界响应（P3 初审§6）。
        - **原子权威**：校验通过的结果在同一事务内置
          ``suggestion_status='pending_record'``（document_understanding）
          或 'recorded'（旁路角色）；提案发布见
          :meth:`publish_suggestion`（可恢复、幂等、不重调模型）。
        """
        now = now or self._clock()
        job = self._guarded_update(job_id, lease_token, now=now,
                                   action="complete", actor=actor)
        # 1) 有界结构检查先于任何递归转换/脱敏/序列化。
        bounds_errors = check_output_bounds(response.payload)
        if bounds_errors:
            self._reject_suggestion(
                job_id, lease_token,
                reasons=[f"输出越界：{item}" for item in bounds_errors[:8]],
                result={"unbounded": True,
                        "digest": sha256_text(_clamp_text(response.payload,
                                                          4000))},
                redactions=0, now=now, actor=actor)
            return self.get(job_id)
        payload, redactions = redact_tree(dict(response.payload))
        result_json = json.dumps(payload, ensure_ascii=False,
                                 sort_keys=True, default=str)
        if len(result_json.encode("utf-8")) > MAX_RESULT_BYTES:
            self._reject_suggestion(job_id, lease_token,
                                    reasons=["结果超字节上限：拒绝入库"
                                             "（有界解析防线）"],
                                    result={"oversize_bytes":
                                            len(result_json.encode("utf-8"))},
                                    redactions=redactions,
                                    now=now, actor=actor)
            return self.get(job_id)

        server_proposal_id = new_id("prop") \
            if job["role"] == DOCUMENT_UNDERSTANDING else None
        try:
            validated = validate_model_output(
                job["role"], payload, server_proposal_id=server_proposal_id)
        except ModelOutputError as exc:
            self._reject_suggestion(job_id, lease_token,
                                    reasons=list(exc.reasons), result=payload,
                                    redactions=redactions, now=now, actor=actor)
            return self.get(job_id)

        if job["role"] == DOCUMENT_UNDERSTANDING:
            missing = check_evidence_closure(
                validated["proposal"],
                evidence_ids=set(job["evidence_index"].get("evidence_ids")),
                region_ids=set(job["evidence_index"].get("region_ids")),
                source_ids=set(job["evidence_index"].get("source_ids")))
            if missing:
                self._reject_suggestion(
                    job_id, lease_token,
                    reasons=[f"假引用/闭包越界：{item}" for item in missing[:8]],
                    result=payload, redactions=redactions, now=now, actor=actor)
                return self.get(job_id)

        # 旁路角色直接 recorded；文档理解进入可恢复中间态 pending_record。
        suggestion_status = "pending_record" \
            if job["role"] == DOCUMENT_UNDERSTANDING else "recorded"
        if job["role"] in (ISSUE_EXPLANATION, SEMANTIC_REVIEW):
            validated["bypass"] = validated.get("bypass", False) \
                or job["role"] == SEMANTIC_REVIEW
        result_json = json.dumps({"validated": validated,
                                  "payload": payload},
                                 ensure_ascii=False, sort_keys=True,
                                 default=str)
        # metadata 与 payload 同标准：provider 自报字段先过秘密扫描再限幅
        # （§6：不能只过滤 payload）。
        metadata, metadata_redactions = redact_tree({
            "model_id": getattr(response, "model_id", ""),
            "revision": getattr(response, "revision", None)})
        model_id = _clamp_text(metadata.get("model_id"), 120)
        revision = _clamp_text(metadata.get("revision"), 120)
        tokens_used = _clamp_int(getattr(response, "tokens_used", 0))
        latency_ms = _clamp_int(getattr(response, "latency_ms", 0))
        redactions += int(metadata_redactions)
        with self.db.transaction() as conn:
            # 终判在 SQL 条件内：租约/deadline 过期（等于也不行）→ 行不
            # 更新，结果零写入，只留审计。
            cursor = conn.execute(
                """
                UPDATE model_jobs
                   SET status = 'succeeded', suggestion_status = ?,
                       result_json = ?, redactions = redactions + ?,
                       model_id = ?, model_revision = ?,
                       tokens_used = ?, latency_ms = ?, lease_owner = NULL,
                       lease_token = NULL, lease_expires_at = NULL,
                       finished_at = ?, updated_at = ?
                 WHERE id = ? AND status = 'running' AND lease_token = ?
                       AND lease_expires_at > ? AND deadline_at > ?
                """,
                (suggestion_status, result_json, int(redactions),
                 model_id, revision, tokens_used, latency_ms,
                 now, now, job_id, lease_token, now, now),
            )
            if cursor.rowcount != 1:
                self._event(job_id, "late_response_discarded", actor,
                            {"action": "complete",
                             "reason": "lease_or_deadline_expired"}, now)
                raise StaleResponseError(
                    f"作业 {job_id} 完成时租约/deadline 已过期，结果零写入")
            conn.execute(
                "INSERT INTO model_job_events (job_id, action, actor,"
                " detail_json, created_at) VALUES (?, 'completed', ?, ?, ?)",
                (job_id, actor, json.dumps({
                    "suggestion_status": suggestion_status,
                    "tokens_used": tokens_used, "latency_ms": latency_ms,
                    "model_id": model_id}, ensure_ascii=False), now))
        if self.logger:
            self.logger.info("model_job_completed", job_id=job_id,
                             role=job["role"],
                             suggestion_status=suggestion_status)
        # 文档理解：幂等发布服务端验证后的提案（pending，绝不自动采用）。
        if job["role"] == DOCUMENT_UNDERSTANDING:
            self.publish_suggestion(job_id, now=now)
        return self.get(job_id)

    def _reject_suggestion(self, job_id, lease_token, *, reasons, result,
                           redactions, now, actor) -> None:
        """非重试拒绝：作业 succeeded（调用成功）但建议 rejected 留痕。

        落库结果只保留有界摘要（绝不整包写入无界/深层响应）。
        """
        if isinstance(result, (dict, list)):
            preview = json.dumps(result, ensure_ascii=False, default=str)
        else:
            preview = str(result)
        bounded = {"rejected_result_digest": sha256_text(preview),
                   "preview": preview[:500]}
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE model_jobs
                   SET status = 'succeeded', suggestion_status = 'rejected',
                       result_json = ?, reject_reasons_json = ?,
                       redactions = redactions + ?, lease_owner = NULL,
                       lease_token = NULL, lease_expires_at = NULL,
                       finished_at = ?, updated_at = ?
                 WHERE id = ? AND status = 'running' AND lease_token = ?
                       AND lease_expires_at > ? AND deadline_at > ?
                """,
                (json.dumps(bounded, ensure_ascii=False, sort_keys=True),
                 json.dumps([_clamp_text(r, 300) for r in reasons[:10]],
                            ensure_ascii=False), int(redactions),
                 now, now, job_id, lease_token, now, now),
            )
            if cursor.rowcount != 1:
                self._event(job_id, "late_response_discarded", actor,
                            {"action": "reject_suggestion"}, now)
                raise StaleResponseError(
                    f"作业 {job_id} 拒绝建议时租约已失效，零写入")
            conn.execute(
                "INSERT INTO model_job_events (job_id, action, actor,"
                " detail_json, created_at) VALUES (?, 'suggestion_rejected',"
                " ?, ?, ?)",
                (job_id, actor, json.dumps(
                    {"reasons": [_clamp_text(r, 300) for r in reasons[:10]]},
                    ensure_ascii=False), now))

    # ------------------------------------------------------------------
    # 提案发布（服务端权威、幂等、可恢复）
    # ------------------------------------------------------------------
    def publish_suggestion(self, job_id: str, *, now: Optional[str] = None,
                           actor: str = "system") -> dict:
        """把**已权威落库**的作业结果发布为服务端登记提案（pending）。

        权威来源只有作业自身受保护结果（complete 时事务内落库）：本方法
        **不接受任何调用者提供的 validated/提案**（P3 初审§2——协调者
        已复现 pending 作业 + 调用者伪造 validated 可直达采用链）。
        绑定条件：document_understanding、status='succeeded'、
        suggestion_status='pending_record'（rowcount 守卫，幂等）；发布前
        从当前可信 plan/候选/资产重推导票域并重跑服务端验证。
        崩溃恢复：succeeded/pending_record 作业由 pump/recovery 扫尾补
        发布——只读落库结果，绝不重调模型、绝不复活终态。
        """
        now = now or self._clock()
        job = self.get(job_id)
        if job["role"] != DOCUMENT_UNDERSTANDING:
            raise ModelJobError(
                f"作业 {job_id} 角色 {job['role']} 不发布映射提案"
                "（旁路角色只留结果与评测）")
        if job["status"] != "succeeded":
            raise ModelJobError(
                f"作业 {job_id} 状态为 {job['status']}：只有成功完成的"
                "作业可发布提案（pending/running/failed/cancelled 一律拒绝）")
        if job["suggestion_status"] == "recorded":
            return job  # 已发布（幂等）
        if job["suggestion_status"] != "pending_record":
            raise ModelJobError(
                f"作业 {job_id} suggestion_status={job['suggestion_status']}"
                "：无可发布的权威结果（rejected/none 不复活）")
        if not job.get("input_complete"):
            # ADV-2 fail-closed：packet 闭包不全（真实截断/超限/必要证据
            # 被裁剪）的文档理解结果不可产生可采用提案——记录原因与
            # 重分析提示。授权范围外的隐私排除由 minimizer 的
            # scope_exclusion 证明，不构成 input_complete=0。
            self._mark_publish_rejected(
                job_id, now=now, actor=actor,
                reasons=["输入 packet 闭包不全（input_complete=0，真实截断"
                         "或授权内证据丢失）：结果不可采用，请补齐材料或"
                         "拆分后重新分析"])
            return self.get(job_id)
        result = job.get("result") or {}
        validated = result.get("validated")
        if not isinstance(validated, dict) or validated.get("kind") != "proposal":
            # 落库结果损坏：受控拒绝，绝不信任外部补写。
            self._mark_publish_rejected(
                job_id, now=now, actor=actor,
                reasons=["作业落库结果不含服务端验证提案（结果损坏）"])
            return self.get(job_id)
        reasons: list[str] = []
        try:
            if self.proposal_store is None or self.batches is None:
                raise ModelJobError("服务未配置 proposal_store/batches，"
                                    "不能发布模型提案")
            if not job.get("batch_id") or not job.get("candidate_key") \
                    or not job.get("plan_id"):
                raise ModelJobError("非批次绑定作业不发布提案（探索性提交"
                                    "只留结果与审计）")
            bundle, scope, manifest = self._resolve_ticket_context(job)
            batch = self.batches.require_batch(str(job["batch_id"]))
            if str(batch.get("current_plan_id")) != str(job["plan_id"]):
                raise ModelJobError("方案已更新（旧 plan 响应）：拒绝发布，"
                                    "请对本票重新分析")
            proposal = validated["proposal"]
            validation = validate_mapping(
                bundle, proposal, trusted_scope=scope)
            blocking = [c for c in validation.checks
                        if c.status == "fail" and c.blocking]
            if blocking:
                reasons = sorted({c.rule_id for c in blocking})
                raise ModelJobError(
                    f"服务端重验证存在 blocking check：{reasons}")
            build_standard_records(bundle, proposal, trusted_scope=scope)
            # 提案 ID 由 complete 时服务端签发并随权威结果落库：重复发布/
            # 并发发布/崩溃重入对同一作业天然同一 ID，INSERT 唯一约束即
            # 恰好一次的第二道防线（第一道是下方 pending_record 守卫）。
            try:
                proposal_row = self.proposal_store.record_proposal(
                    proposal=proposal,
                    created_by=f"model:{job['provider_id']}",
                    batch_id=str(job["batch_id"]),
                    plan_id=str(job["plan_id"]),
                    candidate_key=str(job["candidate_key"]),
                    validation=validation.to_dict(),
                    source_manifest=manifest)
            except sqlite3.IntegrityError:
                proposal_row = {"proposal_id": str(proposal["proposal_id"])}
            with self.db.transaction() as conn:
                cursor = conn.execute(
                    """
                    UPDATE model_jobs
                       SET suggestion_status = 'recorded', proposal_id = ?,
                           updated_at = ?
                     WHERE id = ? AND suggestion_status = 'pending_record'
                    """,
                    (proposal_row["proposal_id"], now, job_id),
                )
                if cursor.rowcount != 1:
                    # 另一进程已发布：幂等返回（绝不重复登记/错审计）。
                    return self.get(job_id)
                conn.execute(
                    "INSERT INTO model_job_events (job_id, action, actor,"
                    " detail_json, created_at) VALUES (?,"
                    " 'suggestion_recorded', ?, ?, ?)",
                    (job_id, actor, json.dumps(
                        {"proposal_id": proposal_row["proposal_id"]},
                        ensure_ascii=False), now))
        except (ModelJobError, MappingRejectedError, KeyError) as exc:
            reasons = reasons or [_clamp_text(exc, 500)]
            self._mark_publish_rejected(job_id, now=now, actor=actor,
                                        reasons=reasons)
            return self.get(job_id)
        if self.logger:
            self.logger.info("model_suggestion_recorded", job_id=job_id,
                             proposal_id=proposal_row["proposal_id"])
        return self.get(job_id)

    def _mark_publish_rejected(self, job_id, *, now, actor, reasons) -> None:
        """发布失败：受控 rejected 终态 + 审计（从 pending_record 单向迁移）。"""
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE model_jobs
                   SET suggestion_status = 'rejected',
                       reject_reasons_json = ?, updated_at = ?
                 WHERE id = ? AND suggestion_status = 'pending_record'
                """,
                (json.dumps([_clamp_text(r, 300) for r in reasons[:10]],
                            ensure_ascii=False), now, job_id),
            )
            if cursor.rowcount == 1:
                conn.execute(
                    "INSERT INTO model_job_events (job_id, action, actor,"
                    " detail_json, created_at) VALUES (?,"
                    " 'suggestion_rejected', ?, ?, ?)",
                    (job_id, actor, json.dumps(
                        {"reasons": [_clamp_text(r, 300)
                                     for r in reasons[:10]]},
                        ensure_ascii=False), now))

    def publish_pending_records(self, *, now: Optional[str] = None) -> list:
        """扫尾发布所有 succeeded/pending_record 作业（恢复路径）。

        只读已落库权威结果补发布；不重调模型、不复活终态。
        """
        now = now or self._clock()
        rows = self.db.fetchall(
            "SELECT id FROM model_jobs"
            " WHERE status = 'succeeded'"
            " AND suggestion_status = 'pending_record' ORDER BY id")
        published: list[str] = []
        for row in rows:
            job_id = str(row["id"])
            try:
                self.publish_suggestion(job_id, now=now)
            except ModelJobError:
                continue  # 逐作业隔离：一个坏作业不阻断其余扫尾
            if self.get(job_id)["suggestion_status"] == "recorded":
                published.append(job_id)
        return published

    def record_suggestion(self, job_id: str, *, now: Optional[str] = None,
                          **_ignored) -> dict:
        """兼容别名：原登记入口已封闭为 :meth:`publish_suggestion`。

        历史上本方法接受调用者 validated，构成权威绕过（P3 初审§2 已
        复现）；现任何额外关键字参数一律忽略，权威结果只来自作业落库。
        """
        return self.publish_suggestion(job_id, now=now)

    def _resolve_ticket_context(self, job: dict):
        """从当前可信计划/候选重建 (bundle, trusted_scope, 资产清单)。"""
        batch_id = str(job["batch_id"])
        plan = self.batches.require_plan(str(job["plan_id"]))
        if str(plan["batch_id"]) != batch_id:
            raise KeyError(str(job["plan_id"]))
        if job.get("plan_fingerprint") and \
                str(plan.get("source_fingerprint")) != \
                str(job["plan_fingerprint"]):
            raise ModelJobError("方案 fingerprint 已漂移（旧来源响应）："
                                "拒绝登记")
        preview = json.loads(str(plan["preview_json"]))
        candidate = next(
            (c for c in preview.get("candidates", [])
             if str(c.get("candidate_id")) == str(job["candidate_key"])), None)
        if candidate is None:
            raise ModelJobError("候选不在当前方案中")
        refs = [r for r in candidate.get("source_refs") or []
                if str(r.get("sha256") or "").strip()]
        if not refs:
            raise ModelJobError("候选未引用任何材料资产")
        from pathlib import Path
        from cater.core.evidence import extract_workbook
        from cater.core.mapping import authorized_ticket_scope
        manifest: list[str] = []
        bundle = None
        for ref in refs:
            sha = str(ref["sha256"]).strip().lower()
            asset = self.db.fetchone(
                "SELECT filename, path FROM batch_assets"
                " WHERE batch_id = ? AND sha256 = ?", (batch_id, sha))
            if asset is None:
                raise ModelJobError("候选引用的材料不在批次资产中")
            path = Path(str(asset["path"]))
            from .util import sha256_file
            if not path.is_file() or sha256_file(path) != sha:
                raise ModelJobError(
                    f"批次材料 {asset['filename']} 校验失败（缺失或被篡改）")
            manifest.append(sha)
            candidate_bundle = extract_workbook(
                str(path), filename=str(asset["filename"]))
            if bundle is None:
                bundle = candidate_bundle
            else:
                # 多工作簿候选：首版文档理解只接受单一工作簿票（同 P2
                # stage 的恰好一约束），绝不拼接猜测。
                raise ModelJobError(
                    "候选含多个工作簿：首版模型建议只支持单工作簿票")
        scope = authorized_ticket_scope(bundle, candidate)
        return bundle, scope, sorted(manifest)

    # ------------------------------------------------------------------
    # 失败 / 取消 / 恢复
    # ------------------------------------------------------------------
    def fail_attempt(self, job_id: str, lease_token: str, *, error: Exception,
                     now=None, actor: str = "system") -> dict:
        """transport/临时故障：有限指数退避；超限即 failed 终态。

        now 缺省取登记时刻真实时钟；落库守卫含租约/deadline 时效条件。
        """
        now = now or self._clock()
        self._guarded_update(job_id, lease_token, now=now,
                             action="fail_attempt", actor=actor)
        message, redactions = redact_tree(_clamp_text(error, 1000))
        message = _clamp_text(message, 1000)
        job = self.get(job_id)
        attempts = int(job["attempts"]) + 1
        if attempts >= int(job["max_attempts"]):
            with self.db.transaction() as conn:
                cursor = conn.execute(
                    """
                    UPDATE model_jobs
                       SET status = 'failed', attempts = ?, error_json = ?,
                           lease_owner = NULL, lease_token = NULL,
                           lease_expires_at = NULL, finished_at = ?,
                           updated_at = ?
                     WHERE id = ? AND status = 'running' AND lease_token = ?
                           AND lease_expires_at > ? AND deadline_at > ?
                    """,
                    (attempts,
                     json.dumps({"type": type(error).__name__,
                                 "message": message}, ensure_ascii=False),
                     now, now, job_id, lease_token, now, now),
                )
                if cursor.rowcount != 1:
                    raise StaleResponseError(
                        f"作业 {job_id} 失败登记时租约已失效，零写入")
                conn.execute(
                    "INSERT INTO model_job_events (job_id, action, actor,"
                    " detail_json, created_at) VALUES (?, 'failed', ?, ?, ?)",
                    (job_id, actor, json.dumps(
                        {"attempts": attempts, "message": message,
                         "redactions": redactions}, ensure_ascii=False), now))
        else:
            run_after = _shift(now, min(BACKOFF_MAX_SECONDS,
                                        BACKOFF_BASE_SECONDS
                                        * (2 ** (attempts - 1))))
            with self.db.transaction() as conn:
                cursor = conn.execute(
                    """
                    UPDATE model_jobs
                       SET status = 'pending', attempts = ?, error_json = ?,
                           lease_owner = NULL, lease_token = NULL,
                           lease_expires_at = NULL, run_after = ?,
                           updated_at = ?
                     WHERE id = ? AND status = 'running' AND lease_token = ?
                           AND lease_expires_at > ? AND deadline_at > ?
                    """,
                    (attempts,
                     json.dumps({"type": type(error).__name__,
                                 "message": message}, ensure_ascii=False),
                     run_after, now, job_id, lease_token, now, now),
                )
                if cursor.rowcount != 1:
                    raise StaleResponseError(
                        f"作业 {job_id} 退避登记时租约已失效，零写入")
                conn.execute(
                    "INSERT INTO model_job_events (job_id, action, actor,"
                    " detail_json, created_at) VALUES (?, 'attempt_failed',"
                    " ?, ?, ?)",
                    (job_id, actor, json.dumps(
                        {"attempts": attempts, "run_after": run_after,
                         "message": message}, ensure_ascii=False), now))
        return self.get(job_id)

    def cancel(self, job_id: str, *, actor: str, reason: str,
               now=None) -> dict:
        """取消 pending/running；终态拒绝。取消后晚到完成只留审计。"""
        now = now or self._clock()
        if not isinstance(reason, str) or not reason.strip():
            raise ModelJobError("取消必须给出可审计的理由 reason")
        job = self.maybe_get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job["status"] not in ("pending", "running"):
            raise ModelJobError(
                f"作业 {job_id} 状态为 {job['status']}（终态），不能取消："
                "终态不复活，重分析请提交新作业")
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE model_jobs
                   SET status = 'cancelled', cancel_reason = ?,
                       lease_owner = NULL, lease_token = NULL,
                       lease_expires_at = ?, finished_at = ?, updated_at = ?
                 WHERE id = ? AND status IN ('pending', 'running')
                """,
                (reason.strip(), now, now, now, job_id),
            )
            if cursor.rowcount != 1:
                fresh = self.maybe_get(job_id)
                raise ModelJobError(
                    f"作业 {job_id} 状态已变为 "
                    f"{fresh['status'] if fresh else '不存在'}，取消未写入")
            conn.execute(
                "INSERT INTO model_job_events (job_id, action, actor,"
                " detail_json, created_at) VALUES (?, 'cancelled', ?, ?, ?)",
                (job_id, actor.strip(),
                 json.dumps({"reason": reason.strip()}, ensure_ascii=False),
                 now))
        if self.logger:
            self.logger.info("model_job_cancelled", job_id=job_id,
                             actor=actor, reason=reason)
        return self.get(job_id)

    def _finish(self, job_id: str, lease_token: str, *, status: str,
                error: dict, now: str, actor: str) -> None:
        """通用终态登记（lease/deadline 时效条件 + rowcount 审计）。"""
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE model_jobs
                   SET status = ?, error_json = ?, lease_owner = NULL,
                       lease_token = NULL, lease_expires_at = NULL,
                       finished_at = ?, updated_at = ?
                 WHERE id = ? AND status = 'running' AND lease_token = ?
                       AND lease_expires_at > ? AND deadline_at > ?
                """,
                (status, json.dumps(error, ensure_ascii=False), now, now,
                 job_id, lease_token, now, now),
            )
            if cursor.rowcount != 1:
                raise StaleResponseError(
                    f"作业 {job_id} 终态登记时租约已失效，零写入")
            conn.execute(
                "INSERT INTO model_job_events (job_id, action, actor,"
                " detail_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (job_id, "deadline_exceeded" if status == "failed"
                 else status, actor,
                 json.dumps(error, ensure_ascii=False), now))

    def recover_expired_leases(self, now=None) -> list[str]:
        """回收**已过期**租约（多进程有效租约绝不抢夺）。

        事件只在 UPDATE rowcount=1（确实由本进程迁移状态）时落审计，
        绝不写"已过期"伪审计（P3 初审§3）。
        """
        now = now or self._clock()
        rows = self.db.fetchall(
            "SELECT id, attempts, max_attempts FROM model_jobs"
            " WHERE status = 'running' AND lease_expires_at < ?"
            " AND deadline_at > ?", (now, now))
        recovered: list[str] = []
        for row in rows:
            attempts = int(row["attempts"]) + 1
            if attempts >= int(row["max_attempts"]):
                with self.db.transaction() as conn:
                    cursor = conn.execute(
                        """
                        UPDATE model_jobs
                           SET status = 'failed', attempts = ?, error_json = ?,
                               lease_owner = NULL, lease_token = NULL,
                               lease_expires_at = NULL, finished_at = ?,
                               updated_at = ?
                         WHERE id = ? AND status = 'running'
                           AND lease_expires_at < ?
                        """,
                        (attempts, json.dumps(
                            {"code": "lease_expired",
                             "message": "worker 租约过期且尝试次数耗尽"},
                            ensure_ascii=False), now, now, str(row["id"]),
                         now),
                    )
                    if cursor.rowcount != 1:
                        continue  # 他进程已处理：零伪审计
                    conn.execute(
                        "INSERT INTO model_job_events (job_id, action, actor,"
                        " detail_json, created_at) VALUES (?, 'failed',"
                        " 'system', ?, ?)",
                        (str(row["id"]), json.dumps(
                            {"code": "lease_expired", "attempts": attempts},
                            ensure_ascii=False), now))
            else:
                run_after = _shift(now, min(BACKOFF_MAX_SECONDS,
                                            BACKOFF_BASE_SECONDS
                                            * (2 ** (attempts - 1))))
                with self.db.transaction() as conn:
                    cursor = conn.execute(
                        """
                        UPDATE model_jobs
                           SET status = 'pending', attempts = ?, error_json = ?,
                               lease_owner = NULL, lease_token = NULL,
                               lease_expires_at = NULL, run_after = ?,
                               updated_at = ?
                         WHERE id = ? AND status = 'running'
                           AND lease_expires_at < ?
                        """,
                        (attempts, json.dumps(
                            {"code": "lease_expired",
                             "message": "worker 租约过期，重新排队"},
                            ensure_ascii=False), run_after, now,
                         str(row["id"]), now),
                    )
                    if cursor.rowcount != 1:
                        continue  # 他进程已处理：零伪审计
                    conn.execute(
                        "INSERT INTO model_job_events (job_id, action, actor,"
                        " detail_json, created_at) VALUES (?, 'lease_expired',"
                        " 'system', ?, ?)",
                        (str(row["id"]), json.dumps(
                            {"attempts": attempts, "run_after": run_after},
                            ensure_ascii=False), now))
            recovered.append(str(row["id"]))
        return recovered

    def recover_interrupted(self, now=None) -> list[str]:
        """启动恢复：只回收已过期租约的 running（不抢他进程有效租约），
        并扫尾发布 succeeded/pending_record 的合法未发布结果（只读落库
        权威结果，绝不重调模型、绝不复活终态）。"""
        now = now or self._clock()
        recovered = self.recover_expired_leases(now)
        self.publish_pending_records(now=now)
        return recovered

    def expire_deadlines(self, now=None) -> list[str]:
        """pending/running 达到或超过 deadline → failed（等于即过期）。"""
        now = now or self._clock()
        rows = self.db.fetchall(
            "SELECT id, status FROM model_jobs"
            " WHERE deadline_at <= ? AND status IN ('pending', 'running')",
            (now,))
        expired: list[str] = []
        for row in rows:
            with self.db.transaction() as conn:
                cursor = conn.execute(
                    """
                    UPDATE model_jobs
                       SET status = 'failed', error_json = ?, lease_owner = NULL,
                           lease_token = NULL, lease_expires_at = NULL,
                           finished_at = ?, updated_at = ?
                     WHERE id = ? AND status IN ('pending', 'running')
                    """,
                    (json.dumps({"code": "deadline_exceeded",
                                 "message": "作业达到或超过 deadline"},
                                ensure_ascii=False), now, now, str(row["id"])),
                )
                if cursor.rowcount != 1:
                    continue  # 他进程已迁移：零伪审计
                conn.execute(
                    "INSERT INTO model_job_events (job_id, action, actor,"
                    " detail_json, created_at) VALUES (?, 'deadline_exceeded',"
                    " 'system', '{}', ?)",
                    (str(row["id"]), now))
            expired.append(str(row["id"]))
        return expired

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _event(self, job_id: str, action: str, actor: str,
               detail: Optional[dict], now: str) -> None:
        safe, _ = redact_tree(detail or {})
        self.db.execute(
            "INSERT INTO model_job_events (job_id, action, actor,"
            " detail_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (job_id, action, actor,
             json.dumps(safe, ensure_ascii=False, default=str), now))


def _validator_version() -> str:
    from cater.core.mapping import VALIDATOR_VERSION
    return f"validator:{VALIDATOR_VERSION}"


def _extractor_version() -> str:
    from cater.core.evidence.bundle import EXTRACTOR_VERSION
    return f"extractor:{EXTRACTOR_VERSION}"


def _shift(now: str, seconds: int) -> str:
    from datetime import timedelta
    parsed = parse_utc(now) or parse_utc(utc_now())
    return (parsed + timedelta(seconds=int(seconds))).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")
