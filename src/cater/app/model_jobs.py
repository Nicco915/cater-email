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
from typing import Any, Callable, Optional

from cater.core.model import (
    DOCUMENT_UNDERSTANDING, ISSUE_EXPLANATION, SEMANTIC_REVIEW,
    MODEL_ROLES, PROMPT_VERSIONS, FakeModelProvider, ModelOutputError,
    build_prompt_request, check_evidence_closure, minimize_bundle,
    packet_closure, redact_tree, validate_model_output)

from .db import Database
from .errors import ValidationError
from .util import new_id, parse_utc, sha256_text, utc_now

JOB_STATUSES = ("pending", "running", "succeeded", "failed", "cancelled")
SUGGESTION_STATUSES = ("none", "recorded", "rejected")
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


class ModelJobService:
    """SQLite 持久模型作业队列 + shadow/assisted 建议接线。"""

    def __init__(self, db: Database, *, provider=None, batches=None,
                 proposal_store=None, registry=None, logger=None,
                 mode_provider: Optional[Callable[[], str]] = None,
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
        effective_mode = self._require_mode_on("提交模型作业") \
            if mode is None else str(mode).strip().lower()
        if effective_mode not in ("shadow", "assisted"):
            raise ModelJobError(
                f"作业模式必须是 shadow/assisted，得到 {effective_mode!r}")
        context = dict(context)
        context.update({
            "role": role, "mode": effective_mode,
            "provider_id": str(getattr(self.provider, "provider_id", "fake")),
            "model_id": str(getattr(self.provider, "model_id", "unknown")),
            "prompt_version": int(PROMPT_VERSIONS[role]),
            "validator_version": _validator_version(),
            "extractor_version": _extractor_version(),
        })
        context_json = _canonical(context)
        key = idempotency_key or ("ai:" + sha256_text(context_json))
        packet_json = json.dumps(packet, ensure_ascii=False,
                                 sort_keys=True, default=str)
        if len(packet_json.encode("utf-8")) > MAX_INPUT_BYTES:
            raise ModelJobError(
                f"最小化 packet 超上限 {MAX_INPUT_BYTES} 字节，拒绝提交"
                "（闭包过大必须显式拆分，绝不截断后宣称完整）")
        now = utc_now()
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

    def submit_document_understanding(self, *, bundle, actor: str,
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
        """提交文档理解作业。应用路径必须传服务端授权范围（见
        :meth:`authorized_scope`）；packet 只含授权闭包。"""
        packet = minimize_bundle(
            bundle, allowed_source_ids=allowed_source_ids,
            allowed_region_ids=allowed_region_ids)
        packet, redactions = redact_tree(packet)
        closure = packet_closure(packet)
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

        模型意见绝不改写规则匹配条件、绝不充当多匹配的胜出决定；
        已知唯一规则继续不调用模型，模型关闭/故障不影响旧规则路径。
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
        from .mapping_confirm import _candidate_conditions
        rules = self.registry.match_rules(
            kind=str(candidate.get("kind") or "unknown"),
            profile=None,
            conditions=_candidate_conditions(candidate))
        if len(rules) == 1:
            return {"action": "rule_matched", "model_calls": 0,
                    "rule": f"{rules[0]['rule_key']}@{rules[0]['version']}"}
        if not scope.get("region_ids"):
            return {"action": "scope_pending", "model_calls": 0,
                    "rules_considered": len(rules),
                    "reason": "服务端票域白名单为空：未知归属不自动扩大"
                              "到整个文件，待人工确认票域"}
        job = self.submit_document_understanding(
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
        """原子获取下一个到期 pending 作业（并发上限 max_running）。"""
        now = now or utc_now()
        running = int(self.db.scalar(
            "SELECT COUNT(*) FROM model_jobs WHERE status = 'running'") or 0)
        if running >= self.max_running:
            return None
        row = self.db.fetchone(
            "SELECT id FROM model_jobs WHERE status = 'pending'"
            " AND run_after <= ? AND deadline_at > ?"
            " ORDER BY created_at, id LIMIT 1", (now, now))
        if row is None:
            return None
        token = secrets.token_hex(16)
        expires = _shift(now, lease_seconds or self.lease_seconds)
        with self.db.transaction() as conn:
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

    def pump(self, *, owner: str = "worker", limit: Optional[int] = None,
             now: Optional[str] = None) -> dict:
        """执行到期作业：off 模式零调用；每步执行前复核模式。"""
        now = now or utc_now()
        if self.current_mode() == "off":
            return {"mode": "off", "processed": [], "provider_calls": 0}
        self.expire_deadlines(now)
        self.recover_expired_leases(now)
        processed: list[str] = []
        calls = 0
        while limit is None or len(processed) < int(limit):
            if self.current_mode() == "off":
                break  # 执行中途切 off：立即停止调用 provider
            job = self.acquire(owner, now=now)
            if job is None:
                break
            token = job.pop("_lease_token")
            calls += 1
            try:
                response = self._call_provider(job)
            except Exception as exc:  # transport/临时故障：有限退避重试
                self.fail_attempt(job["id"], token, error=exc, now=now)
            else:
                self.complete(job["id"], token, response=response, now=now)
                processed.append(job["id"])
        return {"mode": self.current_mode(), "processed": processed,
                "provider_calls": calls}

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
        if expires is not None and expires < parse_utc(now):
            self._event(job_id, "late_response_discarded", actor,
                        {"action": action, "reason": "lease_expired"}, now)
            raise StaleResponseError(
                f"作业 {job_id} 租约已过期，{action} 被拒绝（由恢复流程处理）")
        return job

    def complete(self, job_id: str, lease_token: str, *, response, now=None,
                 actor: str = "system") -> dict:
        """完成执行：严格输出校验（非重试错误立即 rejected 留痕）。"""
        now = now or utc_now()
        job = self._guarded_update(job_id, lease_token, now=now,
                                   action="complete", actor=actor)
        if parse_utc(str(job["deadline_at"])) < parse_utc(now):
            self._finish(job_id, lease_token, status="failed",
                         error={"code": "deadline_exceeded",
                                "message": "作业 deadline 已过，完成被拒"},
                         now=now, actor=actor)
            raise StaleResponseError(
                f"作业 {job_id} 超过 deadline，结果被丢弃（零可用提案写入）")
        payload, redactions = redact_tree(dict(response.payload))
        result_json = json.dumps(payload, ensure_ascii=False,
                                 sort_keys=True, default=str)
        if len(result_json.encode("utf-8")) > MAX_RESULT_BYTES:
            self._reject_suggestion(job_id, lease_token,
                                    reasons=["结果超字节上限：拒绝入库"
                                             "（有界解析防线）"],
                                    result=payload, redactions=redactions,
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

        suggestion_status = "none"
        if job["role"] in (ISSUE_EXPLANATION, SEMANTIC_REVIEW):
            validated["bypass"] = validated.get("bypass", False) \
                or job["role"] == SEMANTIC_REVIEW
            suggestion_status = "recorded"
        result_json = json.dumps({"validated": validated,
                                  "payload": payload},
                                 ensure_ascii=False, sort_keys=True,
                                 default=str)
        with self.db.transaction() as conn:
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
                """,
                (suggestion_status, result_json, int(redactions),
                 str(response.model_id), response.revision,
                 int(response.tokens_used), int(response.latency_ms),
                 now, now, job_id, lease_token),
            )
            if cursor.rowcount != 1:
                self._event(job_id, "late_response_discarded", actor,
                            {"action": "complete"}, now)
                raise StaleResponseError(
                    f"作业 {job_id} 完成时租约已失效，结果零写入")
            conn.execute(
                "INSERT INTO model_job_events (job_id, action, actor,"
                " detail_json, created_at) VALUES (?, 'completed', ?, ?, ?)",
                (job_id, actor, json.dumps({
                    "suggestion_status": suggestion_status,
                    "tokens_used": int(response.tokens_used),
                    "latency_ms": int(response.latency_ms),
                    "model_id": str(response.model_id)}, ensure_ascii=False),
                 now))
        if self.logger:
            self.logger.info("model_job_completed", job_id=job_id,
                             role=job["role"],
                             suggestion_status=suggestion_status)
        # 文档理解：登记服务端验证后的提案（pending，绝不自动采用）。
        if job["role"] == DOCUMENT_UNDERSTANDING:
            self.record_suggestion(job_id, validated=validated, now=now)
        return self.get(job_id)

    def _reject_suggestion(self, job_id, lease_token, *, reasons, result,
                           redactions, now, actor) -> None:
        """非重试拒绝：作业 succeeded（调用成功）但建议 rejected 留痕。"""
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
                """,
                (json.dumps({"payload": result}, ensure_ascii=False,
                            sort_keys=True, default=str),
                 json.dumps(reasons[:10], ensure_ascii=False), int(redactions),
                 now, now, job_id, lease_token),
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
                (job_id, actor, json.dumps({"reasons": reasons[:10]},
                                           ensure_ascii=False), now))

    def record_suggestion(self, job_id: str, *, validated: Optional[dict] = None,
                          now: Optional[str] = None) -> dict:
        """对成功的文档理解作业做服务端复核并登记提案（pending）。

        只认批次绑定作业（应用路径）：复核当前 plan/fingerprint/候选与
        资产 hash，重提证据、按服务端票域重跑验证，通过才经
        ProposalStore 登记（created_by=model:<provider>）。坏/旧/越界
        一律 rejected 留痕，绝不登记可确认提案。
        """
        now = now or utc_now()
        job = self.get(job_id)
        if job["suggestion_status"] != "none":
            return job  # 已处理（幂等）
        reasons: list[str] = []
        proposal_row = None
        try:
            if self.proposal_store is None or self.batches is None:
                raise ModelJobError("服务未配置 proposal_store/batches，"
                                    "不能登记模型提案")
            if not job.get("batch_id") or not job.get("candidate_key") \
                    or not job.get("plan_id"):
                raise ModelJobError("非批次绑定作业不登记提案（探索性提交"
                                    "只留结果与审计）")
            validated = validated or (job.get("result") or {}).get("validated")
            if not isinstance(validated, dict) \
                    or validated.get("kind") != "proposal":
                raise ModelJobError("作业结果不含已验证提案")
            bundle, scope, manifest = self._resolve_ticket_context(job)
            batch = self.batches.require_batch(str(job["batch_id"]))
            if str(batch.get("current_plan_id")) != str(job["plan_id"]):
                raise ModelJobError("方案已更新（旧 plan 响应）：拒绝登记，"
                                    "请对本票重新分析")
            from cater.core.mapping import (
                MappingRejectedError, build_standard_records, validate_mapping)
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
            proposal_row = self.proposal_store.record_proposal(
                proposal=proposal, created_by=f"model:{job['provider_id']}",
                batch_id=str(job["batch_id"]),
                plan_id=str(job["plan_id"]),
                candidate_key=str(job["candidate_key"]),
                validation=validation.to_dict(),
                source_manifest=manifest)
        except (ModelJobError, MappingRejectedError, KeyError) as exc:
            reasons = reasons or [str(exc)[:500]]
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    UPDATE model_jobs
                       SET suggestion_status = 'rejected',
                           reject_reasons_json = ?, updated_at = ?
                     WHERE id = ? AND suggestion_status = 'none'
                    """,
                    (json.dumps(reasons[:10], ensure_ascii=False), now,
                     job_id),
                )
                conn.execute(
                    "INSERT INTO model_job_events (job_id, action, actor,"
                    " detail_json, created_at) VALUES (?,"
                    " 'suggestion_rejected', 'system', ?, ?)",
                    (job_id, json.dumps({"reasons": reasons[:10]},
                                        ensure_ascii=False), now))
            return self.get(job_id)
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE model_jobs
                   SET suggestion_status = 'recorded', proposal_id = ?,
                       updated_at = ?
                 WHERE id = ? AND suggestion_status = 'none'
                """,
                (proposal_row["proposal_id"], now, job_id),
            )
            conn.execute(
                "INSERT INTO model_job_events (job_id, action, actor,"
                " detail_json, created_at) VALUES (?, 'suggestion_recorded',"
                " 'system', ?, ?)",
                (job_id, json.dumps(
                    {"proposal_id": proposal_row["proposal_id"]},
                    ensure_ascii=False), now))
        if self.logger:
            self.logger.info("model_suggestion_recorded", job_id=job_id,
                             proposal_id=proposal_row["proposal_id"])
        return self.get(job_id)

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
        """transport/临时故障：有限指数退避；超限即 failed 终态。"""
        now = now or utc_now()
        self._guarded_update(job_id, lease_token, now=now,
                             action="fail_attempt", actor=actor)
        message, redactions = redact_tree(str(error)[:1000])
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
                    """,
                    (attempts,
                     json.dumps({"type": type(error).__name__,
                                 "message": message}, ensure_ascii=False),
                     now, now, job_id, lease_token),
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
                    """,
                    (attempts,
                     json.dumps({"type": type(error).__name__,
                                 "message": message}, ensure_ascii=False),
                     run_after, now, job_id, lease_token),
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
        now = now or utc_now()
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
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE model_jobs
                   SET status = ?, error_json = ?, lease_owner = NULL,
                       lease_token = NULL, lease_expires_at = NULL,
                       finished_at = ?, updated_at = ?
                 WHERE id = ? AND status = 'running' AND lease_token = ?
                """,
                (status, json.dumps(error, ensure_ascii=False), now, now,
                 job_id, lease_token),
            )
            conn.execute(
                "INSERT INTO model_job_events (job_id, action, actor,"
                " detail_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (job_id, "deadline_exceeded" if status == "failed"
                 else status, actor,
                 json.dumps(error, ensure_ascii=False), now))

    def recover_expired_leases(self, now=None) -> list[str]:
        """回收**已过期**租约（多进程有效租约绝不抢夺）。"""
        now = now or utc_now()
        rows = self.db.fetchall(
            "SELECT id, attempts, max_attempts FROM model_jobs"
            " WHERE status = 'running' AND lease_expires_at < ?"
            " AND deadline_at > ?", (now, now))
        recovered: list[str] = []
        for row in rows:
            attempts = int(row["attempts"]) + 1
            if attempts >= int(row["max_attempts"]):
                with self.db.transaction() as conn:
                    conn.execute(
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
                    conn.execute(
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
        """启动恢复：只回收已过期租约的 running（不抢他进程有效租约）。"""
        return self.recover_expired_leases(now)

    def expire_deadlines(self, now=None) -> list[str]:
        """pending/running 超过 deadline → failed（deadline_exceeded）。"""
        now = now or utc_now()
        rows = self.db.fetchall(
            "SELECT id, status FROM model_jobs"
            " WHERE deadline_at <= ? AND status IN ('pending', 'running')",
            (now,))
        expired: list[str] = []
        for row in rows:
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    UPDATE model_jobs
                       SET status = 'failed', error_json = ?, lease_owner = NULL,
                           lease_token = NULL, lease_expires_at = NULL,
                           finished_at = ?, updated_at = ?
                     WHERE id = ? AND status IN ('pending', 'running')
                    """,
                    (json.dumps({"code": "deadline_exceeded",
                                 "message": "作业超过 deadline"},
                                ensure_ascii=False), now, now, str(row["id"])),
                )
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
