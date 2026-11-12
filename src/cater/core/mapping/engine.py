"""映射验证与解析执行（contracts.md §3，阶段 P1.4）。

验证器不盲信提案携带的任何取值：所有操作都在证据束上重新解析，
逐条产出 check（rule_id/version/pass/fail/blocking/expected/observed/
evidence_refs/reason/action），不以置信度阈值代替检查。

阻断语义（任一 blocking 失败即不可进入标准记录适配）：
- 引用伪造：区域/单元格/证据引用不存在，或 digest 与证据束不符；
- 越域：操作触碰 candidate_scope.source_ids 之外的来源；
- 不完整：触碰截断区域，或公式缓存缺失的单元格被当作取值依据；
- 丢行：明细区内有内容但未归属、未声明排除的行（UNEXPLAINED_ROWS）；
- 未审排除：exclusions 声明后仍需独立 review（P2），本轮一律阻断；
- 身份冲突：重复料号未显式声明 row_keyed 行身份策略；
- 关联不符：identity_links 两端规范化身份集合不一致；
- 类型/必填：profile 要求的字段缺失或数值不可解析；
- 多候选冲突：表头文本命中多列（禁止猜测取一）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from ..evidence.bundle import EvidenceBundle, load_bundle
from ..numbertext import normalize_identifier, to_decimal
from ..parsing.headers import normalize_header
from .profiles import PROFILE_UNKNOWN, get_profile
from .proposal import (OP_CELL, OP_COLUMN, MappingProposal,
                       ProposalSchemaError, parse_proposal)

VALIDATOR_VERSION = 1
RESULT_SCHEMA_VERSION = 1

_TOTAL_RE = re.compile(r"^\s*total\b", re.IGNORECASE)
_CELL_REF_RE = re.compile(r"^([A-Z]{1,3})([0-9]+)$")

MAX_OBSERVED = 50  # observed 列表上限，防止验证结果无界膨胀


# ----------------------------------------------------------------------
# ValidationResult
# ----------------------------------------------------------------------

@dataclass
class Check:
    rule_id: str
    status: str                       # pass | fail
    blocking: bool
    scope: str = ""
    expected: Any = None
    observed: Any = None
    evidence_refs: list = field(default_factory=list)
    reason: str = ""
    action: str = ""
    rule_version: int = VALIDATOR_VERSION

    def to_dict(self) -> dict:
        return {"rule_id": self.rule_id, "rule_version": self.rule_version,
                "status": self.status, "blocking": self.blocking,
                "scope": self.scope, "expected": self.expected,
                "observed": self.observed,
                "evidence_refs": list(self.evidence_refs),
                "reason": self.reason, "action": self.action}


@dataclass
class ValidationResult:
    bundle_id: str
    proposal_id: str
    checks: list = field(default_factory=list)    # list[Check]
    schema_version: int = RESULT_SCHEMA_VERSION

    @property
    def blocking(self) -> bool:
        return any(c.status == "fail" and c.blocking for c in self.checks)

    @property
    def result_id(self) -> str:
        from ..evidence.bundle import stable_id
        return stable_id("vr", ["validation", VALIDATOR_VERSION,
                                self.bundle_id, self.proposal_id,
                                [c.rule_id + c.status for c in self.checks]])

    def to_dict(self) -> dict:
        return {"schema_version": self.schema_version,
                "result_id": self.result_id,
                "bundle_id": self.bundle_id,
                "proposal_id": self.proposal_id,
                "blocking": self.blocking,
                "checks": [c.to_dict() for c in self.checks]}

    def check(self, rule_id: str) -> Optional[Check]:
        for c in self.checks:
            if c.rule_id == rule_id:
                return c
        return None


def _fail_only(bundle_id: str, proposal_id: str, check: Check) -> ValidationResult:
    return ValidationResult(bundle_id=bundle_id, proposal_id=proposal_id,
                            checks=[check])


# ----------------------------------------------------------------------
# 解析器：在证据束上重新执行声明式操作
# ----------------------------------------------------------------------

@dataclass
class ResolvedValue:
    row: int
    locator: dict
    evidence_id: str
    raw: Any
    raw_type: str
    formula: Optional[str] = None
    cache_present: Optional[bool] = None

    def source_dict(self) -> dict:
        d = dict(self.locator)
        d["evidence_id"] = self.evidence_id
        return d


class Resolver:
    """证据束索引与操作解析（每次验证重建，不缓存跨调用状态）。"""

    def __init__(self, bundle: EvidenceBundle):
        self.bundle = bundle
        self.regions = {r.region_id: r for r in bundle.regions}
        self.sources = {s.source_id: s for s in bundle.sources}
        self.cells_by_id = {}
        self._grid = {}        # region_id -> {(row, col): EvidenceCell}
        self._rows = {}        # region_id -> {row: [EvidenceCell]}
        for region in bundle.regions:
            grid = {}
            rows = {}
            for cell in region.cells:
                self.cells_by_id[cell.evidence_id] = cell
                pos = self._position(region, cell)
                if pos is not None:
                    grid[pos] = cell
                    rows.setdefault(pos[0], []).append(cell)
            self._grid[region.region_id] = grid
            self._rows[region.region_id] = rows

    @staticmethod
    def _position(region, cell) -> Optional[tuple]:
        loc = cell.locator
        if region.kind == "sheet":
            m = _CELL_REF_RE.match(str(loc.get("cell", "")))
            if not m:
                return None
            col = 0
            for ch in m.group(1):
                col = col * 26 + ord(ch) - 64
            return (int(m.group(2)), col)
        if region.kind == "table":
            return (int(loc.get("row", 0)), int(loc.get("col", 0)))
        return (int(loc.get("line", 0)), 1)

    @staticmethod
    def _to_resolved(cell, row: int) -> ResolvedValue:
        return ResolvedValue(row=row, locator=cell.locator,
                             evidence_id=cell.evidence_id,
                             raw=cell.raw_value, raw_type=cell.raw_type,
                             formula=cell.formula,
                             cache_present=cell.cache_present)

    # ------------------------------------------------------------------

    def resolve_cell(self, region_id: str, op: dict) -> tuple[Optional[ResolvedValue], list[str]]:
        region = self.regions.get(region_id)
        if region is None:
            return None, [f"区域 {region_id} 不存在"]
        errors = []
        if region.kind == "sheet":
            if "cell" not in op:
                return None, [f"sheet 区域 {region.locator} 的 cell 操作需要 A1 定位"]
            m = _CELL_REF_RE.match(op["cell"])
            col = 0
            for ch in m.group(1):
                col = col * 26 + ord(ch) - 64
            pos = (int(m.group(2)), col)
        else:
            if "row" not in op or "col" not in op:
                return None, [f"{region.kind} 区域的 cell 操作需要 row/col 定位"]
            pos = (int(op["row"]), int(op["col"]))
        cell = self._grid[region_id].get(pos)
        if cell is None:
            return None, [f"区域 {region.locator} 内 {pos} 无证据单元格"
                          "（空单元格不能被引用为取值依据）"]
        return self._to_resolved(cell, pos[0]), errors

    def resolve_column(self, region_id: str, op: dict
                       ) -> tuple[list, list[str], Optional[int]]:
        """返回 (values, errors, first_detail_row)。values 含 None 占位行。

        None 占位：行范围内该列为空的行也返回（raw=None），由覆盖检查
        决定是否为未解释行；绝不静默跳过造成丢行。
        """
        region = self.regions.get(region_id)
        if region is None:
            return [], [f"区域 {region_id} 不存在"], None
        if region.kind == "text":
            return [], [f"text 区域 {region.locator} 不支持 column 操作"
                        "（无表格列结构）"], None
        errors = []
        grid = self._grid[region_id]
        rows_map = self._rows[region_id]

        column = op["column"]
        if column["kind"] == "index":
            col = column["index"]
        else:
            header_row = column["header_row"]
            wanted = normalize_header(column["text"])
            hits = [c for (r, c), cell in grid.items()
                    if r == header_row
                    and normalize_header(cell.raw_value) == wanted]
            cols = sorted(set(hits))
            if not cols:
                return [], [f"区域 {region.locator} 第 {header_row} 行未找到"
                            f"表头 {column['text']!r}"], None
            if len(cols) > 1:
                return [], [f"区域 {region.locator} 第 {header_row} 行表头"
                            f" {column['text']!r} 命中多列 {cols}，"
                            "多候选冲突禁止猜测取一"], None
            col = cols[0]

        rows = op["rows"]
        if rows["kind"] == "explicit":
            first, last = rows["first"], rows["last"]
        else:
            first = rows["header_row"] + 1
            candidates = sorted(r for r in rows_map if r >= first)
            # TOTAL 行必须在有内容的候选行范围内：命中空尾部行不算停止
            candidates = [r for r in candidates
                          if any(c.raw_value not in (None, "")
                                 for c in rows_map.get(r, []))]
            last = candidates[-1] if candidates else first - 1
            if rows["stop_at"] == "total":
                for r in candidates:
                    row_cells = rows_map.get(r, [])
                    if any(isinstance(c.raw_value, str)
                           and _TOTAL_RE.match(c.raw_value)
                           for c in row_cells):
                        last = r - 1
                        break
        values = []
        for r in range(first, last + 1):
            cell = grid.get((r, col))
            if cell is None:
                values.append(ResolvedValue(
                    row=r, locator={"region": region_id, "row": r, "col": col},
                    evidence_id="", raw=None, raw_type="blank"))
            else:
                values.append(self._to_resolved(cell, r))
        return values, errors, first

    def rows_with_content(self, region_id: str, first: int, last: int) -> list:
        """[first,last] 内含任意非空证据单元格的行号（覆盖复核用）。"""
        rows_map = self._rows.get(region_id, {})
        return [r for r in sorted(rows_map)
                if first <= r <= last
                and any(c.raw_value not in (None, "") for c in rows_map[r])]


# ----------------------------------------------------------------------
# 验证器
# ----------------------------------------------------------------------

def _norm(v: ValidationResult, check: Check) -> None:
    v.checks.append(check)


def validate_mapping(bundle: Any, proposal_data: Any) -> ValidationResult:
    """验证提案；返回逐条 check 的 ValidationResult（不抛业务异常）。"""
    if isinstance(bundle, dict):
        bundle = load_bundle(bundle)  # 伪造 digest/ID 在此即被拒绝
    bundle_id = bundle.bundle_id
    proposal_id = ""
    if isinstance(proposal_data, dict):
        proposal_id = str(proposal_data.get("proposal_id") or "")

    # 1) schema 严格解析（任意表达式/审批伪造/未知操作在此拒绝）
    try:
        proposal = parse_proposal(proposal_data)
    except ProposalSchemaError as exc:
        return _fail_only(bundle_id, proposal_id, Check(
            rule_id="SCHEMA_VALID", status="fail", blocking=True,
            expected=f"schema_version=1 的受限声明式提案",
            observed=exc.reasons[:MAX_OBSERVED],
            reason="提案结构非法（可能含未知字段/操作、审批伪造或越界参数）",
            action="由提案方按受限 schema 重新生成，不接受人工修补字段"))
    v = ValidationResult(bundle_id=bundle_id, proposal_id=proposal.proposal_id)
    _norm(v, Check(rule_id="SCHEMA_VALID", status="pass", blocking=True,
                   scope=f"schema_version={proposal.schema_version}"))

    resolver = Resolver(bundle)

    # 2) digest 绑定：提案必须引用当前证据束的真实摘要
    ok = proposal.bundle_id == bundle.bundle_id and \
        proposal.bundle_digest == bundle.digest()
    _norm(v, Check(rule_id="BUNDLE_DIGEST", status="pass" if ok else "fail",
                   blocking=True,
                   expected={"bundle_id": bundle.bundle_id,
                             "digest": bundle.digest()},
                   observed=None if ok else {
                       "bundle_id": proposal.bundle_id,
                       "digest": proposal.bundle_digest},
                   reason="" if ok else "提案与证据束摘要不符（疑似伪造/过期引用）",
                   action="" if ok else "重新基于当前证据束生成提案"))

    # 3) 引用存在 + 来源范围
    missing_refs = [e for e in proposal.evidence_refs
                    if e not in resolver.cells_by_id]
    scope_sources = set(proposal.candidate_scope["source_ids"])
    unknown_sources = [s for s in scope_sources if s not in resolver.sources]
    touched_regions = set(proposal.region_refs)
    for m in proposal.field_mappings:
        touched_regions.add(m["op"].get("region"))
    for link in proposal.identity_links:
        for side in ("left", "right"):
            touched_regions.add(link[side]["region"])
    # 排除声明同样必须限定在票域内（跨票排除会制造静默丢行）
    for ex in proposal.exclusions:
        touched_regions.add(ex["region"])
    touched_regions.discard(None)
    missing_regions = sorted(r for r in touched_regions
                             if r not in resolver.regions)
    out_of_scope = sorted(
        r for r in touched_regions
        if r in resolver.regions
        and resolver.regions[r].source_id not in scope_sources)
    refs_ok = not missing_refs and not missing_regions and not unknown_sources
    _norm(v, Check(rule_id="REFS_EXIST", status="pass" if refs_ok else "fail",
                   blocking=True,
                   observed=None if refs_ok else {
                       "evidence_refs": missing_refs[:MAX_OBSERVED],
                       "regions": missing_regions,
                       "sources": unknown_sources},
                   reason="" if refs_ok else "引用不存在的证据/区域/来源",
                   action="" if refs_ok else "仅引用当前证据束内的稳定 ID"))
    _norm(v, Check(rule_id="SCOPE_SOURCES",
                   status="pass" if not out_of_scope else "fail",
                   blocking=True, scope=",".join(sorted(scope_sources)),
                   observed=None if not out_of_scope else out_of_scope,
                   reason="" if not out_of_scope else
                   "操作触碰候选票域之外的来源（跨票/跨来源禁止）",
                   action="" if not out_of_scope else "限定在 candidate_scope 来源内"))

    # 4) 完整性：截断区域不得作为映射依据
    truncated = sorted(r for r in touched_regions
                       if r in resolver.regions
                       and resolver.regions[r].truncated)
    _norm(v, Check(rule_id="COVERAGE_COMPLETE",
                   status="pass" if not truncated else "fail",
                   blocking=True,
                   observed=None if not truncated else truncated,
                   reason="" if not truncated else
                   "证据区域被容量上限截断，完整性不能宣称",
                   action="" if not truncated else
                   "补齐材料或拆分后重提，不得以截断证据交付"))

    # 5) profile 已知性
    unknown_profiles = [p["name"] for p in proposal.profile_refs
                        if get_profile(p["name"]) is PROFILE_UNKNOWN]
    _norm(v, Check(rule_id="PROFILE_KNOWN",
                   status="pass" if not unknown_profiles else "fail",
                   blocking=True,
                   observed=None if not unknown_profiles else unknown_profiles,
                   reason="" if not unknown_profiles else
                   "引用了未实现的 profile（模型不能自带计算逻辑）",
                   action="" if not unknown_profiles else
                   "仅使用已注册并版本化的代码 profile"))

    # 6) 逐字段解析（引用存在性/表头冲突/缓存缺失）
    resolved: dict[str, list] = {}
    resolve_errors: dict[str, list] = {}
    cache_missing: list = []
    for m in proposal.field_mappings:
        name = m["field"]
        op = m["op"]
        if resolver.regions.get(op["region"]) is None:
            resolved[name] = []
            continue  # REFS_EXIST/SCOPE_SOURCES 已逐条记录，这里不再重复
        if op["op"] == OP_CELL:
            value, errors = resolver.resolve_cell(op["region"], op)
            values = [value] if value is not None else []
        else:
            values, errors, _first = resolver.resolve_column(op["region"], op)
        if errors:
            resolve_errors[name] = errors
        resolved[name] = values
        for item in values:
            if item is not None and item.formula is not None and \
                    item.cache_present is False:
                cache_missing.append(item.source_dict())
    _norm(v, Check(rule_id="REFS_RESOLVE",
                   status="pass" if not resolve_errors else "fail",
                   blocking=True,
                   observed=None if not resolve_errors else
                   {k: e[:3] for k, e in resolve_errors.items()},
                   reason="" if not resolve_errors else
                   "字段映射无法在证据上解析（含表头缺失/多候选冲突）",
                   action="" if not resolve_errors else
                   "修正映射引用或交人工核对，禁止猜测取一"))
    _norm(v, Check(rule_id="FORMULA_CACHE",
                   status="pass" if not cache_missing else "fail",
                   blocking=True,
                   observed=None if not cache_missing else
                   cache_missing[:MAX_OBSERVED],
                   reason="" if not cache_missing else
                   "映射读取了缓存缺失的公式单元格，不能当作零或空值处理",
                   action="" if not cache_missing else
                   "请在 Excel 中重算保存后重发附件"))

    # 7) 行覆盖：明细区有内容的行必须全部归属或显式（待审）排除
    identity_field = _identity_field(proposal)
    unexplained: dict[str, list] = {}
    if identity_field and identity_field in resolved and \
            not resolve_errors.get(identity_field):
        identity_values = resolved[identity_field]
        id_mapping = next(m for m in proposal.field_mappings
                          if m["field"] == identity_field)
        region_id = id_mapping["op"]["region"]
        if identity_values:
            consumed = {item.row for item in identity_values
                        if item.raw not in (None, "")}
            rows_declared = {item.row for item in identity_values}
            excluded = set()
            for ex in proposal.exclusions:
                if ex["region"] == region_id:
                    excluded.update(ex["rows"])
            first, last = min(rows_declared), max(rows_declared)
            # 声明范围之外、到区域已用范围末尾的有内容行同样必须可解释：
            # 明细区溢出（声明 8-9 而 10 行有料号）属于未解释区域；
            # 扫描在 TOTAL 行处停止（合计行结束明细块，不算业务行）。
            used_last = (resolver.regions[region_id].used_range or {}
                         ).get("last_row", last)
            rows_map = resolver._rows.get(region_id, {})
            content_rows = set()
            for r in sorted(rows_map):
                if r < first or r > used_last:
                    continue
                row_cells = rows_map[r]
                if any(c.raw_value not in (None, "") for c in row_cells):
                    content_rows.add(r)
                if any(isinstance(c.raw_value, str)
                       and _TOTAL_RE.match(c.raw_value) for c in row_cells):
                    break  # TOTAL 行结束明细块
            missing = sorted(content_rows - consumed - excluded)
            if missing:
                unexplained[region_id] = missing
    _norm(v, Check(rule_id="ROW_COVERAGE",
                   status="pass" if not unexplained else "fail",
                   blocking=True,
                   expected="明细区有内容的行全部归属或声明排除",
                   observed=None if not unexplained else
                   {k: rows[:MAX_OBSERVED] for k, rows in unexplained.items()},
                   reason="" if not unexplained else
                   "明细区存在未归属的有内容行（静默丢行禁止）",
                   action="" if not unexplained else
                   "扩展映射覆盖该行，或由审核人按范围声明排除（P2 review）"))

    # 8) 排除声明：必须经独立 review，提案自身不能放行
    has_exclusions = bool(proposal.exclusions)
    _norm(v, Check(rule_id="EXCLUSIONS_REVIEW",
                   status="fail" if has_exclusions else "pass",
                   blocking=True,
                   observed=None if not has_exclusions else
                   [{"region": ex["region"], "rows": ex["rows"][:MAX_OBSERVED],
                     "reason": ex["reason"]}
                    for ex in proposal.exclusions],
                   reason="提案声明了排除行；排除必须经独立 review 对象批准，"
                          "本轮无 review 一律阻断" if has_exclusions else "",
                   action="由审核人以 review 对象按范围/理由批准排除（P2）"
                          if has_exclusions else ""))

    # 9) 重复身份：默认阻断；显式 row_keyed 策略下行身份区分、非阻断提示
    duplicates: list = []
    if identity_field and identity_field in resolved:
        seen: dict[str, list] = {}
        for item in resolved[identity_field]:
            if item.raw in (None, ""):
                continue
            key = normalize_identifier(item.raw)
            seen.setdefault(key, []).append(item.row)
        duplicates = sorted(k for k, rows in seen.items() if len(rows) > 1)
    if duplicates and proposal.identity_strategy == "row_keyed":
        _norm(v, Check(rule_id="DUPLICATE_IDENTITY", status="pass",
                       blocking=False,
                       observed=duplicates[:MAX_OBSERVED],
                       reason="重复身份已按稳定行身份区分（row_keyed 策略），"
                              "记录以行号区分，不得 dict 覆盖丢行"))
    else:
        _norm(v, Check(rule_id="DUPLICATE_IDENTITY",
                       status="pass" if not duplicates else "fail",
                       blocking=True,
                       observed=None if not duplicates else
                       duplicates[:MAX_OBSERVED],
                       reason="" if not duplicates else
                       "重复身份值未声明行身份策略，直接按键合并会丢行",
                       action="" if not duplicates else
                       "确认重复为真实多行后声明 identity_strategy=row_keyed，"
                       "或修正来源"))

    # 10) 身份关联：两端规范化身份集合必须精确一致
    link_failures = []
    mapping_regions = {m["field"]: m["op"].get("region")
                       for m in proposal.field_mappings}
    for link in proposal.identity_links:
        left, right = link["left"], link["right"]
        region_mismatch = any(
            mapping_regions.get(side["field"]) not in (None, side["region"])
            for side in (left, right))
        if region_mismatch:
            link_failures.append({"left": left, "right": right,
                                  "problem": "region_mismatch"})
            continue
        lvals = resolved.get(left["field"]) or []
        rvals = resolved.get(right["field"]) or []
        lset = {normalize_identifier(i.raw) for i in lvals
                if i.raw not in (None, "")}
        rset = {normalize_identifier(i.raw) for i in rvals
                if i.raw not in (None, "")}
        if not lset or not rset:
            link_failures.append({"left": left, "right": right,
                                  "problem": "empty_side"})
        elif lset != rset:
            link_failures.append({
                "left": left, "right": right,
                "only_left": sorted(lset - rset)[:MAX_OBSERVED],
                "only_right": sorted(rset - lset)[:MAX_OBSERVED]})
    _norm(v, Check(rule_id="IDENTITY_LINK",
                   status="pass" if not link_failures else "fail",
                   blocking=True,
                   observed=None if not link_failures else link_failures,
                   reason="" if not link_failures else
                   "按身份关联两端集合不一致（跨来源串值/漏行风险）",
                   action="" if not link_failures else
                   "核对两端身份来源，不得取交集/并集放行"))

    # 11) 类型与必填（按 profile；数值经 to_decimal 复核，不盲信原值形态）
    profile = _primary_profile(proposal)
    type_failures = []
    if profile is not PROFILE_UNKNOWN:
        for name in profile["required"]:
            if name not in resolved or not any(
                    i.raw not in (None, "") for i in resolved.get(name, [])):
                type_failures.append({"field": name, "problem": "missing"})
        id_rows = {i.row for i in resolved.get(identity_field, [])
                   if i.raw not in (None, "")} if identity_field else set()
        for name in profile["numeric"]:
            if name not in resolved:
                continue
            for item in resolved[name]:
                if item.row not in id_rows or item.raw in (None, ""):
                    continue
                if to_decimal(item.raw) is None:
                    type_failures.append({
                        "field": name, "row": item.row,
                        "problem": "not_numeric",
                        "observed": str(item.raw)[:80]})
    _norm(v, Check(rule_id="FIELD_TYPES",
                   status="pass" if not type_failures else "fail",
                   blocking=True,
                   scope=profile["name"] if profile else "",
                   observed=None if not type_failures else
                   type_failures[:MAX_OBSERVED],
                   reason="" if not type_failures else
                   "必填字段缺失或数值字段不可解析",
                   action="" if not type_failures else
                   "补齐来源数据或修正映射后重提"))
    return v


def _identity_field(proposal: MappingProposal) -> Optional[str]:
    profile = _primary_profile(proposal)
    if profile is not PROFILE_UNKNOWN:
        return profile["identity_field"]
    detail = [m["field"] for m in proposal.field_mappings
              if m.get("role") == "detail"]
    return detail[0] if detail else None


def _primary_profile(proposal: MappingProposal):
    if not proposal.profile_refs:
        return PROFILE_UNKNOWN
    return get_profile(proposal.profile_refs[0]["name"])
