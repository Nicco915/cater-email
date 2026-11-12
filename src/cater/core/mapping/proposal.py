"""映射提案（MappingProposal）受限 schema（contracts.md §2，阶段 P1.3）。

提案是“建议”，不是事实或批准：
- 只允许枚举定义的有限声明式操作：单元格引用（``cell``）、列/行区引用
  （``column``）、按身份关联（``identity_links``）、调用已实现的代码
  profile（``profile_refs``）；首版没有任何任意表达式/公式/代码执行入口，
  计算只能调用代码内版本化规则；
- 严格反序列化：未知字段、未知版本、未知操作、非法类型（bool 冒充
  number）、超长字符串、越界行号一律拒绝；提案不得携带
  approved/ready/actor/ignore_blocking 等审批或最终值覆盖字段
  （``FORBIDDEN_KEYS``），伪造即整体拒绝；
- 提案通过 ``bundle_digest`` 绑定证据束；验证层重新读取证据复核，
  不盲信提案携带的任何取值。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

SCHEMA_VERSION = 1

MAX_MAPPINGS = 200
MAX_ROWS_PER_OP = 5_000
MAX_STR = 500
MAX_QUESTIONS = 100
MAX_EXCLUSIONS = 200

OP_CELL = "cell"
OP_COLUMN = "column"
OP_TYPES = (OP_CELL, OP_COLUMN)

SCOPE_KINDS = ("parts", "machine", "unknown")
ROLES = ("detail", "scalar")
STOP_AT = ("total", "end")
IDENTITY_STRATEGIES = ("row_keyed",)

_FIELD_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CELL_RE = re.compile(r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")
_REGION_RE = re.compile(r"^reg_[0-9a-f]{24}$")
_EVIDENCE_RE = re.compile(r"^ev_[0-9a-f]{24}$")
_SOURCE_RE = re.compile(r"^src_[0-9a-f]{24}$")
_BUNDLE_RE = re.compile(r"^eb_[0-9a-f]{24}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,128}$")

# 审批/覆盖类字段：模型提案绝不允许携带（防伪造审批与最终值覆盖）。
FORBIDDEN_KEYS = ("approved", "ready", "actor", "reviewer", "ignore_blocking",
                  "final_output", "value_override", "review")

_TOP_KEYS = {"schema_version", "proposal_id", "bundle_id", "bundle_digest",
             "candidate_scope", "region_refs", "field_mappings",
             "identity_links", "profile_refs", "evidence_refs",
             "unresolved_questions", "identity_strategy", "exclusions",
             "confidence"}
_SCOPE_KEYS = {"kind", "source_ids", "ticket_ref"}
_MAPPING_KEYS = {"field", "role", "op"}
_LINK_KEYS = {"left", "right"}
_LINK_SIDE_KEYS = {"field", "region"}
_PROFILE_KEYS = {"name", "params"}
_QUESTION_KEYS = {"question", "evidence_refs"}
_EXCLUSION_KEYS = {"region", "rows", "reason"}


class ProposalSchemaError(ValueError):
    """提案结构非法（收集全部原因后一次性抛出）。"""

    def __init__(self, reasons: list):
        self.reasons = list(reasons)
        super().__init__("; ".join(self.reasons))


@dataclass
class MappingProposal:
    proposal_id: str
    bundle_id: str
    bundle_digest: str
    candidate_scope: dict
    field_mappings: list = field(default_factory=list)
    region_refs: list = field(default_factory=list)
    identity_links: list = field(default_factory=list)
    profile_refs: list = field(default_factory=list)
    evidence_refs: list = field(default_factory=list)
    unresolved_questions: list = field(default_factory=list)
    identity_strategy: Optional[str] = None
    exclusions: list = field(default_factory=list)
    confidence: Optional[float] = None
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict:
        d = {
            "schema_version": self.schema_version,
            "proposal_id": self.proposal_id,
            "bundle_id": self.bundle_id,
            "bundle_digest": self.bundle_digest,
            "candidate_scope": self.candidate_scope,
            "region_refs": self.region_refs,
            "field_mappings": self.field_mappings,
            "identity_links": self.identity_links,
            "profile_refs": self.profile_refs,
            "evidence_refs": self.evidence_refs,
            "unresolved_questions": self.unresolved_questions,
            "exclusions": self.exclusions,
        }
        if self.identity_strategy is not None:
            d["identity_strategy"] = self.identity_strategy
        if self.confidence is not None:
            d["confidence"] = self.confidence
        return d


# ----------------------------------------------------------------------
# 严格校验辅助
# ----------------------------------------------------------------------

def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _check_keys(errors: list, obj: Any, allowed: set, what: str) -> bool:
    if not isinstance(obj, dict):
        errors.append(f"{what} 必须是对象")
        return False
    for key in obj:
        if key in FORBIDDEN_KEYS:
            errors.append(f"{what} 含禁止字段 {key!r}（提案不能自我审批/覆盖取值）")
    extra = set(obj) - allowed - set(FORBIDDEN_KEYS)
    if extra:
        errors.append(f"{what} 含未知字段 {sorted(extra)}")
    return not extra and not (set(obj) & set(FORBIDDEN_KEYS))


def _check_str(errors: list, v: Any, what: str, pattern: Optional[re.Pattern] = None,
               max_len: int = MAX_STR) -> bool:
    if not isinstance(v, str) or not v.strip() or len(v) > max_len:
        errors.append(f"{what} 必须是 1..{max_len} 字符的非空字符串")
        return False
    if pattern is not None and not pattern.match(v):
        errors.append(f"{what} 格式非法：{v!r}")
        return False
    return True


def _check_id_list(errors: list, v: Any, what: str,
                   pattern: re.Pattern) -> bool:
    if not isinstance(v, list) or any(not isinstance(x, str) for x in v):
        errors.append(f"{what} 必须是字符串数组")
        return False
    bad = [x for x in v if not pattern.match(x)]
    if bad:
        errors.append(f"{what} 含非法引用 {bad[:3]}")
        return False
    return True


def _check_rows_spec(errors: list, rows: Any, what: str) -> None:
    if not isinstance(rows, dict):
        errors.append(f"{what}.rows 必须是对象")
        return
    kind = rows.get("kind")
    if kind == "explicit":
        allowed = {"kind", "first", "last"}
        if set(rows) - allowed:
            errors.append(f"{what}.rows 含未知字段 {sorted(set(rows) - allowed)}")
        first, last = rows.get("first"), rows.get("last")
        if not _is_int(first) or not _is_int(last) or first < 1 or last < first:
            errors.append(f"{what}.rows explicit 需要 1<=first<=last 的整数")
        elif last - first + 1 > MAX_ROWS_PER_OP:
            errors.append(f"{what}.rows 超出单次行数上限 {MAX_ROWS_PER_OP}")
    elif kind == "after_header":
        allowed = {"kind", "header_row", "stop_at"}
        if set(rows) - allowed:
            errors.append(f"{what}.rows 含未知字段 {sorted(set(rows) - allowed)}")
        if not _is_int(rows.get("header_row")) or rows.get("header_row") < 1:
            errors.append(f"{what}.rows.header_row 必须是正整数")
        if rows.get("stop_at") not in STOP_AT:
            errors.append(f"{what}.rows.stop_at 仅支持 {STOP_AT}")
    else:
        errors.append(f"{what}.rows.kind 未知：{kind!r}（无任意行表达式）")


def _check_column_spec(errors: list, column: Any, what: str) -> None:
    if not isinstance(column, dict):
        errors.append(f"{what}.column 必须是对象")
        return
    kind = column.get("kind")
    if kind == "index":
        if set(column) - {"kind", "index"}:
            errors.append(f"{what}.column 含未知字段")
        index = column.get("index")
        if not _is_int(index) or not 1 <= index <= 16_384:
            errors.append(f"{what}.column.index 必须是 1..16384 的整数")
    elif kind == "header":
        if set(column) - {"kind", "text", "header_row"}:
            errors.append(f"{what}.column 含未知字段")
        _check_str(errors, column.get("text"), f"{what}.column.text")
        if not _is_int(column.get("header_row")) or column.get("header_row") < 1:
            errors.append(f"{what}.column.header_row 必须是正整数")
    else:
        errors.append(f"{what}.column.kind 未知：{kind!r}")


def _check_op(errors: list, op: Any, what: str) -> None:
    if not isinstance(op, dict):
        errors.append(f"{what}.op 必须是对象")
        return
    kind = op.get("op")
    if kind == OP_CELL:
        allowed = {"op", "region", "cell", "row", "col"}
        if set(op) - allowed:
            errors.append(f"{what}.op 含未知字段 {sorted(set(op) - allowed)}")
        _check_str(errors, op.get("region"), f"{what}.op.region", _REGION_RE)
        has_a1 = "cell" in op
        has_rc = "row" in op or "col" in op
        if has_a1 and has_rc:
            errors.append(f"{what}.op 不能同时给 cell 与 row/col")
        elif has_a1:
            _check_str(errors, op.get("cell"), f"{what}.op.cell", _CELL_RE)
        elif has_rc:
            for key in ("row", "col"):
                if not _is_int(op.get(key)) or not 1 <= op[key] <= 1_000_000:
                    errors.append(f"{what}.op.{key} 必须是 1..1000000 的整数")
        else:
            errors.append(f"{what}.op 缺少 cell 或 row/col 定位")
    elif kind == OP_COLUMN:
        allowed = {"op", "region", "column", "rows"}
        if set(op) - allowed:
            errors.append(f"{what}.op 含未知字段 {sorted(set(op) - allowed)}")
        _check_str(errors, op.get("region"), f"{what}.op.region", _REGION_RE)
        _check_column_spec(errors, op.get("column"), what)
        _check_rows_spec(errors, op.get("rows"), what)
    else:
        # 任意表达式/文件路径/代码/SQL 在此 schema 中根本无法表达；
        # 未知操作一律拒绝，不新增隐式求值入口。
        errors.append(f"{what}.op.op 未知操作：{kind!r}"
                      "（仅允许 cell/column 声明式引用）")


def parse_proposal(data: Any) -> MappingProposal:
    """严格解析；任何结构问题抛 :class:`ProposalSchemaError`（含全部原因）。"""
    errors: list = []
    if not _check_keys(errors, data, _TOP_KEYS, "proposal"):
        raise ProposalSchemaError(errors)

    version = data.get("schema_version")
    if not _is_int(version) or version != SCHEMA_VERSION:
        errors.append(f"不支持的 schema_version={version!r}（仅支持 {SCHEMA_VERSION}）")

    proposal_id = data.get("proposal_id")
    _check_str(errors, proposal_id, "proposal_id", _ID_RE)
    bundle_id = data.get("bundle_id")
    _check_str(errors, bundle_id, "bundle_id", _BUNDLE_RE)
    digest = data.get("bundle_digest")
    _check_str(errors, digest, "bundle_digest", _DIGEST_RE)

    scope = data.get("candidate_scope")
    if _check_keys(errors, scope, _SCOPE_KEYS, "candidate_scope"):
        if scope.get("kind") not in SCOPE_KINDS:
            errors.append(f"candidate_scope.kind 非法：{scope.get('kind')!r}")
        source_ids = scope.get("source_ids")
        if not _check_id_list(errors, source_ids, "candidate_scope.source_ids",
                              _SOURCE_RE) or not source_ids:
            errors.append("candidate_scope.source_ids 必须是非空 src_ 引用数组")
        if "ticket_ref" in scope:
            _check_str(errors, scope["ticket_ref"], "candidate_scope.ticket_ref")

    confidence = data.get("confidence")
    if confidence is not None:
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) \
                or not 0 <= confidence <= 1:
            errors.append("confidence 必须是 [0,1] 数值（仅展示，不决定放行）")

    strategy = data.get("identity_strategy")
    if strategy is not None and strategy not in IDENTITY_STRATEGIES:
        errors.append(f"identity_strategy 非法：{strategy!r}"
                      f"（仅支持 {IDENTITY_STRATEGIES}）")

    mappings = data.get("field_mappings")
    if not isinstance(mappings, list) or not mappings:
        errors.append("field_mappings 必须是非空数组")
        mappings = []
    elif len(mappings) > MAX_MAPPINGS:
        errors.append(f"field_mappings 超出上限 {MAX_MAPPINGS}")
        mappings = []
    seen_fields = set()
    for i, m in enumerate(mappings):
        if not _check_keys(errors, m, _MAPPING_KEYS, f"field_mappings[{i}]"):
            continue
        name = m.get("field")
        if _check_str(errors, name, f"field_mappings[{i}].field", _FIELD_RE):
            if name in seen_fields:
                errors.append(f"field_mappings[{i}].field 重复：{name!r}")
            seen_fields.add(name)
        if m.get("role") not in ROLES:
            errors.append(f"field_mappings[{i}].role 非法（仅 {ROLES}）")
        _check_op(errors, m.get("op"), f"field_mappings[{i}]")

    _check_id_list(errors, data.get("region_refs", []), "region_refs", _REGION_RE)
    _check_id_list(errors, data.get("evidence_refs", []), "evidence_refs",
                   _EVIDENCE_RE)

    links = data.get("identity_links", [])
    if not isinstance(links, list):
        errors.append("identity_links 必须是数组")
        links = []
    for i, link in enumerate(links):
        if not _check_keys(errors, link, _LINK_KEYS, f"identity_links[{i}]"):
            continue
        for side in ("left", "right"):
            s = link.get(side)
            if not _check_keys(errors, s, _LINK_SIDE_KEYS,
                               f"identity_links[{i}].{side}"):
                continue
            _check_str(errors, s.get("field"),
                       f"identity_links[{i}].{side}.field", _FIELD_RE)
            _check_str(errors, s.get("region"),
                       f"identity_links[{i}].{side}.region", _REGION_RE)

    profiles = data.get("profile_refs", [])
    if not isinstance(profiles, list):
        errors.append("profile_refs 必须是数组")
        profiles = []
    for i, p in enumerate(profiles):
        if not _check_keys(errors, p, _PROFILE_KEYS, f"profile_refs[{i}]"):
            continue
        _check_str(errors, p.get("name"), f"profile_refs[{i}].name", _ID_RE)
        params = p.get("params", {})
        if not isinstance(params, dict):
            errors.append(f"profile_refs[{i}].params 必须是对象")
        else:
            for key in params:
                if key in FORBIDDEN_KEYS:
                    errors.append(f"profile_refs[{i}].params 含禁止字段 {key!r}")
            try:
                import json as _json
                _json.dumps(params)
            except (TypeError, ValueError):
                errors.append(f"profile_refs[{i}].params 必须 JSON 可序列化")

    questions = data.get("unresolved_questions", [])
    if not isinstance(questions, list) or len(questions) > MAX_QUESTIONS:
        errors.append(f"unresolved_questions 必须是数组且不超过 {MAX_QUESTIONS}")
        questions = []
    for i, q in enumerate(questions):
        if not _check_keys(errors, q, _QUESTION_KEYS,
                           f"unresolved_questions[{i}]"):
            continue
        _check_str(errors, q.get("question"),
                   f"unresolved_questions[{i}].question")
        _check_id_list(errors, q.get("evidence_refs", []),
                       f"unresolved_questions[{i}].evidence_refs", _EVIDENCE_RE)

    exclusions = data.get("exclusions", [])
    if not isinstance(exclusions, list) or len(exclusions) > MAX_EXCLUSIONS:
        errors.append(f"exclusions 必须是数组且不超过 {MAX_EXCLUSIONS}")
        exclusions = []
    for i, ex in enumerate(exclusions):
        if not _check_keys(errors, ex, _EXCLUSION_KEYS, f"exclusions[{i}]"):
            continue
        _check_str(errors, ex.get("region"), f"exclusions[{i}].region", _REGION_RE)
        rows = ex.get("rows")
        if not isinstance(rows, list) or not rows or \
                any(not _is_int(r) or r < 1 for r in rows):
            errors.append(f"exclusions[{i}].rows 必须是正整数数组")
        _check_str(errors, ex.get("reason"), f"exclusions[{i}].reason")

    if errors:
        raise ProposalSchemaError(errors)
    return MappingProposal(
        proposal_id=proposal_id, bundle_id=bundle_id, bundle_digest=digest,
        candidate_scope=scope, field_mappings=list(mappings),
        region_refs=list(data.get("region_refs", [])),
        identity_links=list(links),
        profile_refs=list(profiles),
        evidence_refs=list(data.get("evidence_refs", [])),
        unresolved_questions=list(questions),
        identity_strategy=strategy,
        exclusions=list(exclusions),
        confidence=confidence)
