"""冻结映射快照（plan/ai-integration 阶段 P2.6，contracts.md §4）。

确认快照冻结规则/映射/审查版本与依赖摘要：冻结载荷作为确认快照
（snapshot.json，schema=2）的 ``mapping`` 块整体进入既有 canonical
trusted hash 与 DB 锚定——单一可信根，不引入任何 sidecar 文件。

- v1 快照（无 mapping 块）仍按原路径验证；v2 缺字段或伪装 v1（带
  mapping 块但 schema=1）一律拒绝；
- profile 名称/版本与语义定义摘要显式 pin：执行时版本或定义摘要不符
  必须显式拒绝（要求兼容实现），绝不静默用最新版重放；
- ``compute_mapping_digest`` 在 core 侧定义，app staging 与 core 执行
  复核使用同一条规范化路径，任何一方算出的摘要不一致即拒绝；
- 重试/执行不调用模型；规则注册表的后续更新不改变已冻结载荷。
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Optional

FROZEN_MAPPING_SCHEMA = 2

_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_RULE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_SOURCE_RE = re.compile(r"^src_[0-9a-f]{24}$")
_BUNDLE_RE = re.compile(r"^eb_[0-9a-f]{24}$")

BLOCK_KEYS = {
    "schema_version", "rule", "profile", "proposal", "trusted_scope",
    "adapter_result_digest", "mapping_digest", "validator_version",
    "extractor_version", "adapter_version", "created_by", "created_at",
}


class FrozenMappingError(ValueError):
    """冻结映射载荷结构非法或不可复核（确定拒绝，绝不静默放行）。"""

    def __init__(self, reasons: list):
        self.reasons = list(reasons)
        super().__init__("; ".join(self.reasons))


def _canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def adapter_result_digest(adapter_result: dict) -> str:
    """适配结果规范摘要（业务记录与依赖标识整体绑定）。"""
    return _sha256_text(_canonical(adapter_result))


def profile_definition_digest(profile: dict) -> str:
    """profile 语义定义摘要：冻结别名表/字段集合/身份语义。

    只覆盖语义定义（版本化词表与字段契约），不含运行期状态。
    """
    definition = {
        "name": profile.get("name"),
        "version": profile.get("version"),
        "identity_field": profile.get("identity_field"),
        "required": profile.get("required"),
        "numeric": profile.get("numeric"),
        "text": profile.get("text"),
        "header_aliases": profile.get("header_aliases"),
        "params_allowed": profile.get("params_allowed"),
        # 费用行角色等新增语义键必须纳入定义摘要：语义变化无法藏在
        # pin 之外（P2 三审架构决定）。
        "fee_row_role": profile.get("fee_row_role"),
    }
    return _sha256_text(_canonical(definition))


def compute_mapping_digest(*, adapter_result: dict, proposal: dict,
                           rule_key: str, rule_version: int,
                           profile: dict, validator_version: str,
                           extractor_version: Any,
                           adapter_version: int) -> str:
    """冻结映射可信摘要（app staging 与 core 执行复核的同一条路径）。

    覆盖：适配结果、实例化提案、规则 key/version、profile 名称/版本/
    语义定义摘要，以及 validator/extractor/adapter 版本。
    """
    payload = {
        "adapter_result_digest": adapter_result_digest(adapter_result),
        "proposal": proposal,
        "rule_key": rule_key,
        "rule_version": int(rule_version),
        "profile": {
            "name": profile.get("name"),
            "version": profile.get("version"),
            "definition_digest": profile_definition_digest(profile),
        },
        "validator_version": str(validator_version),
        "extractor_version": extractor_version,
        "adapter_version": int(adapter_version),
    }
    return _sha256_text(_canonical(payload))


def _check(errors: list, ok: bool, what: str) -> None:
    if not ok:
        errors.append(what)


def validate_frozen_block_structure(block: Any) -> dict:
    """冻结映射块结构校验（反序列化防线）。

    只验结构与格式；业务复核（证据重提取/重验证/摘要重算）由调用方在
    可信上下文执行。任何不符即 :class:`FrozenMappingError`。
    """
    errors: list = []
    if not isinstance(block, dict):
        raise FrozenMappingError(["冻结映射块必须是对象"])
    extra = set(block) - BLOCK_KEYS
    _check(errors, not extra, f"冻结映射块含未知字段 {sorted(extra)}")
    version = block.get("schema_version")
    _check(errors, isinstance(version, int) and not isinstance(version, bool)
           and version == FROZEN_MAPPING_SCHEMA,
           f"冻结映射 schema_version 必须是 {FROZEN_MAPPING_SCHEMA}")

    rule = block.get("rule")
    if not isinstance(rule, dict) or set(rule) - {"key", "version"}:
        errors.append("rule 必须是 {{key, version}} 对象")
    else:
        _check(errors, bool(_RULE_KEY_RE.match(str(rule.get("key") or ""))),
               "rule.key 格式非法")
        _check(errors, isinstance(rule.get("version"), int)
               and not isinstance(rule.get("version"), bool)
               and rule["version"] >= 1, "rule.version 必须是正整数")

    profile = block.get("profile")
    if not isinstance(profile, dict) \
            or set(profile) - {"name", "version", "definition_digest"}:
        errors.append("profile 必须是 {name, version, definition_digest}")
    else:
        _check(errors, bool(str(profile.get("name") or "").strip()),
               "profile.name 不能为空")
        _check(errors, isinstance(profile.get("version"), int)
               and not isinstance(profile.get("version"), bool)
               and profile["version"] >= 1,
               "profile.version 必须是正整数")
        _check(errors, bool(_DIGEST_RE.match(
            str(profile.get("definition_digest") or ""))),
               "profile.definition_digest 必须是 64 位十六进制摘要")

    proposal = block.get("proposal")
    _check(errors, isinstance(proposal, dict), "proposal 必须是对象")
    if isinstance(proposal, dict):
        _check(errors, bool(_BUNDLE_RE.match(
            str(proposal.get("bundle_id") or ""))),
               "proposal.bundle_id 格式非法")
        _check(errors, bool(_DIGEST_RE.match(
            str(proposal.get("bundle_digest") or ""))),
               "proposal.bundle_digest 必须是 64 位十六进制摘要")

    scope = (proposal or {}).get("candidate_scope") \
        if isinstance(proposal, dict) else None
    if not isinstance(scope, dict):
        errors.append("proposal.candidate_scope 必须是对象")
    else:
        source_ids = scope.get("source_ids")
        _check(errors, isinstance(source_ids, list) and len(source_ids) >= 1
               and all(isinstance(s, str) and _SOURCE_RE.match(s)
                       for s in source_ids),
               "candidate_scope.source_ids 必须是非空 src_ 引用数组")

    trusted = block.get("trusted_scope")
    if not isinstance(trusted, dict) \
            or set(trusted) - {"source_ids", "boundaries"}:
        errors.append("trusted_scope 必须是 {source_ids, boundaries} 对象")
    else:
        source_ids = trusted.get("source_ids")
        _check(errors, isinstance(source_ids, list) and len(source_ids) >= 1
               and all(isinstance(s, str) and _SOURCE_RE.match(s)
                       for s in source_ids),
               "trusted_scope.source_ids 必须是非空 src_ 引用数组")
        boundaries = trusted.get("boundaries", {})
        _check(errors, isinstance(boundaries, dict),
               "trusted_scope.boundaries 必须是对象")

    for key in ("adapter_result_digest", "mapping_digest"):
        _check(errors, bool(_DIGEST_RE.match(str(block.get(key) or ""))),
               f"{key} 必须是 64 位十六进制摘要")
    for key in ("validator_version", "extractor_version", "adapter_version"):
        _check(errors, block.get(key) is not None,
               f"{key} 缺失（版本 pin 不可缺）")
    _check(errors, bool(str(block.get("created_by") or "").strip()),
           "created_by 不能为空")
    _check(errors, bool(str(block.get("created_at") or "").strip()),
           "created_at 不能为空")
    if errors:
        raise FrozenMappingError(errors)
    return block


def build_frozen_block(*, rule_key: str, rule_version: int, profile: dict,
                       proposal: dict, adapter_result: dict,
                       trusted_scope: dict, validator_version: str,
                       extractor_version: Any, adapter_version: int,
                       created_by: str, created_at: str) -> dict:
    """构造冻结映射块（staging 侧唯一入口；结构校验后返回）。"""
    block = {
        "schema_version": FROZEN_MAPPING_SCHEMA,
        "rule": {"key": rule_key, "version": int(rule_version)},
        "profile": {
            "name": profile.get("name"),
            "version": profile.get("version"),
            "definition_digest": profile_definition_digest(profile),
        },
        "proposal": proposal,
        "trusted_scope": trusted_scope,
        "adapter_result_digest": adapter_result_digest(adapter_result),
        "mapping_digest": compute_mapping_digest(
            adapter_result=adapter_result, proposal=proposal,
            rule_key=rule_key, rule_version=rule_version, profile=profile,
            validator_version=validator_version,
            extractor_version=extractor_version,
            adapter_version=adapter_version),
        "validator_version": str(validator_version),
        "extractor_version": extractor_version,
        "adapter_version": int(adapter_version),
        "created_by": created_by,
        "created_at": created_at,
    }
    return validate_frozen_block_structure(block)
