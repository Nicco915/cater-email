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
        pins = self._validate_pins(profile_pins or {})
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
            profile_pins if profile_pins is not None else base["profile_pins"])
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
        matched: list[dict] = []
        for rule in self.list_rules(status="enabled"):
            applies = rule["applies_to"] or {}
            if kind is not None and applies.get("kind") not in (None, kind):
                continue
            if profile is not None \
                    and applies.get("profile") not in (None, profile):
                continue
            if applies.get("kind") is None and kind is not None:
                pass
            rejected = False
            for condition in rule["rejects"] or []:
                if not isinstance(condition, dict):
                    continue
                if kind is not None and condition.get("kind") == kind:
                    rejected = True
                    break
                if profile is not None and condition.get("profile") == profile:
                    rejected = True
                    break
                nested = condition.get("conditions")
                if isinstance(nested, dict) and nested and conditions and all(
                        conditions.get(key) == value
                        for key, value in nested.items()):
                    rejected = True
                    break
                direct = {key: value for key, value in condition.items()
                          if key not in ("kind", "profile", "conditions")}
                if direct and conditions and all(
                        conditions.get(key) == value
                        for key, value in direct.items()):
                    rejected = True
                    break
            if rejected:
                continue
            if conditions:
                wanted = applies.get("conditions")
                if isinstance(wanted, dict) and any(
                        key in conditions and conditions[key] != value
                        for key, value in wanted.items()):
                    continue
            matched.append(rule)
        return matched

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
    def _validate_pins(pins: dict) -> dict:
        """profile 版本 pin：{profile_name: version_int}。执行时版本不符
        必须显式拒绝，绝不静默用最新版重放。"""
        if not isinstance(pins, dict):
            raise ValidationError("profile_pins 必须是对象")
        for name, version in pins.items():
            if not isinstance(name, str) or not name.strip():
                raise ValidationError("profile_pins 键必须是非空字符串")
            if isinstance(version, bool) or not isinstance(version, int) \
                    or version < 1:
                raise ValidationError(
                    f"profile_pins[{name!r}] 必须是正整数版本")
        return dict(pins)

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


class ProposalStore:
    """模型/系统提案存储：与规则模板、本票确认三层分离。

    提案 payload 必须过 :func:`cater.core.mapping.parse_proposal`（自带
    审批伪造防线）；提案永远不能自我批准，采用/拒绝是独立的可信动作。
    """

    def __init__(self, db: Database, logger=None) -> None:
        self.db = db
        self.logger = logger

    def record_proposal(self, *, proposal: dict, created_by: str,
                        batch_id: Optional[str] = None,
                        plan_id: Optional[str] = None,
                        candidate_key: Optional[str] = None) -> dict:
        from cater.core.mapping import parse_proposal, ProposalSchemaError
        try:
            parsed = parse_proposal(proposal)
        except ProposalSchemaError as exc:
            raise ValidationError(
                f"提案结构非法：{'；'.join(exc.reasons)}") from exc
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mapping_proposals (
                    proposal_id, batch_id, plan_id, candidate_key, bundle_id,
                    bundle_digest, payload_json, status, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    parsed.proposal_id, batch_id, plan_id, candidate_key,
                    parsed.bundle_id, parsed.bundle_digest,
                    json.dumps(parsed.to_dict(), ensure_ascii=False,
                               sort_keys=True),
                    created_by, now,
                ),
            )
        return self.get_proposal(parsed.proposal_id)

    def get_proposal(self, proposal_id: str) -> Optional[dict]:
        row = _row_dict(self.db.fetchone(
            "SELECT * FROM mapping_proposals WHERE proposal_id = ?",
            (proposal_id,)))
        return self._decode(row)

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

    def decide_proposal(self, *, proposal_id: str, adopt: bool,
                        actor: str, validation: Optional[dict] = None,
                        reason: str = "") -> dict:
        """采用（adopted）或拒绝（rejected）提案；采用时必须附带当时
        的 ValidationResult 快照（不可事后补写为通过）。"""
        if not isinstance(actor, str) or not actor.strip():
            raise ValidationError("必须提供真实 actor")
        proposal = self.get_proposal(proposal_id)
        if proposal is None:
            raise KeyError(proposal_id)
        if proposal["status"] != "pending":
            raise ValidationError(
                f"提案 {proposal_id} 已处于 {proposal['status']}，不能重复决定")
        status = "adopted" if adopt else "rejected"
        if adopt:
            checks = (validation or {}).get("checks")
            if not isinstance(checks, list) or not checks:
                raise ValidationError("采用提案必须提供当时的 ValidationResult"
                                      "（含逐条 checks）")
            if any(c.get("blocking") and c.get("status") == "fail"
                   for c in checks if isinstance(c, dict)):
                raise ValidationError("采用提案时验证结果仍存在 blocking check，"
                                      "不能采用")
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE mapping_proposals
                   SET status = ?, validation_json = ?, decided_by = ?,
                       decided_at = ?
                 WHERE proposal_id = ? AND status = 'pending'
                """,
                (
                    status,
                    json.dumps(validation, ensure_ascii=False, sort_keys=True,
                               default=str) if validation is not None else None,
                    actor.strip(), now, proposal_id,
                ),
            )
        if self.logger:
            self.logger.info("mapping_proposal_decided", proposal_id=proposal_id,
                             status=status, actor=actor)
        return self.get_proposal(proposal_id)

    @staticmethod
    def _decode(row: Optional[dict]) -> Optional[dict]:
        if row is None:
            return None
        row = dict(row)
        row["payload"] = _json(row.pop("payload_json", None), {})
        row["validation"] = _json(row.pop("validation_json", None), None)
        return row
