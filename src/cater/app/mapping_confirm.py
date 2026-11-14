"""冻结映射确认（plan/ai-integration 阶段 P2.3/P2.6）。

staging：在当前可信批次的已确认 plan 上，把**启用的规则模板**实例化为
当前来源的提案（重建 source_ids/region/header_row 实例引用——模板本身
不携带这些），经 ``parse_proposal`` + ``validate_mapping`` +
``build_standard_records`` 全部通过后，构造冻结映射块
（:func:`cater.core.mapping.build_frozen_block`）。

执行：冻结块作为确认快照（snapshot.json schema=2）的 ``mapping`` 块进入
既有 canonical trusted_hash（单一可信根，无 sidecar 文件）；核心在显式
confirmed_input 路径对实际快照资产重提证据、按冻结 trusted_scope 重跑
验证与适配并重算摘要（见 cater.core.api._verify_frozen_mapping）。

- trusted_scope 由可信计划派生（票域来源 + 已复核边界），绝不从提案复制；
- profile 名称/版本与语义定义摘要显式 pin，版本漂移显式拒绝；
- 重试不调用模型；规则注册表后续更新不影响已冻结载荷。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from cater.core.evidence import extract_workbook
from cater.core.mapping import (VALIDATOR_VERSION, ADAPTER_SCHEMA_VERSION,
                                MappingRejectedError, build_frozen_block,
                                build_standard_records, get_profile,
                                parse_proposal, validate_mapping)

from .batches import BatchService
from .db import Database
from .errors import ValidationError
from .registry import RuleRegistry, rule_applies
from .util import new_id, sha256_file, utc_now

_MAX_HEADER_CANDIDATES = 40


class MappingConfirmationError(ValidationError):
    """映射确认 staging 失败（结构/验证/版本 pin 任一不过即整体拒绝）。"""


def _candidate_conditions(candidate: dict) -> dict:
    """从候选的已确认可信数据计算规则适用条件上下文。

    只使用候选自身携带的已确认事实：类别、附件身份字段、已匹配正文行的
    dealer_code 快照。上下文里不存在的条件键对规则即“缺条件”，绝不匹配。
    """
    identity = candidate.get("identity") or {}

    def _first(name: str) -> Optional[str]:
        values = identity.get(name) or []
        for value in values:
            text = str(value).strip()
            if text:
                return text
        return None

    context: dict = {}
    kind = candidate.get("kind")
    if kind:
        context["kind"] = str(kind)
    for name in ("invoice_no", "order_code", "mso", "serial"):
        value = _first(name)
        if value:
            context[name] = value
    dealers = sorted({
        str((ref.get("fields") or {}).get("dealer_code") or "").strip()
        for ref in candidate.get("mail_row_refs") or []
        if isinstance(ref, dict)
        and str((ref.get("fields") or {}).get("dealer_code") or "").strip()
    })
    if len(dealers) == 1:
        context["dealer"] = dealers[0]
    return context


def _norm(value: Any) -> str:
    from cater.core.parsing.headers import normalize_header
    return normalize_header(value)


def _clamp_stage_reason(value: Any, limit: int = 500) -> str:
    text = value if isinstance(value, str) else type(value).__name__
    return text[:limit]


def _candidate_header_rows(bundle, profile: dict,
                           template: dict) -> dict[str, list[int]]:
    """按模板列文本 + profile 必填字段别名覆盖，找出每个区域的候选表头行。

    返回 {region_id: [header_row, ...]}；候选只用于实例化尝试，最终边界仍由
    验证器 HEADER_BOUNDARY（结构 + 注册别名两层）复核。
    """
    required = list(profile.get("required") or [])
    aliases = profile.get("header_aliases") or {}
    template_texts = {}
    for mapping in template.get("field_mappings") or []:
        op = mapping.get("op") or {}
        column = op.get("column") or {}
        if column.get("kind") == "header":
            template_texts[mapping["field"]] = _norm(column.get("text"))
    result: dict[str, list[int]] = {}
    for region in bundle.regions:
        if region.kind != "sheet":
            continue
        rows: dict[int, dict[int, Any]] = {}
        for cell in region.cells:
            locator = cell.locator
            if "cell" not in locator:
                continue
            ref = str(locator["cell"])
            digits = 0
            while digits < len(ref) and ref[digits].isalpha():
                digits += 1
            if not digits or digits == len(ref):
                continue
            try:
                row_no = int(ref[digits:])
                col_no = 0
                for ch in ref[:digits]:
                    col_no = col_no * 26 + ord(ch.upper()) - 64
            except ValueError:
                continue
            rows.setdefault(row_no, {})[col_no] = cell.raw_value
        if not rows:
            continue
        candidates: list[int] = []
        for row_no in sorted(rows)[:_MAX_HEADER_CANDIDATES * 3]:
            texts = {_norm(v) for v in rows[row_no].values()
                     if isinstance(v, str)}
            if not texts:
                continue
            ok = True
            for field, wanted in template_texts.items():
                # 引擎按规范化文本在该行精确定位表头；语义别名命中由
                # 验证层 HEADER_BOUNDARY 独立复核（两层确认）。
                if wanted not in texts:
                    ok = False
                    break
            if not ok:
                continue
            for field in required:
                if field in template_texts:
                    continue
                field_aliases = {_norm(a) for a in aliases.get(field, [])}
                if not (texts & field_aliases):
                    ok = False
                    break
            if ok:
                candidates.append(row_no)
            if len(candidates) >= _MAX_HEADER_CANDIDATES:
                break
        if candidates:
            result[region.region_id] = candidates
    return result


def instantiate_rule_template(*, rule: dict, bundle, proposal_id: str,
                              max_attempts: int = 60) -> dict:
    """把规则模板实例化为当前证据束的完整提案（唯一实例化入口）。

    - profile 必须恰好一个且已实现；模板列定位/行范围原样带入；
    - 候选表头行逐个实例化并经 parse_proposal + validate_mapping 全量
      验证；恰好一个候选零 blocking 通过才可采用，0/多候选一律拒绝；
    - 首版只支持单区域模板（全部 op 落在同一 region）。
    """
    profile_refs = list(rule.get("profile_refs") or [])
    if len(profile_refs) != 1:
        raise MappingConfirmationError(
            f"规则 {rule['rule_key']}@{rule['version']} 的 profile_refs 必须"
            "恰好一个（首版不支持多 profile 模板）")
    profile = get_profile(profile_refs[0])
    if not profile.get("name") or profile.get("version", 0) < 1:
        raise MappingConfirmationError(
            f"规则引用的 profile {profile_refs[0]!r} 未实现，拒绝实例化")
    pins = rule.get("profile_pins") or {}
    pinned = pins.get(profile["name"])
    if pinned is not None:
        if not isinstance(pinned, dict) \
                or set(pinned) != {"version", "definition_digest"}:
            raise MappingConfirmationError(
                f"规则 pin 的 profile {profile['name']!r} 结构非法：必须是 "
                "{{version, definition_digest}}")
        if int(pinned["version"]) != int(profile["version"]):
            raise MappingConfirmationError(
                f"profile {profile['name']} 已 pin v{pinned['version']}，"
                f"当前代码版本为 v{profile['version']}：需显式替代规则版本，"
                "绝不静默用最新版重放")
        from cater.core.mapping import profile_definition_digest
        if pinned["definition_digest"] != profile_definition_digest(profile):
            raise MappingConfirmationError(
                f"profile {profile['name']} pin 的语义定义摘要与当前代码"
                "不符：需显式替代规则版本，绝不带漂移 pin 重放")

    template = rule["mapping_template"]
    candidates = _candidate_header_rows(bundle, profile, template)
    if not candidates:
        raise MappingConfirmationError(
            "当前来源中找不到满足模板列文本与 profile 必填字段别名的候选"
            "表头行；规则不适用本票（0 匹配阻断，不猜测）")

    source_ids = [s.source_id for s in bundle.sources]
    scope_kind = template.get("candidate_scope_kind") or "unknown"
    attempts: list[tuple] = []
    for region_id, header_rows in candidates.items():
        for header_row in header_rows:
            attempts.append((region_id, header_row))
            if len(attempts) >= max_attempts:
                break
        if len(attempts) >= max_attempts:
            break

    trusted_scope = {"source_ids": list(source_ids), "boundaries": {}}
    passed: list[tuple] = []
    failures: list[str] = []
    for region_id, header_row in attempts:
        proposal = _build_proposal(
            template=template, bundle=bundle, proposal_id=proposal_id,
            region_id=region_id, header_row=header_row,
            source_ids=source_ids, scope_kind=scope_kind)
        try:
            parse_proposal(proposal)
        except Exception as exc:  # 结构性失败记录后继续其它候选
            failures.append(f"header_row={header_row}: parse {exc}")
            continue
        validation = validate_mapping(
            bundle, proposal, trusted_scope=trusted_scope)
        blocking = [c for c in validation.checks
                    if c.status == "fail" and c.blocking]
        if not blocking:
            passed.append((region_id, header_row, proposal, validation))
        else:
            codes = sorted({c.rule_id for c in blocking})
            failures.append(f"header_row={header_row}: blocking {codes}")
    if len(passed) != 1:
        raise MappingConfirmationError(
            f"规则模板实例化未得到唯一可用映射：通过 {len(passed)} 个候选"
            f"（需恰好 1 个）; 失败样例 {failures[:5]}")
    region_id, header_row, proposal, validation = passed[0]
    return {
        "proposal": proposal,
        "validation": validation.to_dict(),
        "region_id": region_id,
        "header_row": header_row,
        "trusted_scope": trusted_scope,
        "profile": profile,
    }


def _build_proposal(*, template: dict, bundle, proposal_id: str,
                    region_id: str, header_row: int,
                    source_ids: list, scope_kind: str) -> dict:
    field_mappings = []
    for mapping in template["field_mappings"]:
        op = dict(mapping["op"])
        op["region"] = region_id
        column = dict(op.get("column") or {})
        if column.get("kind") == "header":
            column["header_row"] = header_row
            op["column"] = column
        rows = dict(op.get("rows") or {})
        if rows.get("kind") == "after_header":
            rows["header_row"] = header_row
            op["rows"] = rows
        field_mappings.append({"field": mapping["field"],
                               "role": mapping["role"], "op": op})
    proposal = {
        "schema_version": 1,
        "proposal_id": proposal_id,
        "bundle_id": bundle.bundle_id,
        "bundle_digest": bundle.digest(),
        "candidate_scope": {"kind": scope_kind, "source_ids": list(source_ids)},
        "region_refs": [region_id],
        "field_mappings": field_mappings,
        "identity_links": template.get("identity_links") or [],
        "profile_refs": [{"name": template["profile_refs"][0]}],
        "evidence_refs": [],
        "unresolved_questions": [],
    }
    if template.get("identity_strategy"):
        proposal["identity_strategy"] = template["identity_strategy"]
    return proposal


class MappingConfirmationService:
    """staging 入口：绑定批次/计划/候选与启用规则，产出冻结映射块。

    P3：:meth:`stage_proposal` 提供**本票提案 staging**（模型/人工已登记
    提案 → 服务端重新提源验证 → v3 origin=proposal 冻结块），与 rule
    staging 互斥来源、同一 confirm 入口消费；不伪造 rule key、不自动
    启用通用规则。
    """

    def __init__(self, db: Database, batches: BatchService,
                 registry: RuleRegistry, proposal_store=None,
                 logger=None) -> None:
        self.db = db
        self.batches = batches
        self.registry = registry
        self.proposal_store = proposal_store
        self.logger = logger
        # AppService 接线：model_jobs / ai 模式提供方（stage_proposal 用）。
        self.model_jobs = None
        self.ai_mode_provider = None

    @staticmethod
    def _ai_mode(provider) -> str:
        if provider is None:
            return "off"
        mode = str(provider() or "off").strip().lower()
        return mode if mode in ("off", "shadow", "assisted") else "off"

    def _load_candidate_bundle(self, batch_id: str, candidate: dict,
                               proposal_id: str):
        """按候选资产清单重提证据束（hash 校验，防替换/篡改）。"""
        refs = [r for r in candidate.get("source_refs") or []
                if str(r.get("sha256") or "").strip()]
        if not refs:
            raise ValidationError("候选未引用任何材料资产")
        bundles: list = []
        manifest: list[str] = []
        for ref in refs:
            sha = str(ref["sha256"]).strip().lower()
            asset = self.db.fetchone(
                "SELECT filename, path FROM batch_assets"
                " WHERE batch_id = ? AND sha256 = ?", (batch_id, sha))
            if asset is None:
                raise ValidationError("候选引用的材料不在批次资产中")
            path = Path(str(asset["path"]))
            if not path.is_file() or sha256_file(path) != sha:
                raise ValidationError(
                    f"批次材料 {asset['filename']} 校验失败（缺失或被篡改），"
                    "已拒绝 staging")
            bundle = extract_workbook(str(path), filename=str(asset["filename"]))
            if not bundle.coverage.get("complete"):
                raise MappingConfirmationError(
                    f"{asset['filename']}: 证据束不完整")
            bundles.append(bundle)
            manifest.append(sha)
        if len(bundles) != 1:
            raise MappingConfirmationError(
                f"候选工作簿数量 {len(bundles)}（首版只支持恰好 1 个），"
                "请拆分后分别处理")
        return bundles[0], sorted(manifest)

    def stage(self, batch_id: str, *, plan_id: str, candidate_key: str,
              rule_key: str, rule_version: int, actor: str,
              reason: str) -> dict:
        """对当前 plan 的一票做映射确认 staging（纯计算 + 提案登记）。

        返回冻结映射块（调用方在 confirm 时随快照发布）；同时在
        mapping_proposals 登记 pending 提案（confirm 成功后在调用方标记
        adopted，失败可拒）。actor/reason 必须有真实值。
        """
        if not isinstance(actor, str) or not actor.strip():
            raise ValidationError("必须提供真实 actor")
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError("必须提供可审计的理由 reason")
        batch = self.batches.require_batch(batch_id)
        if batch["status"] != "open":
            raise ValidationError(
                f"批次状态 {batch['status']} 不允许映射确认 staging")
        plan = self.batches.require_plan(plan_id)
        if str(plan["batch_id"]) != batch_id:
            raise KeyError(plan_id)
        if str(plan["id"]) != str(batch.get("current_plan_id")):
            raise ValidationError(
                "staging 所基于的方案版本已过期，请基于最新方案重试")
        preview = json.loads(str(plan["preview_json"]))
        candidate = next(
            (c for c in preview.get("candidates", [])
             if str(c.get("candidate_id")) == candidate_key), None)
        if candidate is None:
            raise ValidationError(
                f"候选 {candidate_key!r} 不在当前方案中")

        rule = self.registry.require_rule(rule_key, rule_version)
        if rule["status"] != "enabled":
            raise ValidationError(
                f"规则 {rule_key}@{rule_version} 状态为 {rule['status']}，"
                "只有 enabled 规则可用于映射确认（draft 需先经审核启用）")

        # 规则适用性复核（与 match_rules 同一严格语义）：候选类别、映射
        # profile、适用/拒绝条件全部从当前可信候选计算；缺条件/条件不符/
        # 命中拒绝/类别不符一律拒绝，绝不“stage 成功再靠执行期兜底”。
        candidate_kind = str(candidate.get("kind") or "unknown")
        profile_refs = list(rule.get("profile_refs") or [])
        profile_name = profile_refs[0] if len(profile_refs) == 1 else None
        template_kind = (rule.get("mapping_template") or {}).get(
            "candidate_scope_kind")
        if template_kind and template_kind != "unknown" \
                and template_kind != candidate_kind:
            raise MappingConfirmationError(
                f"规则模板的 candidate_scope_kind={template_kind!r} 与候选"
                f"类别 {candidate_kind!r} 不符：不能拿无关类别区域的映射"
                "给本票确认")
        reject_reason = rule_applies(
            rule, kind=candidate_kind, profile=profile_name,
            conditions=_candidate_conditions(candidate))
        if reject_reason is not None:
            raise MappingConfirmationError(
                f"规则 {rule_key}@{rule_version} 不适用于本候选："
                f"{reject_reason}（0 匹配阻断，绝不强行 staging）")

        refs = [r for r in candidate.get("source_refs") or []
                if str(r.get("sha256") or "").strip()]
        if not refs:
            raise ValidationError("候选未引用任何材料资产")
        passed_all: list[dict] = []
        failures: list[str] = []
        for ref in refs:
            sha = str(ref["sha256"]).strip().lower()
            asset = self.db.fetchone(
                "SELECT filename, path FROM batch_assets"
                " WHERE batch_id = ? AND sha256 = ?",
                (batch_id, sha),
            )
            if asset is None:
                raise ValidationError("候选引用的材料不在批次资产中")
            path = Path(str(asset["path"]))
            if not path.is_file() or sha256_file(path) != sha:
                raise ValidationError(
                    f"批次材料 {asset['filename']} 校验失败（缺失或被篡改），"
                    "已拒绝 staging")
            bundle = extract_workbook(str(path),
                                      filename=str(asset["filename"]))
            if not bundle.coverage.get("complete"):
                failures.append(f"{asset['filename']}: 证据束不完整")
                continue
            try:
                instantiated = instantiate_rule_template(
                    rule=rule, bundle=bundle,
                    proposal_id=new_id("prop"))
            except MappingConfirmationError as exc:
                failures.append(f"{asset['filename']}: {exc}")
                continue
            try:
                adapter_result = build_standard_records(
                    bundle, instantiated["proposal"],
                    trusted_scope=instantiated["trusted_scope"])
            except MappingRejectedError as exc:
                failures.append(f"{asset['filename']}: 适配器拒绝 {exc}")
                continue
            passed_all.append({
                "bundle": bundle, "instantiated": instantiated,
                "adapter_result": adapter_result,
                "filename": str(asset["filename"]),
            })
        if len(passed_all) != 1:
            raise MappingConfirmationError(
                f"规则 {rule_key}@{rule_version} 在候选材料上未得到唯一可用"
                f"映射：通过 {len(passed_all)} 个工作簿（需恰好 1 个，"
                "0/多匹配一律阻断）；失败样例 "
                f"{failures[:5]}")
        winner = passed_all[0]
        instantiated = winner["instantiated"]
        adapter_result = winner["adapter_result"]
        proposal_id = instantiated["proposal"]["proposal_id"]

        from cater.core.evidence.bundle import EXTRACTOR_VERSION
        block = build_frozen_block(
            rule_key=rule_key, rule_version=int(rule_version),
            profile=instantiated["profile"],
            proposal=instantiated["proposal"],
            adapter_result=adapter_result,
            trusted_scope=instantiated["trusted_scope"],
            validator_version=VALIDATOR_VERSION,
            extractor_version=EXTRACTOR_VERSION,
            adapter_version=ADAPTER_SCHEMA_VERSION,
            created_by=actor.strip(), created_at=utc_now())

        # 服务端留存（P2 返工）：提案摘要、完整验证结果、冻结块与候选资产
        # 清单全部由服务端计算/保存；确认建票只接受 staged ID，绝不接受
        # 客户端自制块。
        if self.proposal_store is not None:
            self.proposal_store.record_proposal(
                proposal=instantiated["proposal"],
                created_by=actor.strip(), batch_id=batch_id,
                plan_id=str(plan["id"]), candidate_key=candidate_key,
                validation=instantiated["validation"],
                frozen_block=block,
                source_manifest=[str(ref["sha256"]).strip().lower()
                                 for ref in refs])
        if self.logger:
            self.logger.info("mapping_staged", batch_id=batch_id,
                             candidate_key=candidate_key,
                             rule=f"{rule_key}@{rule_version}",
                             mapping_digest=block["mapping_digest"],
                             actor=actor)
        return {
            "block": block,
            "proposal_id": proposal_id,
            "validation": instantiated["validation"],
            "adapter_result": adapter_result,
            "filename": winner["filename"],
        }

    def finalize_proposal(self, proposal_id: str, *, adopted: bool,
                          actor: str, reason: str) -> dict:
        """确认建票后对 staged 提案做采用/拒绝决定（独立可信动作）。

        采用依据是 staging 时服务端保存的完整 ValidationResult（逐条
        checks、无 blocking）；客户端当场提供的 checks 不构成依据。
        未提供 proposal_store 时本方法不可用。

        ADV-3：本方法**不再提供公开采用旁路**——adopted=True 一律拒绝
        （唯一采用路径是 confirm 事务内的受控内部采用，带票域/mode/
        lineage/版本全量复核并与建票同事务）；adopted=False（显式拒绝）
        保留并审计。
        """
        if adopted:
            raise MappingConfirmationError(
                "直接采用已封闭：adopted=True 只能由 batch confirm 事务"
                "执行（per-ticket stage + 票域/mode/lineage 复核 + 建票"
                "同一事务原子采用）。请使用 batch-confirm --staged。")
        if self.proposal_store is None:
            raise MappingConfirmationError(
                "MappingConfirmationService 未配置 proposal_store，"
                "不能登记提案决定")
        return self.proposal_store.decide_proposal(
            proposal_id=proposal_id, adopt=False, actor=actor,
            reason=reason)

    # ------------------------------------------------------------------
    # P3：per-ticket proposal staging（本票采用路径，与 rule staging 互斥）
    # ------------------------------------------------------------------
    def stage_proposal(self, proposal_id: str, *, batch_id: str,
                       plan_id: str, candidate_key: str, actor: str,
                       reason: str) -> dict:
        """把**服务端已登记提案** staging 为本票冻结映射（v3 origin）。

        - 只接受服务端保存的 pending 提案 ID；模型响应/作业完成/普通登记
          绝不自动触发本方法（采用永远起于显式人工动作 actor/reason）；
        - 提案原 payload/digest 不可变；stage ID = proposal_id，首次
          原子写入后块与 staged_context 不可覆盖：同上下文幂等返回完全
          相同块；上下文漂移（plan/fingerprint/资产/scope 变化）显式拒绝
          并要求重新分析，绝不原地重签；
        - 重新从当前可信来源提源（hash 校验）、按服务端票域白名单重跑
          parse + validate + adapter；坏提案/越界引用零 stage 产物、
          拒绝审计落 mapping_stage_events；
        - 模式闸：仅 assisted 登记的提案可在 assisted 模式下 stage；
          shadow 结果不得静默升级（升级=新的 assisted 分析版本）；
        - 不伪造 rule key、不自动启用/停用任何注册表规则。
        """
        if self.proposal_store is None:
            raise MappingConfirmationError(
                "MappingConfirmationService 未配置 proposal_store，"
                "不能做提案 staging")
        if not isinstance(actor, str) or not actor.strip():
            raise ValidationError("必须提供真实 actor（显式人工动作）")
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError("必须提供可审计的理由 reason")
        mode = self._ai_mode(self.ai_mode_provider)
        if mode != "assisted":
            raise MappingConfirmationError(
                f"ai.mode={mode}：模型提案的显式本票 staging 仅在 "
                "assisted 模式可用（shadow 结果不得静默升级采用，"
                "off/shadow 切换后新 stage 按模式策略拒绝）")

        batch = self.batches.require_batch(batch_id)
        if batch["status"] != "open":
            raise ValidationError(
                f"批次状态 {batch['status']} 不允许映射确认 staging")
        plan = self.batches.require_plan(plan_id)
        if str(plan["batch_id"]) != batch_id:
            raise KeyError(plan_id)
        if str(plan["id"]) != str(batch.get("current_plan_id")):
            raise ValidationError(
                "staging 所基于的方案版本已过期，请基于最新方案重试")
        preview = json.loads(str(plan["preview_json"]))
        candidate = next(
            (c for c in preview.get("candidates", [])
             if str(c.get("candidate_id")) == candidate_key), None)
        if candidate is None:
            raise ValidationError(f"候选 {candidate_key!r} 不在当前方案中")

        proposal = self.proposal_store.get_proposal(proposal_id)
        if proposal is None:
            raise KeyError(proposal_id)
        if proposal["status"] != "pending":
            raise MappingConfirmationError(
                f"提案 {proposal_id} 状态为 {proposal['status']}，只有 "
                "pending 提案可 staging（已决定/过期提案绝不重复 stage）")
        if str(proposal.get("batch_id")) != batch_id \
                or str(proposal.get("plan_id")) != str(plan["id"]) \
                or str(proposal.get("candidate_key")) != str(candidate_key):
            raise MappingConfirmationError(
                f"提案 {proposal_id} 与本批次/当前方案/候选不绑定"
                "（别票或旧方案提案绝不能 staging；请对本票重新分析）")
        created_by = str(proposal.get("created_by") or "")
        if not created_by.startswith("model:"):
            raise MappingConfirmationError(
                f"提案 {proposal_id} 登记来源为 {created_by!r}：P3 本票"
                " staging 只接受模型作业登记的提案（人工规则走 rules 通道）")

        # 来源作业 lineage + 模式闸（shadow 登记的提案不可 stage）。
        # 权威条件（P3 初审§2）：作业必须已成功完成且提案已发布
        # （status='succeeded' 且 suggestion_status='recorded'），
        # pending/running/failed/cancelled/rejected 一律拒绝——协调者已
        # 复现仅排除 cancelled 时 pending 作业提案可直达采用链。
        job_id = None
        job_row = None
        if self.model_jobs is None:
            raise MappingConfirmationError(
                "服务未配置模型作业组件：无法复核提案 lineage/授权/版本，"
                "拒绝 staging（fail-closed）")
        job_row = self.db.fetchone(
            "SELECT id, role, mode, status, suggestion_status, input_complete,"
            " proposal_id, request_versions_json, execution_mode,"
            " execution_mode_epoch FROM model_jobs"
            " WHERE proposal_id = ?", (proposal_id,))
        if job_row is None:
            raise MappingConfirmationError(
                f"提案 {proposal_id} 无模型作业 lineage，拒绝 staging")
        if int(job_row["input_complete"] or 0) != 1:
            # ADV-2 纵深：闭包不全的作业结果即使历史遗留登记也不可
            # 进入 staging（发布闸之外的第二道防线）。
            raise MappingConfirmationError(
                f"提案 {proposal_id} 来源作业输入闭包不全"
                "（input_complete=0）：不可 staging，请补齐材料后重新分析")
        if str(job_row["mode"]) != "assisted":
            raise MappingConfirmationError(
                f"提案 {proposal_id} 来源作业为 {job_row['mode']} 模式："
                "shadow 结果不得静默升级为本票采用，请在 assisted 模式"
                "重新分析生成新版本")
        if str(job_row["status"]) != "succeeded" \
                or str(job_row["suggestion_status"]) != "recorded":
            raise MappingConfirmationError(
                f"提案 {proposal_id} 来源作业状态为 "
                f"{job_row['status']}/{job_row['suggestion_status']}："
                "只有成功完成且提案已发布的作业可采用（pending/running/"
                "failed/cancelled/rejected 一律拒绝）")
        if str(job_row["proposal_id"] or "") != str(proposal_id):
            raise MappingConfirmationError(
                f"提案 {proposal_id} 与来源作业 proposal_id 绑定不符："
                "拒绝 staging")
        # P3 二审§3：既有结果必须与**执行时原始受保护请求版本**及
        # ai.mode 授权代次一致；当前 profile 目录/validator/... 漂移
        # 一律显式失效，绝不给旧结果套当前 pin 重签。
        authorization_error = self.model_jobs.adoption_authorization_error(
            dict(job_row))
        if authorization_error:
            self._record_stage_event(
                proposal_id, "reject", actor,
                reason=_clamp_stage_reason(authorization_error),
                plan_id=str(plan["id"]),
                fingerprint=str(plan["source_fingerprint"]),
                detail={"code": "authorization_or_versions_drift"})
            raise MappingConfirmationError(
                f"提案 {proposal_id} 授权/版本已失效：{authorization_error}")
        job_id = str(job_row["id"])

        # 提案原文不可变：重算 digest 必须与服务端登记一致。
        from cater.core.mapping import parse_proposal, ProposalSchemaError
        from .registry import proposal_digest
        try:
            reparsed = parse_proposal(proposal["payload"])
        except ProposalSchemaError as exc:
            raise MappingConfirmationError(
                f"提案 {proposal_id} 原 payload 结构非法："
                f"{'；'.join(exc.reasons)}") from exc
        if proposal_digest(reparsed) != str(proposal.get("proposal_digest")):
            raise MappingConfirmationError(
                f"提案 {proposal_id} digest 与原文不符：payload 不可变，"
                "拒绝 staging")

        scope = self._stage_scope(proposal, batch_id, candidate)
        staged_context = self._build_stage_context(
            proposal, plan, candidate, scope, actor, reason,
            authorization=self._authorization_context(job_row))

        # 先重提源全量重验证（失败=拒绝审计，零 stage 产物）。
        try:
            block = self._build_proposal_block(
                proposal, batch_id, candidate, scope, job_id,
                str(plan["source_fingerprint"]), actor)
        except Exception as exc:
            self._record_stage_event(proposal_id, "reject", actor,
                                     reason=str(exc)[:500],
                                     plan_id=str(plan["id"]),
                                     fingerprint=str(plan["source_fingerprint"]))
            raise
        validation = block.pop("_validation")

        # 首次 stage 原子发布：**取得写锁后、写入前**再做一次最终权威
        # 复核——昂贵构块前的 adoption 检查只作预检；构块期间可能发生
        # mode off/off→assisted（代次撤销）或 profile/minimizer 等版本
        # 漂移，旧 block 绝不能写入。复核失败零 stage/context/block/
        # stage 事件，仅在事务外补 reject 审计。
        authority_error = None
        with self.db.transaction() as conn:
            authority_error = self._stage_final_authority_error(
                conn, proposal_id=proposal_id, plan=plan, batch_id=batch_id,
                candidate_key=candidate_key, staged_context=staged_context)
            if authority_error is None:
                cursor = conn.execute(
                    """
                    UPDATE mapping_proposals
                       SET staged_context_json = ?, frozen_block_json = ?,
                           validation_json = ?, source_manifest_json = ?
                     WHERE proposal_id = ? AND staged_context_json IS NULL
                           AND status = 'pending'
                    """,
                    (json.dumps(staged_context, ensure_ascii=False,
                                sort_keys=True, default=str),
                     json.dumps(block, ensure_ascii=False, sort_keys=True),
                     json.dumps(validation, ensure_ascii=False,
                                sort_keys=True, default=str),
                     json.dumps(sorted(scope["manifest"]),
                                ensure_ascii=False),
                     proposal_id),
                )
                if cursor.rowcount != 1:
                    fresh = self.proposal_store.get_proposal(proposal_id)
                    if fresh is not None and fresh.get("status") != "pending":
                        raise MappingConfirmationError(
                            f"提案 {proposal_id} 在 stage 构建期间被并发"
                            f"决定为 {fresh['status']}：staged 产物拒绝"
                            "写入非 pending 行（零覆盖、零事件），请基于"
                            "当前状态重新处理")
                    existing = fresh.get("staged_context") \
                        if fresh else None
                    if existing == staged_context and \
                            isinstance(fresh.get("frozen_block"), dict):
                        # 同上下文幂等返回：块与上下文不可覆盖。
                        return {"proposal_id": proposal_id,
                                "block": fresh["frozen_block"],
                                "idempotent": True}
                    raise MappingConfirmationError(
                        f"提案 {proposal_id} 已被 staging（上下文不同="
                        "漂移）：块与 context 不可覆盖，请重新分析生成"
                        "新提案")
                self._insert_stage_event_conn(
                    conn, proposal_id, "stage", actor, reason,
                    plan_id=str(plan["id"]),
                    fingerprint=str(plan["source_fingerprint"]),
                    detail={"mapping_digest": block["mapping_digest"],
                            "scope_region_count": len(scope["scope"].get(
                                "region_ids") or [])})
        if authority_error is not None:
            self._record_stage_event(
                proposal_id, "reject", actor,
                reason=_clamp_stage_reason(authority_error),
                plan_id=str(plan["id"]),
                fingerprint=str(plan["source_fingerprint"]),
                detail={"code": "final_stage_authority_failed"})
            raise MappingConfirmationError(
                f"提案 {proposal_id} 最终 stage 权威复核失败："
                f"{authority_error}（零 stage/context/block 产物）")
        if self.logger:
            self.logger.info("mapping_proposal_staged",
                             proposal_id=proposal_id,
                             batch_id=batch_id, candidate_key=candidate_key,
                             actor=actor)
        return {"proposal_id": proposal_id, "block": block,
                "idempotent": False}

    def _stage_final_authority_error(self, conn, *, proposal_id: str,
                                     plan: dict, batch_id: str,
                                     candidate_key: str,
                                     staged_context: dict) -> Optional[str]:
        """stage 写锁内的最终权威复核（返回拒绝原因或 None）。

        复核对象是**事务内重读**的真实行：提案 pending/绑定、作业
        lineage/状态、ai.mode 授权代次、作业原始受保护请求版本、批次
        当前 plan/fingerprint。构块前的检查只是预检；任何构块期间的
        模式/版本/plan 漂移都不得写入旧 block。
        """
        proposal_row = conn.execute(
            "SELECT status, batch_id, plan_id, candidate_key,"
            " proposal_digest FROM mapping_proposals WHERE proposal_id = ?",
            (proposal_id,)).fetchone()
        if proposal_row is None:
            return "提案在 stage 构建期间消失"
        if str(proposal_row["status"]) != "pending":
            return (f"提案已被并发决定为 {proposal_row['status']}")
        if str(proposal_row["batch_id"] or "") != str(batch_id) \
                or str(proposal_row["plan_id"] or "") != str(plan["id"]) \
                or str(proposal_row["candidate_key"] or "") != \
                str(candidate_key):
            return "提案与当前批次/方案/候选绑定已漂移"
        if str(proposal_row["proposal_digest"] or "") != \
                str(staged_context.get("proposal_digest") or ""):
            return "提案 digest 在 stage 构建期间被改写"
        job_row = conn.execute(
            "SELECT id, role, mode, status, suggestion_status,"
            " input_complete, proposal_id, request_versions_json,"
            " execution_mode, execution_mode_epoch FROM model_jobs"
            " WHERE proposal_id = ?", (proposal_id,)).fetchone()
        if job_row is None:
            return "提案无模型作业 lineage"
        job = dict(job_row)
        if str(job["status"]) != "succeeded" \
                or str(job["suggestion_status"]) != "recorded":
            return (f"来源作业状态为 {job['status']}/"
                    f"{job['suggestion_status']}")
        if int(job["input_complete"] or 0) != 1:
            return "来源作业输入闭包不全（input_complete=0）"
        if str(job["proposal_id"] or "") != str(proposal_id):
            return "提案与来源作业 proposal_id 绑定不符"
        if self.model_jobs is None:
            return "服务未配置模型作业组件，无法复核授权"
        authorization_error = self.model_jobs.adoption_authorization_error(
            job)
        if authorization_error:
            return authorization_error
        batch_row = conn.execute(
            "SELECT status, current_plan_id FROM mail_batches WHERE id = ?",
            (batch_id,)).fetchone()
        if batch_row is None or str(batch_row["status"]) != "open" \
                or str(batch_row["current_plan_id"] or "") != str(plan["id"]):
            return "批次状态/当前方案在 stage 构建期间已变化"
        plan_row = conn.execute(
            "SELECT id, batch_id, source_fingerprint FROM batch_plan_versions"
            " WHERE id = ?", (str(plan["id"]),)).fetchone()
        if plan_row is None or str(plan_row["batch_id"]) != str(batch_id) \
                or str(plan_row["source_fingerprint"]) != \
                str(plan["source_fingerprint"]):
            return "方案 fingerprint 在 stage 构建期间已漂移"
        if str(staged_context.get("fingerprint") or "") != \
                str(plan["source_fingerprint"]):
            return "stage 上下文 fingerprint 与当前方案不符"
        return None

    def _stage_scope(self, proposal: dict, batch_id: str,
                     candidate: dict) -> dict:
        """服务端票域（与提交/登记/confirm/重放同一条推导路径）。"""
        from cater.core.mapping import authorized_ticket_scope
        bundle, manifest = self._load_candidate_bundle(
            batch_id, candidate, str(proposal["proposal_id"]))
        scope = authorized_ticket_scope(bundle, candidate)
        if not scope.get("region_ids"):
            raise MappingConfirmationError(
                "服务端票域白名单为空：候选 region 授权不足，拒绝 staging"
                "（未知归属不得自动扩大到整个文件）")
        return {"bundle": bundle, "scope": scope, "manifest": manifest}

    @staticmethod
    def _authorization_context(job_row) -> dict:
        """stage 上下文中的作业授权/原始版本绑定（confirm 可复核）。"""
        from .model_jobs import _canonical
        from .util import sha256_text
        raw = job_row["request_versions_json"] \
            if "request_versions_json" in job_row.keys() else None
        try:
            stored = json.loads(str(raw)) if raw else {}
        except (TypeError, ValueError):
            stored = {}
        return {
            "mode": str(job_row["execution_mode"] or ""),
            "mode_epoch": int(job_row["execution_mode_epoch"] or 0),
            "request_versions_digest": sha256_text(_canonical(stored)),
        }

    @staticmethod
    def _build_stage_context(proposal: dict, plan: dict, candidate: dict,
                             scope: dict, actor: str, reason: str,
                             authorization: Optional[dict] = None) -> dict:
        context = {
            "staged_by": actor.strip(),
            "reason": reason.strip(),
            "plan_id": str(plan["id"]),
            "plan_version": int(plan["version"]),
            "fingerprint": str(plan["source_fingerprint"]),
            "candidate_key": str(candidate.get("candidate_id")),
            "scope": {"source_ids": list(scope["scope"].get("source_ids")),
                      "region_ids": list(scope["scope"].get("region_ids"))},
            "source_manifest": list(scope["manifest"]),
            "proposal_digest": str(proposal.get("proposal_digest")),
            "created_by": str(proposal.get("created_by")),
        }
        if authorization is not None:
            context["authorization"] = dict(authorization)
        return context

    def _build_proposal_block(self, proposal: dict, batch_id: str,
                              candidate: dict, scope: dict,
                              job_id: Optional[str], fingerprint: str,
                              actor: str) -> dict:
        """重提源验证并构造 v3 origin=proposal 冻结块。"""
        from cater.core.evidence.bundle import EXTRACTOR_VERSION
        from cater.core.mapping import (ADAPTER_SCHEMA_VERSION,
                                        VALIDATOR_VERSION,
                                        MappingRejectedError,
                                        build_frozen_block_v3,
                                        build_standard_records,
                                        parse_proposal, validate_mapping)
        bundle = scope["bundle"]
        parsed = parse_proposal(proposal["payload"])
        proposal_data = parsed.to_dict()
        validation = validate_mapping(
            bundle, proposal_data, trusted_scope=scope["scope"])
        blocking = [c for c in validation.checks
                    if c.status == "fail" and c.blocking]
        if blocking:
            codes = sorted({c.rule_id for c in blocking})
            raise MappingConfirmationError(
                f"提案重验证存在 blocking check {codes}，拒绝 staging"
                "（不清洗字段/不补引用修成通过）")
        try:
            adapter_result = build_standard_records(
                bundle, proposal_data, trusted_scope=scope["scope"])
        except MappingRejectedError as exc:
            raise MappingConfirmationError(
                f"提案适配被拒绝：{exc}") from exc
        profile_ref = parsed.profile_refs[0]
        from cater.core.mapping import get_profile
        profile = get_profile(profile_ref["name"])
        if not profile.get("name") or profile.get("version", 0) < 1:
            raise MappingConfirmationError(
                f"提案引用的 profile {profile_ref['name']!r} 未实现")
        origin = {
            "kind": "proposal",
            "proposal_id": str(proposal["proposal_id"]),
            "proposal_digest": str(proposal["proposal_digest"]),
            "recorded_by": str(proposal.get("created_by") or ""),
        }
        if job_id:
            origin["job_id"] = job_id
        block = build_frozen_block_v3(
            origin=origin, profile=profile, proposal=proposal_data,
            adapter_result=adapter_result, trusted_scope=scope["scope"],
            validator_version=VALIDATOR_VERSION,
            extractor_version=EXTRACTOR_VERSION,
            adapter_version=ADAPTER_SCHEMA_VERSION,
            created_by=actor.strip(), created_at=utc_now())
        block["_validation"] = validation.to_dict()
        return block

    def _record_stage_event(self, proposal_id: str, action: str, actor: str,
                            *, reason: str, plan_id: str,
                            fingerprint: str, detail=None) -> None:
        with self.db.transaction() as conn:
            self._insert_stage_event_conn(conn, proposal_id, action, actor,
                                          reason, plan_id=plan_id,
                                          fingerprint=fingerprint,
                                          detail=detail)

    @staticmethod
    def _insert_stage_event_conn(conn, proposal_id: str, action: str,
                                 actor: str, reason: str, *, plan_id: str,
                                 fingerprint: str, detail=None) -> None:
        conn.execute(
            """
            INSERT INTO mapping_stage_events (
                id, proposal_id, action, actor, reason, plan_id,
                fingerprint, detail_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (new_id("mstg"), proposal_id, action, actor.strip(),
             reason.strip(), plan_id, fingerprint,
             json.dumps(detail or {}, ensure_ascii=False,
                        sort_keys=True, default=str), utc_now()),
        )
