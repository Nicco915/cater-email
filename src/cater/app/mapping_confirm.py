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
    """staging 入口：绑定批次/计划/候选与启用规则，产出冻结映射块。"""

    def __init__(self, db: Database, batches: BatchService,
                 registry: RuleRegistry, proposal_store=None,
                 logger=None) -> None:
        self.db = db
        self.batches = batches
        self.registry = registry
        self.proposal_store = proposal_store
        self.logger = logger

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
        """
        if self.proposal_store is None:
            raise MappingConfirmationError(
                "MappingConfirmationService 未配置 proposal_store，"
                "不能登记提案决定")
        return self.proposal_store.decide_proposal(
            proposal_id=proposal_id, adopt=adopted, actor=actor,
            reason=reason)
