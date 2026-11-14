"""映射规则注册表（plan/ai-integration 阶段 P2.1/P2.2，contracts.md §4）。

三层权限严格分离：
- 模型/系统**提案**（mapping_proposals 表，见 :class:`ProposalStore`）：
  只是建议，永远不等于事实或批准；
- **本票确认**（冻结映射快照，见 mapping_confirm 模块）：绑定单一
  batch/candidate/plan 版本，绝不自动泛化；
- **通用规则**（本模块）：跨票复用的已审核规则模板。

规则模板不可变：
- 模板按受限语义/结构条件选择（applies_to/rejects），**不含任何单票
  实例引用**（bundle_id/digest/source_id/region_id/evidence_id）；
  实例化在采用时由当前可信来源重建（见 mapping_confirm.instantiate）；
- 内容/适用条件/测试依据的任何修改只允许新增版本（parent 指针关联），
  旧版本永不原地更新或删除；status 生命周期（draft/enabled/disabled）
  单独走 rule_reviews 审计，enable/disable 必须有显式审核记录；
- 程序匹配（:meth:`RuleRegistry.match_rules`）返回候选集合：
  零匹配或多匹配一律由调用方阻断，绝不任取其一；
- 本票确认不会自动启用通用规则；规则启用也不会改动任何已确认快照。
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable, Optional

from .db import Database
from .errors import ValidationError
from .util import new_id, utc_now

# 规则模板 schema（独立于提案 schema：模板不携带实例引用）。
RULE_TEMPLATE_SCHEMA = 1

_RULE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_FIELD_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_TEMPLATE_MAPPINGS = 200
MAX_STR = 500

# 模板允许的顶层字段（子结构与 MappingProposal 对齐但不带实例引用）。
_TEMPLATE_KEYS = {
    "schema_version", "candidate_scope_kind", "field_mappings",
    "identity_links", "profile_refs", "identity_strategy",
}
_MAPPING_KEYS = {"field", "role", "op"}
_OP_COLUMN_ROWS_KINDS = ("explicit", "after_header")

RULE_STATUS = ("draft", "enabled", "disabled")
REVIEW_ACTIONS = ("create", "enable", "disable", "supersede")
SCOPE_KINDS = ("parts", "machine", "unknown")


class RuleTemplateError(ValueError):
    """规则模板结构非法（收集全部原因后一次性抛出）。"""

    def __init__(self, reasons: list):
        self.reasons = list(reasons)
        super().__init__("; ".join(self.reasons))


def _check_str(errors: list, value: Any, what: str,
               pattern: Optional[re.Pattern] = None,
               max_len: int = MAX_STR) -> bool:
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        errors.append(f"{what} 必须是 1..{max_len} 字符的非空字符串")
        return False
    if pattern is not None and not pattern.match(value):
        errors.append(f"{what} 格式非法：{value!r}")
        return False
    return True


def _check_column_spec(errors: list, column: Any, what: str) -> None:
    """模板列定位只允许语义 header（text 必须命中 profile 注册别名表，
    由实例化/验证层复核）或相对 index；禁止实例坐标。"""
    if not isinstance(column, dict):
        errors.append(f"{what}.column 必须是对象")
        return
    kind = column.get("kind")
    if kind == "index":
        if set(column) - {"kind", "index"}:
            errors.append(f"{what}.column 含未知字段")
        index = column.get("index")
        if isinstance(index, bool) or not isinstance(index, int) \
                or not 1 <= index <= 16_384:
            errors.append(f"{what}.column.index 必须是 1..16384 的整数")
    elif kind == "header":
        if set(column) - {"kind", "text"}:
            errors.append(f"{what}.column 含未知字段（模板不得携带 header_row 实例坐标）")
        _check_str(errors, column.get("text"), f"{what}.column.text")
    else:
        errors.append(f"{what}.column.kind 未知：{kind!r}")


def _check_rows_spec(errors: list, rows: Any, what: str) -> None:
    if not isinstance(rows, dict):
        errors.append(f"{what}.rows 必须是对象")
        return
    kind = rows.get("kind")
    if kind not in _OP_COLUMN_ROWS_KINDS:
        errors.append(f"{what}.rows.kind 未知：{kind!r}"
                      f"（仅允许 {list(_OP_COLUMN_ROWS_KINDS)}）")
        return
    extra = set(rows) - {"kind"}
    if kind == "explicit":
        extra -= {"first", "last"}
        first, last = rows.get("first"), rows.get("last")
        if isinstance(first, bool) or not isinstance(first, int) or first < 1 \
                or isinstance(last, bool) or not isinstance(last, int) \
                or last < first:
            errors.append(f"{what}.rows explicit 需要 1<=first<=last 的整数")
    else:
        # after_header：header_row 在实例化时按当前来源检测填入，
        # 模板只允许声明终止条件。
        extra -= {"stop_at"}
        if rows.get("stop_at") not in ("total", "end"):
            errors.append(f"{what}.rows.stop_at 仅支持 total/end")
    if extra:
        errors.append(f"{what}.rows 含未知字段 {sorted(extra)}")


def parse_rule_template(data: Any) -> dict:
    """严格校验规则模板；任何结构问题抛 :class:`RuleTemplateError`。

    模板携带 field_mappings 的受限声明（列定位 + 行范围语义），以及
    profile 选择器；不得携带 bundle/digest/source/region/evidence 等
    任何单票实例引用——那些在采用时从可信来源重建。
    """
    errors: list = []
    if not isinstance(data, dict):
        raise RuleTemplateError(["规则模板必须是对象"])
    extra = set(data) - _TEMPLATE_KEYS
    forbidden = {"bundle_id", "bundle_digest", "proposal_id", "region_refs",
                 "evidence_refs", "approved", "ready", "actor", "reviewer",
                 "ignore_blocking", "final_output", "value_override", "review"}
    hit = sorted((set(data) & forbidden) | extra)
    if hit:
        errors.append(f"模板含不允许字段 {hit}"
                      "（实例引用/审批键不属于规则模板）")
    version = data.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int) \
            or version != RULE_TEMPLATE_SCHEMA:
        errors.append(f"不支持的模板 schema_version={version!r}"
                      f"（仅支持 {RULE_TEMPLATE_SCHEMA}）")
    if data.get("candidate_scope_kind") not in SCOPE_KINDS:
        errors.append(f"candidate_scope_kind 非法：{data.get('candidate_scope_kind')!r}")
    mappings = data.get("field_mappings")
    if not isinstance(mappings, list) or not mappings:
        errors.append("field_mappings 必须是非空数组")
        mappings = []
    elif len(mappings) > MAX_TEMPLATE_MAPPINGS:
        errors.append(f"field_mappings 超出上限 {MAX_TEMPLATE_MAPPINGS}")
        mappings = []
    seen_fields: set = set()
    for i, mapping in enumerate(mappings):
        what = f"field_mappings[{i}]"
        if not isinstance(mapping, dict):
            errors.append(f"{what} 必须是对象")
            continue
        if set(mapping) - _MAPPING_KEYS:
            errors.append(f"{what} 含未知字段 {sorted(set(mapping) - _MAPPING_KEYS)}")
        name = mapping.get("field")
        if _check_str(errors, name, f"{what}.field", _FIELD_RE) \
                and name in seen_fields:
            errors.append(f"{what}.field 重复：{name!r}")
        seen_fields.add(name)
        if mapping.get("role") not in ("detail", "scalar"):
            errors.append(f"{what}.role 非法（仅 detail/scalar）")
        op = mapping.get("op")
        if not isinstance(op, dict):
            errors.append(f"{what}.op 必须是对象")
            continue
        if set(op) - {"op", "column", "rows"}:
            errors.append(f"{what}.op 含未知字段（模板 op 不得携带 region 实例引用）")
        if op.get("op") != "column":
            errors.append(f"{what}.op.op 仅支持 column（模板不携带 cell 实例坐标）")
        _check_column_spec(errors, op.get("column"), f"{what}.op")
        _check_rows_spec(errors, op.get("rows"), f"{what}.op")
    profiles = data.get("profile_refs")
    if not isinstance(profiles, list) or not profiles:
        errors.append("profile_refs 必须是非空数组")
    else:
        for i, profile in enumerate(profiles):
            _check_str(errors, profile, f"profile_refs[{i}]")
    strategy = data.get("identity_strategy")
    if strategy is not None and strategy != "row_keyed":
        errors.append(f"identity_strategy 非法：{strategy!r}")
    if errors:
        raise RuleTemplateError(errors)
    return {
        "schema_version": RULE_TEMPLATE_SCHEMA,
        "candidate_scope_kind": data["candidate_scope_kind"],
        "field_mappings": data["field_mappings"],
        "identity_links": data.get("identity_links") or [],
        "profile_refs": list(data["profile_refs"]),
        "identity_strategy": data.get("identity_strategy"),
    }


def _row_dict(row) -> Optional[dict]:
    return dict(row) if row is not None else None


def rule_applies(rule: dict, *, kind: Optional[str],
                 profile: Optional[str],
                 conditions: Optional[dict]) -> Optional[str]:
    """规则对给定可信上下文是否适用；返回拒绝原因或 None（单一语义）。

    严格语义（match_rules 与 stage 复核共用）：
    - ``applies_to.kind``/``profile`` 声明时必须与实际一致；
    - ``applies_to.conditions`` 的每个键都必须在可信条件上下文中存在且
      相等（AND）；条件上下文缺键而规则声明了条件 → 不适用（绝不因
      “某一 key 碰巧命中”或“调用方没传条件”而放行）；
    - ``rejects`` 条目的全部键都匹配时才拒绝（AND）。
    """
    applies = rule.get("applies_to") or {}
    if applies.get("kind") is not None and applies.get("kind") != kind:
        return f"规则适用类别 {applies['kind']!r} 与候选类别 {kind!r} 不符"
    if applies.get("profile") is not None \
            and applies.get("profile") != profile:
        return f"规则适用 profile {applies['profile']!r} 与映射 profile " \
               f"{profile!r} 不符"
    context = conditions or {}
    wanted = applies.get("conditions") or {}
    unmet = sorted(key for key, value in wanted.items()
                   if key not in context or context[key] != value)
    if unmet:
        return f"适用条件未满足（缺条件或不匹配）：{unmet}"
    for condition in rule.get("rejects") or []:
        if not isinstance(condition, dict):
            continue
        if condition.get("kind") is not None and condition.get("kind") == kind:
            return f"命中拒绝条件 kind={kind!r}"
        if condition.get("profile") is not None \
                and condition.get("profile") == profile:
            return f"命中拒绝条件 profile={profile!r}"
        nested = condition.get("conditions")
        if isinstance(nested, dict) and nested and all(
                key in context and context[key] == value
                for key, value in nested.items()):
            return f"命中拒绝条件 {nested}"
        direct = {key: value for key, value in condition.items()
                  if key not in ("kind", "profile", "conditions")}
        if direct and all(
                key in context and context[key] == value
                for key, value in direct.items()):
            return f"命中拒绝条件 {direct}"
    return None


def _json(text: Any, default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


class RuleRegistry:
    """版本化规则注册表（draft/enabled/disabled + 显式审核审计）。"""

    def __init__(self, db: Database, logger=None) -> None:
        self.db = db
        self.logger = logger

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------
    def get_rule(self, rule_key: str, version: int) -> Optional[dict]:
        row = self.db.fetchone(
            "SELECT * FROM mapping_rules WHERE rule_key = ? AND version = ?",
            (rule_key, int(version)),
        )
        return self._decode(_row_dict(row))

    def require_rule(self, rule_key: str, version: int) -> dict:
        rule = self.get_rule(rule_key, version)
        if rule is None:
            raise KeyError(f"{rule_key}@{version}")
        return rule

    def latest_version(self, rule_key: str) -> Optional[int]:
        value = self.db.scalar(
            "SELECT MAX(version) FROM mapping_rules WHERE rule_key = ?",
            (rule_key,),
        )
        return int(value) if value is not None else None

    def list_rules(self, rule_key: Optional[str] = None,
                   status: Optional[str] = None) -> list[dict]:
        sql = "SELECT * FROM mapping_rules"
        clauses: list[str] = []
        params: list = []
        if rule_key:
            clauses.append("rule_key = ?")
            params.append(rule_key)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY rule_key, version"
        return [self._decode(dict(row))
                for row in self.db.fetchall(sql, params)]

    def reviews(self, rule_key: str, version: int) -> list[dict]:
        rows = self.db.fetchall(
            "SELECT * FROM rule_reviews WHERE rule_key = ? AND rule_version = ?"
            " ORDER BY created_at, rowid",
            (rule_key, int(version)),
        )
        return [dict(row) for row in rows]

    @staticmethod
    def _decode(rule: Optional[dict]) -> Optional[dict]:
        if rule is None:
            return None
        rule = dict(rule)
        rule["applies_to"] = _json(rule.get("applies_to"), {})
        rule["rejects"] = _json(rule.get("rejects"), [])
        rule["mapping_template"] = _json(rule.get("mapping_template"), {})
        rule["profile_refs"] = _json(rule.get("profile_refs"), [])
        rule["profile_pins"] = _json(rule.get("profile_pins"), {})
        rule["test_source"] = _json(rule.get("test_source"), None)
        return rule

    # ------------------------------------------------------------------
    # lifecycle（全部经 rule_reviews 留痕；内容不可原地改）
    # ------------------------------------------------------------------
    def create_rule(self, *, rule_key: str, name: str, mapping_template: dict,
                    applies_to: Optional[dict] = None,
                    rejects: Optional[list] = None,
                    profile_pins: Optional[dict] = None,
                    test_source: Optional[dict] = None,
                    description: str = "", actor: str, role: str = "operator",
                    reason: str = "") -> dict:
        """新建规则 v1（draft）。模板立即严格校验；一经创建内容不可变。"""
        self._validate_meta(rule_key, name, actor, role, reason)
        template = parse_rule_template(mapping_template)
        applies = self._validate_applies(applies_to or {})
        rejects = self._validate_rejects(rejects or [])
        pins = self._validate_pins(profile_pins or {}, template["profile_refs"])
        now = utc_now()
        with self.db.transaction() as conn:
            self._insert_version(
                conn, rule_key=rule_key, version=1, status="draft",
                name=name, description=description, applies_to=applies,
                rejects=rejects, mapping_template=template,
                profile_refs=template["profile_refs"], profile_pins=pins,
                test_source=test_source, parent_key=None, parent_version=None,
                actor=actor, now=now)
            self._insert_review(conn, rule_key, 1, "create", actor, role,
                                reason or "创建规则（草稿）", now)
        return self.require_rule(rule_key, 1)

    def supersede_rule(self, *, rule_key: str, base_version: int,
                       mapping_template: dict,
                       applies_to: Optional[dict] = None,
                       rejects: Optional[list] = None,
                       profile_pins: Optional[dict] = None,
                       test_source: Optional[dict] = None,
                       name: Optional[str] = None,
                       description: Optional[str] = None,
                       actor: str, role: str = "operator", reason: str) -> dict:
        """以新版本替代旧版本：旧版本原样保留（内容/审计不可变），
        新版本 parent 指针关联；新版本初始为 draft。"""
        self._validate_meta(rule_key, name or rule_key, actor, role, reason)
        base = self.require_rule(rule_key, base_version)
        template = parse_rule_template(mapping_template)
        applies = self._validate_applies(
            applies_to if applies_to is not None else base["applies_to"])
        rejects = self._validate_rejects(
            rejects if rejects is not None else base["rejects"])
        pins = self._validate_pins(
            profile_pins if profile_pins is not None else base["profile_pins"],
            template["profile_refs"])
        now = utc_now()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT MAX(version) FROM mapping_rules WHERE rule_key = ?",
                (rule_key,),
            ).fetchone()
            version = int(row[0]) + 1
            self._insert_version(
                conn, rule_key=rule_key, version=version, status="draft",
                name=name or base["name"],
                description=description if description is not None
                else base["description"],
                applies_to=applies, rejects=rejects, mapping_template=template,
                profile_refs=template["profile_refs"], profile_pins=pins,
                test_source=test_source if test_source is not None
                else base["test_source"],
                parent_key=rule_key, parent_version=int(base_version),
                actor=actor, now=now)
            self._insert_review(conn, rule_key, version, "supersede", actor,
                                role, reason, now)
        return self.require_rule(rule_key, version)

    def review_rule(self, *, rule_key: str, version: int, action: str,
                    actor: str, role: str, reason: str) -> dict:
        """显式审核状态迁移（enable/disable）。必须给出真实 actor/role/
        reason；每次迁移落 rule_reviews，状态字段单独可变、内容不可变。"""
        if action not in ("enable", "disable"):
            raise ValidationError("review_rule 仅支持 enable/disable"
                                  "（create/supersede 由对应操作记录）")
        if not isinstance(actor, str) or not actor.strip():
            raise ValidationError("审核必须提供真实 actor")
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError("审核必须提供可审计的理由 reason")
        rule = self.require_rule(rule_key, version)
        now = utc_now()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT status FROM mapping_rules WHERE rule_key = ?"
                " AND version = ?",
                (rule_key, int(version)),
            ).fetchone()
            if row is None:
                raise KeyError(f"{rule_key}@{version}")
            current = str(row["status"])
            if action == "enable" and current != "draft":
                raise ValidationError(
                    f"规则 {rule_key}@{version} 状态为 {current}，只有 draft"
                    " 可经审核启用（禁用版本需先以新版本替代）")
            if action == "disable" and current != "enabled":
                raise ValidationError(
                    f"规则 {rule_key}@{version} 状态为 {current}，只有 enabled"
                    " 可经审核停用")
            if action == "enable":
                # 启用前复核 pin 仍是当前代码定义：版本/定义摘要漂移即拒绝，
                # 必须显式以新版本替代，绝不带漂移 pin 启用。
                self.verify_pins_current(rule)
            conn.execute(
                "UPDATE mapping_rules SET status = ?, updated_by = ?,"
                " updated_at = ? WHERE rule_key = ? AND version = ?",
                (action + "d", actor.strip(), now, rule_key, int(version)),
            )
            self._insert_review(conn, rule_key, int(version), action, actor,
                                role, reason, now)
        if self.logger:
            self.logger.info("mapping_rule_reviewed", rule_key=rule_key,
                             version=int(version), action=action, actor=actor)
        return self.require_rule(rule_key, version)

    # ------------------------------------------------------------------
    # programmatic match（0/多匹配均返回集合，由调用方阻断）
    # ------------------------------------------------------------------
    def match_rules(self, *, kind: Optional[str] = None,
                    profile: Optional[str] = None,
                    conditions: Optional[dict] = None) -> list[dict]:
        """按适用/拒绝条件做程序复核匹配，返回全部命中的 enabled 规则。

        调用方约定：零命中或多命中都不得任取（错误匹配反例），必须阻断或
        要求人工显式选择并留痕。
        """
        return [rule for rule in self.list_rules(status="enabled")
                if rule_applies(rule, kind=kind, profile=profile,
                                conditions=conditions) is None]

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_meta(rule_key: str, name: str, actor: str, role: str,
                       reason: str) -> None:
        if not _RULE_KEY_RE.match(str(rule_key or "")):
            raise ValidationError(f"rule_key 格式非法：{rule_key!r}")
        if not isinstance(name, str) or not name.strip():
            raise ValidationError("规则名称 name 不能为空")
        if not isinstance(actor, str) or not actor.strip():
            raise ValidationError("必须提供真实 actor（服务端注入，不接受伪造）")
        if not isinstance(role, str) or not role.strip():
            raise ValidationError("必须提供真实 role")
        if reason is not None and not isinstance(reason, str):
            raise ValidationError("reason 必须是字符串")

    @staticmethod
    def _validate_applies(applies: dict) -> dict:
        if not isinstance(applies, dict):
            raise ValidationError("applies_to 必须是对象")
        allowed = {"kind", "profile", "conditions"}
        if set(applies) - allowed:
            raise ValidationError(
                f"applies_to 含未知字段 {sorted(set(applies) - allowed)}")
        if applies.get("kind") is not None and applies["kind"] not in SCOPE_KINDS:
            raise ValidationError(f"applies_to.kind 非法：{applies['kind']!r}")
        if applies.get("profile") is not None \
                and not isinstance(applies["profile"], str):
            raise ValidationError("applies_to.profile 必须是字符串")
        if applies.get("conditions") is not None \
                and not isinstance(applies["conditions"], dict):
            raise ValidationError("applies_to.conditions 必须是对象")
        return dict(applies)

    @staticmethod
    def _validate_rejects(rejects: list) -> list:
        if not isinstance(rejects, list):
            raise ValidationError("rejects 必须是数组")
        for i, item in enumerate(rejects):
            if not isinstance(item, dict):
                raise ValidationError(f"rejects[{i}] 必须是对象")
        return list(rejects)

    @staticmethod
    def _validate_pins(pins: dict, profile_refs: Iterable[str]) -> dict:
        """profile 版本 pin：{profile_name: {"version": int,
        "definition_digest": hex}}。

        创建/替代时必须为全部 profile_ref 冻结**当前代码实际定义**（版本 +
        语义定义摘要）；缺 pin、pin 的 profile 未实现、版本或定义摘要与当前
        代码不符一律拒绝——绝不接受空 pins（后续 stage 会静默换版本），
        也绝不接受凭旧摘要冒充当前定义。
        """
        if not isinstance(pins, dict):
            raise ValidationError("profile_pins 必须是对象")
        refs = list(profile_refs)
        missing = sorted(set(refs) - set(pins))
        if missing:
            raise ValidationError(
                f"profile_pins 缺少 profile 的 pin：{missing}（创建/替代时"
                "必须冻结当前代码定义）")
        from cater.core.mapping import get_profile, profile_definition_digest
        for name, pin in pins.items():
            if not isinstance(name, str) or not name.strip():
                raise ValidationError("profile_pins 键必须是非空字符串")
            profile = get_profile(name)
            if not profile.get("name") or profile.get("version", 0) < 1:
                raise ValidationError(
                    f"profile_pins[{name!r}] 的 profile 未实现，拒绝 pin")
            if not isinstance(pin, dict) or set(pin) != {"version",
                                                         "definition_digest"}:
                raise ValidationError(
                    f"profile_pins[{name!r}] 必须是 "
                    "{{version, definition_digest}} 对象")
            version = pin.get("version")
            if isinstance(version, bool) or not isinstance(version, int) \
                    or version < 1:
                raise ValidationError(
                    f"profile_pins[{name!r}].version 必须是正整数")
            digest = pin.get("definition_digest")
            if not isinstance(digest, str) or not _DIGEST_RE.match(digest):
                raise ValidationError(
                    f"profile_pins[{name!r}].definition_digest 必须是 64 位"
                    "十六进制摘要")
            if int(version) != int(profile["version"]):
                raise ValidationError(
                    f"profile_pins[{name!r}] pin 的版本 v{version} 与当前代码"
                    f"版本 v{profile['version']} 不符：只能 pin 当前实际实现")
            if digest != profile_definition_digest(profile):
                raise ValidationError(
                    f"profile_pins[{name!r}] pin 的定义摘要与当前代码定义"
                    "不符：只能 pin 当前实际实现")
        return dict(pins)

    @staticmethod
    def verify_pins_current(rule: dict) -> None:
        """enable 前复核 pin 仍是当前代码定义（漂移即拒绝，必须显式替代）。

        已确认快照不受此复核影响（冻结载荷自包含，重试不查注册表）。"""
        from cater.core.mapping import get_profile, profile_definition_digest
        for name, pin in (rule.get("profile_pins") or {}).items():
            profile = get_profile(name)
            if not profile.get("name") or profile.get("version", 0) < 1:
                raise ValidationError(
                    f"规则 pin 的 profile {name!r} 在当前代码中不可用，"
                    "拒绝启用（需要兼容实现或显式替代规则版本）")
            if int(pin["version"]) != int(profile["version"]):
                raise ValidationError(
                    f"规则 pin 的 profile {name} v{pin['version']} 与当前"
                    f"代码版本 v{profile['version']} 漂移：拒绝启用，"
                    "请以新版本显式替代")
            if pin["definition_digest"] != profile_definition_digest(profile):
                raise ValidationError(
                    f"规则 pin 的 profile {name} 语义定义摘要与当前代码"
                    "不符：拒绝启用，请以新版本显式替代")

    @staticmethod
    def _insert_version(conn, *, rule_key: str, version: int, status: str,
                        name: str, description: str, applies_to: dict,
                        rejects: list, mapping_template: dict,
                        profile_refs: list, profile_pins: dict,
                        test_source: Optional[dict], parent_key: Optional[str],
                        parent_version: Optional[int], actor: str,
                        now: str) -> None:
        conn.execute(
            """
            INSERT INTO mapping_rules (
                rule_key, version, status, name, description, applies_to,
                rejects, mapping_template, profile_refs, profile_pins,
                test_source, parent_key, parent_version,
                created_by, created_at, updated_by, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rule_key, int(version), status, name, description,
                json.dumps(applies_to, ensure_ascii=False, sort_keys=True),
                json.dumps(rejects, ensure_ascii=False, sort_keys=True),
                json.dumps(mapping_template, ensure_ascii=False, sort_keys=True),
                json.dumps(profile_refs, ensure_ascii=False),
                json.dumps(profile_pins, ensure_ascii=False, sort_keys=True),
                json.dumps(test_source, ensure_ascii=False, sort_keys=True,
                            default=str) if test_source is not None else None,
                parent_key, parent_version,
                actor, now, actor, now,
            ),
        )

    @staticmethod
    def _insert_review(conn, rule_key: str, version: int, action: str,
                       actor: str, role: str, reason: str, now: str) -> None:
        conn.execute(
            """
            INSERT INTO rule_reviews (
                id, rule_key, rule_version, action, actor, role, reason,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (new_id("rrev"), rule_key, int(version), action, actor.strip(),
             role.strip(), reason.strip(), now),
        )


def current_pins(profile_names: Iterable[str]) -> dict:
    """按当前代码实际定义为给定 profile 集合构造 pins（服务端入口用）。

    调用方（CLI/Web）只提供 profile 名称；版本与语义定义摘要一律由
    服务端按当前实际实现冻结，用户无需也无法手工拼接摘要。
    """
    from cater.core.mapping import get_profile, profile_definition_digest
    pins: dict = {}
    for name in profile_names:
        profile = get_profile(str(name))
        if not profile.get("name") or profile.get("version", 0) < 1:
            raise ValidationError(
                f"profile {name!r} 未实现，不能 pin 当前定义")
        pins[str(name)] = {
            "version": int(profile["version"]),
            "definition_digest": profile_definition_digest(profile),
        }
    return pins


def proposal_digest(parsed_proposal) -> str:
    """提案规范摘要（服务端计算，绑定提案全部内容）。"""
    import hashlib
    canonical = json.dumps(parsed_proposal.to_dict(), ensure_ascii=False,
                           sort_keys=True, separators=(",", ":"),
                           default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validation_is_adoptable(validation: Optional[dict]) -> Optional[str]:
    """服务端保存的 ValidationResult 是否具备采用资格；返回拒绝原因或 None。

    采用依据只能是**服务端在 staging 时保存**的完整验证结果（逐条 checks）；
    调用方当场传入的任何 checks 不构成依据。
    """
    if not isinstance(validation, dict):
        return "缺少服务端保存的验证结果"
    checks = validation.get("checks")
    if not isinstance(checks, list) or not checks:
        return "服务端验证结果缺少逐条 checks"
    for check in checks:
        if not isinstance(check, dict):
            return "服务端验证结果 checks 结构非法"
        if check.get("status") == "fail" and check.get("blocking"):
            return f"验证结果存在 blocking check（{check.get('rule_id')}）"
    return None


class ProposalStore:
    """模型/系统提案存储：与规则模板、本票确认三层分离。

    提案 payload 必须过 :func:`cater.core.mapping.parse_proposal`（自带
    审批伪造防线）；提案永远不能自我批准，采用/拒绝是独立的可信动作。

    服务端绑定（P2 返工）：record 时计算并保存 proposal_digest、完整
    ValidationResult 与冻结映射块；decide 只认服务端保存的验证证据，
    调用方传入的 checks 一律不作数；采用/拒绝都在单事务内以 rowcount
    复核 pending 状态，杜绝并发双采用；每次决定的理由落库审计。
    """

    def __init__(self, db: Database, logger=None) -> None:
        self.db = db
        self.logger = logger

    def record_proposal(self, *, proposal: dict, created_by: str,
                        batch_id: Optional[str] = None,
                        plan_id: Optional[str] = None,
                        candidate_key: Optional[str] = None,
                        validation: Optional[dict] = None,
                        frozen_block: Optional[dict] = None,
                        source_manifest: Optional[list] = None,
                        conn=None) -> dict:
        """登记 pending 提案。

        ``conn``：由调用方（模型作业发布）传入时，INSERT 与作业指针/
        事件加入**同一** BEGIN IMMEDIATE 事务——发布要么整体提交，要么
        整体回滚，绝无半发布/孤儿提案；不传时保持独立事务兼容旧调用。
        """
        from cater.core.mapping import parse_proposal, ProposalSchemaError
        try:
            parsed = parse_proposal(proposal)
        except ProposalSchemaError as exc:
            raise ValidationError(
                f"提案结构非法：{'；'.join(exc.reasons)}") from exc
        if validation is not None:
            reason = validation_is_adoptable(validation)
            if reason is not None:
                raise ValidationError(
                    f"staging 验证结果不具备登记资格：{reason}")
        now = utc_now()

        def _insert(connection) -> dict:
            connection.execute(
                """
                INSERT INTO mapping_proposals (
                    proposal_id, batch_id, plan_id, candidate_key, bundle_id,
                    bundle_digest, payload_json, status, created_by,
                    created_at, proposal_digest, validation_json,
                    frozen_block_json, source_manifest_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)
                """,
                (
                    parsed.proposal_id, batch_id, plan_id, candidate_key,
                    parsed.bundle_id, parsed.bundle_digest,
                    json.dumps(parsed.to_dict(), ensure_ascii=False,
                               sort_keys=True),
                    created_by, now, proposal_digest(parsed),
                    json.dumps(validation, ensure_ascii=False, sort_keys=True,
                               default=str) if validation is not None else None,
                    json.dumps(frozen_block, ensure_ascii=False, sort_keys=True,
                               default=str) if frozen_block is not None
                    else None,
                    json.dumps(sorted(str(s) for s in (source_manifest or [])),
                               ensure_ascii=False)
                    if source_manifest is not None else None,
                ),
            )
            row = connection.execute(
                "SELECT * FROM mapping_proposals WHERE proposal_id = ?",
                (parsed.proposal_id,)).fetchone()
            return self._decode(dict(row))

        if conn is not None:
            return _insert(conn)
        with self.db.transaction() as connection:
            return _insert(connection)

    def get_proposal(self, proposal_id: str) -> Optional[dict]:
        row = _row_dict(self.db.fetchone(
            "SELECT * FROM mapping_proposals WHERE proposal_id = ?",
            (proposal_id,)))
        return self._decode(row)

    def require_proposal(self, proposal_id: str) -> dict:
        proposal = self.get_proposal(proposal_id)
        if proposal is None:
            raise KeyError(proposal_id)
        return proposal

    def list_proposals(self, *, batch_id: Optional[str] = None,
                       status: Optional[str] = None) -> list[dict]:
        sql = "SELECT * FROM mapping_proposals"
        clauses: list[str] = []
        params: list = []
        if batch_id:
            clauses.append("batch_id = ?")
            params.append(batch_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at, proposal_id"
        return [self._decode(dict(row))
                for row in self.db.fetchall(sql, params)]

    def is_model_origin(self, proposal: dict, conn=None) -> bool:
        """提案是否模型来源（不单凭可伪造的 created_by 字符串）。

        只要存在真实 ``model_jobs`` lineage 行，或 created_by 以
        ``model:`` 开头（无 lineage 的声明也要 fail-closed），即视为
        模型来源；P2 人工规则登记的 created_by 不含该前缀且无作业行。
        """
        created_by = str(proposal.get("created_by") or "")
        if created_by.startswith("model:"):
            return True
        block = proposal.get("frozen_block")
        if isinstance(block, dict):
            origin = block.get("origin")
            if isinstance(origin, dict) \
                    and str(origin.get("kind") or "") == "proposal":
                # v3 冻结块的 proposal 来源本身就是模型来源证据，不因
                # created_by/lineage 被改写而失去 fail-closed 判定。
                return True
        proposal_id = str(proposal.get("proposal_id") or "")
        if not proposal_id:
            return False
        sql = "SELECT 1 FROM model_jobs WHERE proposal_id = ?"
        try:
            row = conn.execute(sql, (proposal_id,)).fetchone() \
                if conn is not None else self.db.fetchone(sql, (proposal_id,))
        except Exception:
            # 无法核验真实 lineage（非本库连接/表缺失等）→ fail-closed：
            # 按模型来源拒绝独立 adopt，绝不因查询失败而放行。
            return True
        return row is not None

    def decide_proposal(self, *, proposal_id: str, adopt: bool,
                        actor: str, reason: str,
                        conn=None) -> dict:
        """采用（adopted）或拒绝（rejected）提案。

        采用依据是 record 时**服务端保存**的 ValidationResult（完整逐条
        checks、无 blocking），调用方不能现场伪造；采用/拒绝都必须给出
        可审计理由。单事务内以 ``UPDATE ... WHERE status='pending'`` 的
        rowcount 复核并发：已被他人决定的提案绝不二次决定。
        ``conn`` 由确认建票事务传入时，采用与建票在同一事务内原子完成。

        **模型来源提案的 adopt 旁路已封闭**：只有 batch confirm 事务内
        受控内部采用（复核 stage/job lineage/mode 代次/原始版本/plan+
        fingerprint/源 hash 后与建票同事务）可以 adopted。此处 adopt=True
        一律在写任何状态/决定字段前拒绝；传入 conn、调用方自开事务、
        caller bool/role/伪造 checks 都不能取得模型采用权。adopt=False
        （拒绝提案）仍按原权限流程允许并审计。
        """
        if not isinstance(actor, str) or not actor.strip():
            raise ValidationError("必须提供真实 actor")
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError("采用/拒绝必须给出可审计的理由 reason")

        def _decide(connection) -> dict:
            proposal = self.get_proposal(proposal_id)
            if proposal is None:
                raise KeyError(proposal_id)
            status = "adopted" if adopt else "rejected"
            if adopt:
                if self.is_model_origin(proposal, connection):
                    raise ValidationError(
                        f"模型来源提案 {proposal_id} 只能由 batch confirm "
                        "确认建票事务采用（stage/job lineage/模式代次/原始"
                        "版本/plan+指纹/源 hash 复核后与建票同事务原子提交）"
                        "：独立 decide(adopt=True) 旁路已封闭，零状态/零"
                        "决定事件/零任务")
                reject_reason = validation_is_adoptable(
                    proposal.get("validation"))
                if reject_reason is not None:
                    raise ValidationError(
                        f"提案缺少可采用的验证证据：{reject_reason}；"
                        "客户端当场提供的 checks 不构成采用依据")
            cursor = connection.execute(
                """
                UPDATE mapping_proposals
                   SET status = ?, decided_by = ?, decided_at = ?,
                       decision_reason = ?
                 WHERE proposal_id = ? AND status = 'pending'
                """,
                (status, actor.strip(), utc_now(), reason.strip(), proposal_id),
            )
            if cursor.rowcount != 1:
                fresh = self.get_proposal(proposal_id)
                raise ValidationError(
                    f"提案 {proposal_id} 已被并发决定（当前 "
                    f"{fresh['status'] if fresh else '不存在'}），本次决定"
                    "未写入")
            return self.get_proposal(proposal_id)

        if conn is not None:
            return _decide(conn)
        with self.db.transaction() as conn:
            result = _decide(conn)
        if self.logger:
            self.logger.info("mapping_proposal_decided", proposal_id=proposal_id,
                             status=result["status"], actor=actor)
        return result

    @staticmethod
    def _decode(row: Optional[dict]) -> Optional[dict]:
        if row is None:
            return None
        row = dict(row)
        row["payload"] = _json(row.pop("payload_json", None), {})
        row["validation"] = _json(row.pop("validation_json", None), None)
        row["frozen_block"] = _json(row.pop("frozen_block_json", None), None)
        row["source_manifest"] = _json(
            row.pop("source_manifest_json", None), None)
        row["staged_context"] = _json(
            row.pop("staged_context_json", None), None)
        return row
