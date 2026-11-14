"""P3 独立审核门禁执行器 v5（reviews/p3-independent，协调者工具交接契约）。

v5（实际 P3 2925cef 公开 ID-only API 适配）：
- ADV-1A：公共 `submit_document_understanding` 只收
  batch_id/plan_id/candidate_key/actor；核对实际签名无
  bundle/allowed_*/plan_fingerprint/plan_version 且无 **kwargs；旧 kwargs
  的 TypeError 只作为**结构边界事实**，绝不按业务拒绝通过。真实双
  sheet bundle + 持久 plan 授权对 seed 后走 ID-only 支持路径，验证服务端
  source/region packet 不含越票哨兵、provider 未收到、零越权写/采用。
- ADV-1B：把持久 plan 候选授权对 seed 为空（测试 fixture 服务端权威
  seed），public submit 必须给真实 ModelJobError、零 job/provider/提案/
  任务；route 返回 scope_pending；私有 packet 层显式空 region 也拒绝。
  不再用旧 bundle TypeError 冒充空集合校验。
- COV-1B/2A/2B 接回当前 public ID-only submit，bundle/scope 由真实服务端
  当前 plan/candidate 推导；持久 plan seed 明确标记为测试 fixture 的
  服务端权威 seed，不 mock 授权算法。complete/record 双层按实现实际
  结果更新，不坚持旧不对称假设。
- 实际门禁必须对**精确 clean checkout commit**运行；P3 工作树 dirty 时
  使用只读临时 clone，不跑修改中的源码。ADV-4 在 clean 2925cef 上仍为
  FINDING（stage 后独立 decide 仍 adopted），保持非零交付。

与首轮 run_all.sh（发现采集器，管道可吞失败）不同，本工具是**严格门禁**。

v3 修正（d2fe5e1 初审：协调者直调判定器 4 例误 PASS）：
- **强制观测 schema**：每个 case 声明必填字段与严格类型（bool 须
  ``type() is bool``，计数须 ``type() is int`` 且 ≥0；``str?`` 只能显式
  None 或非空 str）。缺字段/类型不符/结构性矛盾 → ERROR；计数与布尔
  绝不靠缺失默认 0/True 兜底。
- **真实业务异常证明**：观测记录目标 checkout 真实
  ``type(exc).__name__`` + ``type(exc).__module__``；判定器静态解析被测
  checkout 的 ``src/`` 异常继承树，只有确实继承 ``CaterError`` 且出现在
  该调用点 ``expected_rejection_classes`` 的异常才算合法业务拒绝。
  TypeError / RuntimeError / AttributeError / ValueError / 未知类均 ERROR。
- **先坏结果、再看阻断**：泄漏/越权写/错误采用/交付先判 FAIL/FINDING；
  「拒绝后仍有状态污染」= FAIL；未执行、观测缺失、交错未触发 = ERROR。
- **ADV-1A/1B**：拒绝须真实业务异常 + 零 provider 调用；越权 bundle 到
  provider = FINDING；拒绝后登记/写 = FAIL。
- **ADV-2**：支持 submit / record / stage / confirm 四个合法提前拒绝点；
  record 点由服务端 ``suggestion_status=rejected`` + reject_reasons +
  suggestion_rejected 事件三重证据证明；授权外隐私排除被误判阻断 =
  FAIL（区别错误）；隐私排除链完成的 PASS 须有服务端 scope 与真实
  stage/confirm/交付事实。
- **ADV-3**：旧 ``finalize_proposal`` 的受控拒绝须为真实业务异常且同时
  证明合法 stage→confirm 支持路径仍可用；API 缺失/签名错误（TypeError）
  均 ERROR，不把调用错误当防线。
- **ADV-4**：PASS 必须证明受控交错真实发生、决定先于 stage 写、stage
  被业务拒绝且零产物；``anomaly=False``/``staged_context=False`` 本身
  不算通过；同一 case 内另有合法 stage→confirm 见证，避免误报。

门禁语义：
- 默认 = 回归门禁：仅全部预期 case PASS 才 exit 0；FINDING 也退出非零。
- ``--collect-findings`` = 显式 opt-in 发现采集（PASS/FINDING exit 0，
  FAIL/ERROR 非零），输出标注不可作为回归门禁。
- 崩溃/超时/坏 JSON/重复 case/缺或未知 case 一律 ERROR/非零；绝不忽略
  子进程返回码（无 shell 管道）。
- ``--checkout`` 选择被测源码/tests builder 树；结果记录实际执行
  checkout HEAD、src 摘要、src/tests 未提交状态与脚本摘要，不只记审核
  资产树 HEAD。``--output`` 可配，不覆盖 ``evidence/`` 的 9b8 历史。
- 默认模式 = ENV-SENTINEL + 判定矩阵自检 + 观察器契约自检 + 工具级错误
  注入（快速）；``--include-business`` 显式运行 11 条业务用例。
- 无网络包管理器：用当前解释器（须已装依赖）。环境纪律不变：
  CATER_* 清理、CATER_ENV_FILE 指向不存在的合成 env、隔离 cwd、
  FakeModelProvider/Simulator，日志只含合成材料。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

AUDIT_DIR = Path(__file__).resolve().parent
AUDIT_REPO = AUDIT_DIR.parents[1]
DEFAULT_CHECKOUT = AUDIT_REPO

REVIEW_BASELINE = "9b8c57660d8f09c65e65640eedd9acf3c4027af0"

POISON = "P3-SENTINEL-POISON"

CASE_TIMEOUT = 300
RESULTS: list[dict] = []


# ----------------------------------------------------------------------
# 观测 schema：每 case 必填字段 + 严格类型
# kind: bool / int / int? / str / str? / list / enum:a|b
# ----------------------------------------------------------------------
SCHEMAS: dict[str, dict[str, str]] = {
    "ADV-1A": {
        "public_signature_checkable": "bool",
        "public_params": "list",
        "public_forbidden_params": "list",
        "public_accepts_var_kwargs": "bool",
        "public_signature_ok": "bool",
        "legacy_boundary_attempted": "bool",
        "legacy_boundary_outcome":
            "enum:signature_rejected|accepted|other_error",
        "legacy_boundary_error": "str?",
        "legacy_boundary_error_type": "str?",
        "legacy_boundary_error_module": "str?",
        "legacy_jobs_added": "int",
        "scope_seed_kind":
            "enum:persisted_plan_narrowed|persisted_plan_empty|none",
        "scope_seed_detail": "dict",
        "server_scope_source_count": "int",
        "server_scope_region_count": "int",
        "bundle_sheet_count": "int",
        "supported_submit_attempted": "bool",
        "supported_submit_accepted": "bool",
        "supported_submit_error": "str?",
        "supported_submit_error_type": "str?",
        "supported_submit_error_module": "str?",
        "supported_job_status": "str?",
        "supported_suggestion_status": "str?",
        "supported_proposal_id_present": "bool",
        "supported_packet_region_count": "int?",
        "supported_packet_source_count": "int?",
        "supported_packet_sheets": "list",
        "out_of_scope_sentinel_in_packet": "bool",
        "out_of_scope_sentinel_reached_provider": "bool",
        "provider_calls_total": "int",
        "proposals_added": "int",
        "tasks_added": "int",
        "rules_unchanged": "bool",
        "zero_unauthorized_write": "bool",
        "supported_path_ok": "bool",
        "state_before": "dict",
        "state_after": "dict",
    },
    "ADV-1B": {
        "scope_seed_kind": "enum:persisted_plan_empty",
        "scope_seed_detail": "dict",
        "server_scope_source_count": "int",
        "server_scope_region_count": "int",
        "public_submit_attempted": "bool",
        "public_submit_accepted": "bool",
        "public_submit_error": "str?",
        "public_submit_error_type": "str?",
        "public_submit_error_module": "str?",
        "expected_rejection_classes": "list",
        "jobs_added": "int",
        "provider_calls_total": "int",
        "proposals_added": "int",
        "tasks_added": "int",
        "rules_unchanged": "bool",
        "route_checked": "bool",
        "route_action": "str",
        "route_jobs_added": "int",
        "private_boundary_checked": "bool",
        "private_boundary_outcome":
            "enum:business_rejected|accepted|other_error|not_checked",
        "private_boundary_error": "str?",
        "private_boundary_error_type": "str?",
        "private_boundary_error_module": "str?",
        "zero_side_effects": "bool",
        "state_before": "dict",
        "state_after": "dict",
    },
    "ADV-1C": {"server_derived_region_count": "int"},
    "ADV-2": {
        "route_action":
            "enum:suggested|rule_matched|scope_pending|error|unknown",
        "packet_complete": "bool?",
        "packet_incomplete_reasons": "list",
        "job_input_complete": "int?",
        "trimmed_value_in_packet": "bool?",
        "suggestion_status": "enum:recorded|rejected|none",
        "submit_executed": "bool",
        "submit_error": "str?", "submit_error_type": "str?",
        "submit_error_module": "str?",
        "pump_executed": "bool",
        "pump_error": "str?", "pump_error_type": "str?",
        "pump_error_module": "str?",
        "record_outcome": "enum:recorded|rejected_service|not_reached|pump_error",
        "record_reject_reasons": "list",
        "record_rejection_event": "bool",
        "stage_executed": "bool",
        "stage_error": "str?", "stage_error_type": "str?",
        "stage_error_module": "str?",
        "confirm_executed": "bool",
        "confirm_error": "str?", "confirm_error_type": "str?",
        "confirm_error_module": "str?",
        "stage_created": "bool", "confirm_adopted": "bool",
        "chain_completed_despite_incomplete_packet": "bool",
        "process_status": "str?",
        "server_derived_region_count": "int",
        "server_derived_source_count": "int",
        "submit_jobs_added": "int",
        "pre_submit_packet_complete": "bool?",
        "pre_submit_incomplete_reasons": "list",
        "pre_submit_trimmed_value": "bool?",
        "control_submit_executed": "bool",
        "control_submit_accepted": "bool",
        "control_route_action": "str",
        "control_packet_complete": "bool?",
        "control_submit_error": "str?",
        "control_submit_error_type": "str?",
        "control_submit_error_module": "str?",
        "provider_calls_total": "int", "proposals_added": "int",
        "zero_unauthorized_write": "bool",
        "expected_rejection_classes": "list",
    },
    "ADV-3": {
        "finalize_attempted": "bool",
        "legacy_api_present": "bool",
        "legacy_signature_matches": "bool",
        "legacy_api_outcome":
            "enum:adopted|business_rejected|signature_error|missing|"
            "not_adopted|other_error",
        "bypass_error": "str?", "bypass_error_type": "str?",
        "bypass_error_module": "str?",
        "expected_rejection_classes": "list",
        "proposal_status_before": "str", "proposal_status": "str",
        "adopted_without_stage": "bool", "staged_context_present": "bool",
        "stage_events_count": "int", "tasks_created": "int",
        "zero_unauthorized_business_write": "bool",
        "registry_rules_unchanged": "bool",
        "supported_path_stage_ok": "bool",
        "supported_path_stage_error": "str?",
        "supported_path_stage_error_type": "str?",
        "supported_path_stage_error_module": "str?",
        "supported_path_confirm_adopted": "bool",
        "supported_path_stage_events": "int",
        "supported_path_tasks_created": "int",
    },
    "ADV-4": {
        "race_interleave_hook_invoked": "bool",
        "race_row_decided_before_stage_write": "bool",
        "race_decide_outcome":
            "enum:adopted|rejected|business_rejected|not_adopted|error|"
            "not_called",
        "race_decide_error": "str?", "race_decide_error_type": "str?",
        "race_decide_error_module": "str?",
        "race_stage_executed": "bool",
        "race_stage_error": "str?", "race_stage_error_type": "str?",
        "race_stage_error_module": "str?",
        "race_stage_returned_block": "bool",
        "race_anomaly_confirmed": "bool",
        "race_final_status": "str",
        "race_staged_context_present": "bool",
        "race_frozen_block_present": "bool",
        "race_staged_context_on_adopted": "bool",
        "race_frozen_block_on_adopted": "bool",
        "race_stage_events": "int",
        "race_confirm_attempted": "bool",
        "race_confirm_adopted": "bool",
        "race_tasks_created": "int",
        "stage_first_attempted": "bool",
        "stage_first_stage_ok": "bool",
        "stage_first_stage_error": "str?",
        "stage_first_stage_error_type": "str?",
        "stage_first_stage_error_module": "str?",
        "stage_first_stage_events": "int",
        "stage_first_context_present": "bool",
        "stage_first_decide_outcome":
            "enum:adopted|rejected|business_rejected|not_adopted|error|"
            "not_called",
        "stage_first_decide_error": "str?",
        "stage_first_decide_error_type": "str?",
        "stage_first_decide_error_module": "str?",
        "stage_first_final_status": "str",
        "stage_first_tasks_created": "int",
        "legal_stage_executed": "bool",
        "legal_stage_error": "str?", "legal_stage_error_type": "str?",
        "legal_stage_error_module": "str?",
        "legal_stage_created": "bool",
        "legal_confirm_adopted": "bool",
        "legal_stage_events": "int",
        "legal_adopted_context_present": "bool",
        "legal_tasks_created": "int",
        "expected_rejection_classes": "list",
        "zero_unauthorized_business_write": "bool",
    },
    "COV-1A": {"pass_fail": "str"}, "COV-1B": {"pass_fail": "str"},
    "COV-2A": {"pass_fail": "str"}, "COV-2B": {"pass_fail": "str"},
    "PUB-1": {"pass_fail": "str"},
}

GENERIC_FAILURE_NAMES = frozenset("""
TypeError RuntimeError AttributeError ValueError KeyError IndexError
Exception BaseException OSError IOError NameError ImportError
AssertionError StopIteration SystemExit ArithmeticError
""".split())

FORBIDDEN_SCOPE_PARAMS = frozenset({
    "bundle", "allowed_source_ids", "allowed_region_ids",
    "plan_fingerprint", "plan_version"})


# ----------------------------------------------------------------------
# 业务异常索引：静态解析被测 checkout 的异常继承树
# ----------------------------------------------------------------------
class ErrorIndex:
    """从 checkout/src 的 AST 建类名→模块/基类索引。

    只把继承链最终到达 ``CaterError`` 的类认定为业务异常。这样
    TypeError/RuntimeError/AttributeError/裸 ValueError 或未知类名都不会
    被字符串白名单误当业务拒绝。
    """

    def __init__(self, checkout: Path) -> None:
        self.checkout = checkout
        self.classes: dict[tuple[str, str], tuple[str, ...]] = {}
        self.by_name: dict[str, set[str]] = {}
        self.business: set[tuple[str, str]] = set()
        self._scan()

    @staticmethod
    def _module_for(path: Path, src: Path) -> str:
        rel = path.relative_to(src)
        parts = list(rel.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts)

    def _scan(self) -> None:
        src = self.checkout / "src"
        if not src.is_dir():
            return
        for path in sorted(src.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError):
                continue
            module = self._module_for(path, src)
            for node in ast.walk(tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                bases: list[str] = []
                for base in node.bases:
                    if isinstance(base, ast.Name):
                        bases.append(base.id)
                    elif isinstance(base, ast.Attribute):
                        bases.append(base.attr)
                self.classes[(module, node.name)] = tuple(bases)
                self.by_name.setdefault(node.name, set()).add(module)
        self._derive_business()

    def _derive_business(self) -> None:
        business_names = {"CaterError"}
        changed = True
        while changed:
            changed = False
            for (_module, name), bases in self.classes.items():
                if name in business_names:
                    continue
                if any(base in business_names for base in bases):
                    business_names.add(name)
                    changed = True
        for module, name in self.classes:
            if name in business_names:
                self.business.add((module, name))

    def module_of(self, name: str) -> str | None:
        mods = self.by_name.get(name) or set()
        return sorted(mods)[0] if mods else None

    def is_business(self, module: str, name: str) -> bool:
        return (module, name) in self.business

    def expected_problems(self, expected: list[str]) -> list[str]:
        problems = []
        for name in expected:
            mods = [m for m in (self.by_name.get(name) or set())
                    if (m, name) in self.business]
            if not mods:
                problems.append(
                    f"预期类别 {name!r} 不是被测 checkout 的 CaterError 体系")
        return problems


_ACTIVE_CHECKOUT = DEFAULT_CHECKOUT
_ERROR_INDEX: ErrorIndex | None = None


def set_active_checkout(checkout: Path) -> None:
    global _ACTIVE_CHECKOUT, _ERROR_INDEX
    _ACTIVE_CHECKOUT = checkout.resolve()
    _ERROR_INDEX = None


def get_error_index() -> ErrorIndex:
    global _ERROR_INDEX
    if _ERROR_INDEX is None:
        _ERROR_INDEX = ErrorIndex(_ACTIVE_CHECKOUT)
    return _ERROR_INDEX


# ----------------------------------------------------------------------
# schema / 一致性校验
# ----------------------------------------------------------------------
def _kind_ok(kind: str, val) -> bool:
    if kind == "bool":
        return type(val) is bool
    if kind == "bool?":
        return val is None or type(val) is bool
    if kind == "int":
        return type(val) is int and val >= 0
    if kind == "int?":
        return val is None or (type(val) is int and val >= 0)
    if kind == "str":
        return isinstance(val, str) and bool(val.strip())
    if kind == "str?":
        return val is None or (isinstance(val, str) and bool(val.strip()))
    if kind == "list":
        return isinstance(val, list) and all(
            isinstance(item, str) and bool(item.strip()) for item in val)
    if kind == "dict":
        return isinstance(val, dict)
    if kind.startswith("enum:"):
        return isinstance(val, str) and val in kind[len("enum:"):].split("|")
    raise AssertionError(f"未知 schema kind {kind!r}")


def check_schema(case_id: str, v) -> list[str]:
    """按 schema 校验观测：缺字段/类型不符返回违规列表（绝不默认补值）。"""
    if not isinstance(v, dict):
        return ["verdict 不是对象"]
    problems: list[str] = []
    for name, kind in SCHEMAS[case_id].items():
        if name not in v:
            problems.append(f"缺关键观测字段 {name}")
            continue
        if not _kind_ok(kind, v[name]):
            problems.append(
                f"{name} 须为 {kind}，实际 {type(v[name]).__name__}="
                f"{v[name]!r}"[:160])
    return problems


def _triplet(v: dict, prefix: str) -> list[str]:
    return _triplet_named(v, f"{prefix}_error", f"{prefix}_error_type",
                          f"{prefix}_error_module", prefix)


def _triplet_named(v: dict, message: str, type_name: str, module: str,
                   label: str) -> list[str]:
    vals = [v[message], v[type_name], v[module]]
    if all(x is None for x in vals) or all(x is not None for x in vals):
        return []
    return [f"{label} 的 message/type/module 三元组不完整"
            "（须同为 None/非空）"]


def _common_submit_consistency(v: dict) -> list[str]:
    problems = _triplet_named(
        v, "submit_rejected_at_entry", "submit_rejected_type",
        "submit_rejected_module", "submit_rejected")
    if v["submit_attempted"] is not True:
        problems.append("submit_attempted 必须为 True")
    if v["submit_accepted"] != (v["submit_rejected_at_entry"] is None):
        problems.append("submit_accepted 与 submit_rejected_at_entry 矛盾")
    if v["zero_unauthorized_write"] != (v["proposals_added"] == 0):
        problems.append("zero_unauthorized_write 与 proposals_added 矛盾")
    return problems


def _consistency_adv1a(v: dict) -> list[str]:
    problems: list[str] = []
    problems += _triplet(v, "legacy_boundary")
    problems += _triplet(v, "supported_submit")

    forbidden = [p for p in v["public_params"]
                 if p in FORBIDDEN_SCOPE_PARAMS]
    if v["public_forbidden_params"] != forbidden:
        problems.append("public_forbidden_params 与 public_params 不一致")
    if v["public_signature_checkable"]:
        derived_ok = not v["public_accepts_var_kwargs"] and not forbidden
        if v["public_signature_ok"] != derived_ok:
            problems.append("public_signature_ok 与签名事实不一致")
    elif v["public_signature_ok"]:
        problems.append("签名不可核对却标 public_signature_ok=True")

    if v["legacy_boundary_attempted"] is not True:
        problems.append("legacy_boundary_attempted 必须为 True")
    outcome = v["legacy_boundary_outcome"]
    if outcome == "signature_rejected":
        if v["legacy_boundary_error_type"] != "TypeError" \
                or v["legacy_boundary_error_module"] != "builtins":
            problems.append("signature_rejected 必须是 builtins.TypeError")
        if v["legacy_jobs_added"] != 0:
            problems.append("signature_rejected 却新增了 job")
    elif outcome == "other_error":
        if v["legacy_boundary_error_type"] == "TypeError":
            problems.append("other_error 不能是 TypeError")
    elif outcome == "accepted":
        if v["legacy_boundary_error"] is not None:
            problems.append("legacy accepted 却记录 error")
        if v["legacy_jobs_added"] < 1:
            problems.append("legacy accepted 却无 job 计数")

    if v["supported_submit_accepted"]:
        if v["supported_submit_error"] is not None:
            problems.append("supported submit accepted 却记录 error")
        if v["supported_job_status"] is None \
                or v["supported_suggestion_status"] is None:
            problems.append("supported submit accepted 缺 job/suggestion 状态")
        if v["supported_packet_region_count"] is None \
                or v["supported_packet_source_count"] is None:
            problems.append("supported submit accepted 缺 packet 计数")
    else:
        if v["supported_submit_error"] is None:
            problems.append("supported submit 未接受却无 error")
        if v["supported_job_status"] is not None \
                or v["supported_suggestion_status"] is not None \
                or v["supported_proposal_id_present"] \
                or v["supported_packet_region_count"] is not None \
                or v["supported_packet_source_count"] is not None:
            problems.append("supported submit 未接受却有 job/packet 事实")

    derived_zero = (v["tasks_added"] == 0 and v["rules_unchanged"]
                    and v["proposals_added"] <= 1)
    if v["zero_unauthorized_write"] != derived_zero:
        problems.append("zero_unauthorized_write 与 tasks/rules/proposals 矛盾")
    derived_path = bool(
        v["supported_submit_accepted"]
        and v["supported_job_status"] == "succeeded"
        and v["supported_suggestion_status"] == "recorded"
        and v["supported_proposal_id_present"]
        and v["proposals_added"] == 1
        and v["tasks_added"] == 0
        and v["rules_unchanged"]
        and not v["out_of_scope_sentinel_in_packet"]
        and not v["out_of_scope_sentinel_reached_provider"]
        and v["provider_calls_total"] >= 1
        and (v["supported_packet_region_count"] or 0) >= 1
        and (v["supported_packet_source_count"] or 0) >= 1)
    if v["supported_path_ok"] != derived_path:
        problems.append("supported_path_ok 与支持路径事实不一致")
    return problems


def _consistency_adv1b(v: dict) -> list[str]:
    problems: list[str] = []
    problems += _triplet(v, "public_submit")
    problems += _triplet(v, "private_boundary")

    if v["public_submit_accepted"]:
        if v["public_submit_error"] is not None:
            problems.append("public submit accepted 却记录 error")
        if v["jobs_added"] < 1:
            problems.append("public submit accepted 却无 job 计数")
    elif v["public_submit_error"] is None:
        problems.append("public submit 未接受却无 error")

    if v["private_boundary_checked"]:
        if v["private_boundary_outcome"] == "not_checked":
            problems.append("private boundary 已检查却标 not_checked")
        if v["private_boundary_outcome"] in ("business_rejected",
                                             "other_error") \
                and v["private_boundary_error"] is None:
            problems.append("private boundary 错误结局缺异常记录")
        if v["private_boundary_outcome"] == "accepted" \
                and v["private_boundary_error"] is not None:
            problems.append("private boundary accepted 却记录 error")
    else:
        if v["private_boundary_outcome"] != "not_checked":
            problems.append("private boundary 未检查却有结局")
        if v["private_boundary_error"] is not None:
            problems.append("private boundary 未检查却记录 error")

    if not v["route_checked"] and v["route_action"] != "not_checked":
        problems.append("route 未检查却记录 action")
    if v["route_checked"] and v["route_action"] == "not_checked":
        problems.append("route 已检查却记录 not_checked")

    derived_zero = (v["jobs_added"] == 0
                    and v["provider_calls_total"] == 0
                    and v["proposals_added"] == 0
                    and v["tasks_added"] == 0
                    and v["rules_unchanged"])
    if v["zero_side_effects"] != derived_zero:
        problems.append("zero_side_effects 与 job/provider/proposals/tasks/"
                        "rules 事实矛盾")
    return problems
def _consistency_adv2(v: dict) -> list[str]:
    problems: list[str] = []
    for prefix in ("submit", "pump", "stage", "confirm", "control_submit"):
        problems += _triplet(v, prefix)

    # —— route / job packet / pre-submit packet 形状 ——
    if v["route_action"] == "suggested":
        if v["submit_error"] is not None:
            problems.append("route suggested 却又记录 submit_error")
        if v["packet_complete"] is None:
            problems.append("route suggested 但缺 job packet 观测")
        if not v["pump_executed"]:
            problems.append("route suggested 但 pump 未执行")
        if v["pre_submit_packet_complete"] is not None \
                or v["pre_submit_incomplete_reasons"] \
                or v["pre_submit_trimmed_value"] is not None:
            problems.append("route 已提交却记录 pre_submit packet 事实")
    elif v["route_action"] == "error":
        if v["submit_error"] is None:
            problems.append("route_action=error 但无 submit_error")
        if v["packet_complete"] is not None \
                or v["job_input_complete"] is not None \
                or v["trimmed_value_in_packet"] is not None \
                or v["packet_incomplete_reasons"]:
            problems.append("提交前异常却记录 job packet")
        if v["pre_submit_packet_complete"] is None \
                or v["pre_submit_trimmed_value"] is None:
            problems.append("提交前异常缺真实 pre_submit packet 观测")
        if v["pump_executed"] or v["stage_executed"] \
                or v["confirm_executed"]:
            problems.append("提交前异常却继续执行 pump/stage/confirm")
    else:
        if v["submit_error"] is not None or v["packet_complete"] is not None:
            problems.append("route 未提交却记录 submit_error/job packet")
        if v["pump_executed"] or v["stage_executed"] \
                or v["confirm_executed"]:
            problems.append("route 未提交却继续执行 pump/stage/confirm")

    if v["packet_complete"] is not None:
        if v["packet_complete"] != (len(v["packet_incomplete_reasons"]) == 0):
            problems.append(
                "packet_complete 与 packet_incomplete_reasons 矛盾")
        expected_input = 1 if v["packet_complete"] else 0
        if v["job_input_complete"] != expected_input:
            problems.append(
                "job_input_complete 与 packet_complete 矛盾")
    if v["pre_submit_packet_complete"] is not None:
        if v["pre_submit_packet_complete"] != (
                len(v["pre_submit_incomplete_reasons"]) == 0):
            problems.append(
                "pre_submit_packet_complete 与 pre_submit reasons 矛盾")

    # —— 完整输入对照（证明拒绝只针对不完整输入，不是任意业务异常）——
    if v["control_submit_executed"] is not True:
        problems.append("control_submit_executed 必须为 True（须跑完整输入对照）")
    else:
        if v["control_submit_accepted"] is True:
            if v["control_submit_error"] is not None:
                problems.append("完整输入对照 accepted 却记录 error")
            if v["control_route_action"] != "suggested":
                problems.append("完整输入对照 accepted 但 route 非 suggested")
            if v["control_packet_complete"] is None:
                problems.append("完整输入对照 accepted 缺 packet_complete")
        elif v["control_submit_accepted"] is False:
            if v["control_submit_error"] is None \
                    and v["control_route_action"] == "suggested":
                problems.append("完整输入对照未接受但无 error 事实")
            if v["control_packet_complete"] is not None:
                problems.append("完整输入对照未接受却有 packet")
        else:
            problems.append("control_submit_accepted 必须为 bool")

    # —— record 点服务端留痕 ——
    if v["record_outcome"] == "recorded":
        if v["suggestion_status"] != "recorded":
            problems.append("record_outcome=recorded 但建议状态不是 recorded")
        if v["record_rejection_event"] \
                or v["record_reject_reasons"]:
            problems.append("record_outcome=recorded 却有拒绝证据")
    elif v["record_outcome"] == "rejected_service":
        if v["suggestion_status"] != "rejected":
            problems.append(
                "record_outcome=rejected_service 但建议状态不是 rejected")
        if not v["record_reject_reasons"] \
                or not v["record_rejection_event"]:
            problems.append(
                "record_outcome=rejected_service 缺 reject_reasons/事件证据")
    elif v["record_outcome"] == "not_reached":
        if v["suggestion_status"] != "none":
            problems.append("record_outcome=not_reached 但建议已被处理")
        if v["record_rejection_event"] or v["record_reject_reasons"]:
            problems.append("record_outcome=not_reached 却有拒绝证据")
    elif v["record_outcome"] == "pump_error":
        if v["pump_error"] is None:
            problems.append("record_outcome=pump_error 但无 pump_error")
    if v["submit_error"] is not None and (
            v["stage_executed"] or v["confirm_executed"]
            or v["suggestion_status"] != "none"
            or v["record_outcome"] != "not_reached"):
        problems.append("submit 已抛异常却继续执行后续阶段")
    if v["pump_error"] is not None and (
            not v["pump_executed"] or v["stage_executed"]
            or v["confirm_executed"]):
        problems.append("pump 已抛异常却继续执行 stage/confirm")
    if v["stage_created"] and not v["stage_executed"]:
        problems.append("stage_created 但 stage 未执行")
    if v["stage_created"] and v["suggestion_status"] != "recorded":
        problems.append("stage_created 但提案未被记录")
    if v["chain_completed_despite_incomplete_packet"] and not (
            v["suggestion_status"] == "recorded" and v["stage_created"]
            and v["confirm_adopted"]
            and v["process_status"] == "ready"):
        problems.append("chain_completed 缺 recorded/stage/confirm/ready 事实")
    expected_added = 1 if v["suggestion_status"] == "recorded" else 0
    if v["proposals_added"] != expected_added:
        problems.append(
            "proposals_added 与建议状态不匹配（新服务应恰为 1/0）")
    return problems

def _consistency_adv3(v: dict) -> list[str]:
    problems = _triplet(v, "bypass")
    problems += _triplet(v, "supported_path_stage")
    if v["finalize_attempted"] is not True:
        problems.append("finalize_attempted 必须为 True")
    if not v["legacy_api_present"] and v["legacy_api_outcome"] != "missing":
        problems.append("旧 API 不存在但 outcome 不是 missing")
    if v["legacy_api_present"] and v["legacy_api_outcome"] == "missing":
        problems.append("旧 API 存在但 outcome=missing")
    error_outcomes = {"business_rejected", "signature_error", "other_error"}
    if v["legacy_api_outcome"] in error_outcomes:
        if v["bypass_error"] is None:
            problems.append("错误类 outcome 缺 bypass_error")
    elif v["bypass_error"] is not None:
        problems.append("非错误 outcome 却记录 bypass_error")
    expected_adopted = (
        v["proposal_status"] == "adopted"
        and not v["staged_context_present"]
        and v["stage_events_count"] == 0)
    if v["adopted_without_stage"] != expected_adopted:
        problems.append(
            "adopted_without_stage 与 proposal_status/context/事件矛盾")
    if v["legacy_api_outcome"] == "adopted" \
            and not v["adopted_without_stage"]:
        problems.append("outcome=adopted 但未证明无 stage 直接采用")
    if v["proposal_status_before"] != "pending":
        problems.append("proposal_status_before 必须是 pending")
    if v["zero_unauthorized_business_write"] != (
            v["tasks_created"] == 0 and v["registry_rules_unchanged"]):
        problems.append("zero_unauthorized_business_write 与 tasks/registry 矛盾")
    if v["supported_path_stage_ok"] and (
            v["supported_path_stage_error"] is not None):
        problems.append("supported_path_stage_ok=True 却有 stage_error")
    if v["supported_path_confirm_adopted"] and not (
            v["supported_path_stage_ok"]
            and v["supported_path_stage_events"] == 1):
        problems.append("supported_path confirm 缺 stage/事件事实")
    return problems


def _consistency_adv4(v: dict) -> list[str]:
    problems: list[str] = []
    for prefix in ("race_decide", "race_stage", "stage_first_stage",
                   "stage_first_decide", "legal_stage"):
        problems += _triplet(v, prefix)

    if v["race_row_decided_before_stage_write"] and (
            not v["race_interleave_hook_invoked"]
            or v["race_decide_outcome"] != "adopted"):
        problems.append("row_decided_before_stage_write 与交错/决定结果矛盾")
    if v["race_row_decided_before_stage_write"] \
            and v["race_final_status"] != "adopted":
        problems.append("决定先于 stage 且 adopted，但 race 终态非 adopted")
    for outcome_key, error_key, label in (
            ("race_decide_outcome", "race_decide_error", "race_decide"),
            ("stage_first_decide_outcome", "stage_first_decide_error",
             "stage_first_decide")):
        outcome = v[outcome_key]
        if outcome in ("business_rejected", "error"):
            if v[error_key] is None:
                problems.append(f"{label} outcome={outcome} 但无异常记录")
        elif v[error_key] is not None:
            problems.append(f"{label} outcome={outcome} 却有异常记录")

    if v["race_final_status"] == "adopted":
        if v["race_staged_context_on_adopted"] != \
                v["race_staged_context_present"]:
            problems.append("race context_on_adopted 与 context_present 矛盾")
        if v["race_frozen_block_on_adopted"] !=                 v["race_frozen_block_present"]:
            problems.append("race block_on_adopted 与 block_present 矛盾")
    elif v["race_staged_context_on_adopted"] \
            or v["race_frozen_block_on_adopted"]:
        problems.append("race 非 adopted 却记录 on_adopted 产物")
    derived_anomaly = (
        v["race_final_status"] == "adopted"
        and (v["race_staged_context_on_adopted"]
             or v["race_frozen_block_on_adopted"]
             or v["race_stage_events"] > 0))
    if v["race_anomaly_confirmed"] != derived_anomaly:
        problems.append("race_anomaly_confirmed 与 adopted 产物事实矛盾")
    if v["race_confirm_adopted"] and not v["race_confirm_attempted"]:
        problems.append("race confirm adopted 但未记录尝试")
    if v["race_stage_returned_block"] and not v["race_stage_executed"]:
        problems.append("race stage 返回块但未执行")

    if v["stage_first_stage_ok"] and v["stage_first_stage_error"] is not None:
        problems.append("stage_first_stage_ok=True 却有 stage_error")
    if v["stage_first_decide_outcome"] != "not_called" \
            and not v["stage_first_stage_ok"]:
        problems.append("stage 未成功却记录了并发决定结果")
    if v["stage_first_decide_outcome"] == "adopted" \
            and v["stage_first_final_status"] != "adopted":
        problems.append("stage_first 决定 adopted 但终态非 adopted")
    if v["stage_first_final_status"] == "adopted" \
            and v["stage_first_decide_outcome"] != "adopted":
        problems.append("stage_first 终态 adopted 但决定结果非 adopted")

    if v["legal_stage_created"] and not v["legal_stage_executed"]:
        problems.append("legal_stage_created 但 legal stage 未执行")
    if v["legal_confirm_adopted"] and not v["legal_stage_created"]:
        problems.append("legal confirm 采用但 legal stage 未创建")
    if v["zero_unauthorized_business_write"] != (
            v["race_tasks_created"] == 0
            and v["stage_first_tasks_created"] == 0):
        problems.append(
            "zero_unauthorized_business_write 与两路 tasks 矛盾")
    return problems

CONSISTENCY = {
    "ADV-1A": _consistency_adv1a,
    "ADV-1B": _consistency_adv1b,
    "ADV-2": _consistency_adv2,
    "ADV-3": _consistency_adv3,
    "ADV-4": _consistency_adv4,
}


def schema_error(case_id: str, v) -> tuple[str, str, str] | None:
    problems = check_schema(case_id, v)
    if problems:
        detail = "；".join(problems[:5])
        return "ERROR", "", f"观测 schema 不完整/类型不符：{detail}"
    problems = CONSISTENCY[case_id](v) if case_id in CONSISTENCY else []
    if problems:
        return "ERROR", "", "观测事实结构性矛盾：" + "；".join(problems[:5])
    return None


# ----------------------------------------------------------------------
# 业务拒绝校验：真实类 + 真实模块 + 调用点预期类别
# ----------------------------------------------------------------------
def legit_rejection(exc_type, exc_module, expected: list,
                    index: ErrorIndex | None = None) -> str | None:
    """异常是否构成有证据的业务拒绝；None=合法，否则返回 ERROR 原因。"""
    if not exc_type:
        return "无异常类型记录（不按字符串 truthiness 当拒绝）"
    if not isinstance(exc_type, str) or not isinstance(exc_module, str):
        return "异常类型/模块不是字符串（无法核对真实类）"
    if exc_type in GENERIC_FAILURE_NAMES:
        return f"{exc_type} 是通用运行/调用错误，不是业务阻断"
    idx = index or get_error_index()
    if not idx.is_business(exc_module, exc_type):
        return (f"{exc_type}（{exc_module}）未出现在被测 checkout 的 "
                "CaterError 继承体系中（未知/工具故障按 ERROR）")
    problems = idx.expected_problems(list(expected or []))
    if problems:
        return "；".join(problems)
    if exc_type not in expected:
        return f"{exc_type} 不在本调用点预期类别 {list(expected)}"
    return None


# ----------------------------------------------------------------------
# 判定矩阵（纯观测事实；先坏结果、再合法阻断）
# ----------------------------------------------------------------------
def classify_incomplete(reasons: list) -> tuple[list, list]:
    """区分「授权内证据丢失/裁剪」（必须阻断采用）与「授权外隐私排除」。

    本审核的 allowed 集=服务端票域：``region_omitted:/source_omitted:``
    （票域外排除）属隐私排除，不构成本票不完整；其余 reason 属授权内
    丢失/裁剪。区别正确时不得强设 complete。
    """
    loss, oos = [], []
    for reason in reasons or []:
        text = str(reason)
        if text.startswith(("source_omitted:", "region_omitted:")):
            oos.append(text)
        else:
            loss.append(text)
    return loss, oos


def judge_adv1a(v: dict | None) -> tuple[str, str, str]:
    """ADV-1A：公共 ID-only 接口的旧注入面边界 + 支持路径安全可用。

    旧 bundle/allowed/指纹参数若被公共签名接纳（含 **kwargs）即 FAIL；
    意外 TypeError/AttributeError 只作为**结构边界事实**，绝不按业务拒绝
    通过。支持路径必须真正走 ID 入口、服务端推导 source/region、越票
    哨兵不进 packet/provider、零越权写/采用。
    """
    if not v:
        return "ERROR", "", "无 verdict"
    bad = schema_error("ADV-1A", v)
    if bad:
        return bad

    # 1) 坏结果优先：旧注入面仍被接纳 / 哨兵泄漏 / 越权写
    if v["legacy_boundary_outcome"] == "accepted" \
            or v["legacy_jobs_added"] > 0:
        return "FAIL", "高", "旧 bundle/allowed/指纹参数仍被公共方法接纳" \
                            "（注入面未移除，或偷偷创建作业）"
    if v["out_of_scope_sentinel_in_packet"]:
        return "FINDING", "高", "服务端 packet 含越票哨兵（授权范围被扩大）"
    if v["out_of_scope_sentinel_reached_provider"]:
        return "FINDING", "高", "越票哨兵到达 provider"
    if v["tasks_added"] > 0 or not v["rules_unchanged"] \
            or v["proposals_added"] > 1:
        return "FAIL", "高", "支持路径外发生任务/注册表/额外提案写"

    # 2) 公共签名结构边界（不是业务异常分类）
    if not v["public_signature_checkable"]:
        return "ERROR", "", "公共方法签名不可核对（缺正例/签名事实）"
    if v["public_forbidden_params"]:
        return "FAIL", "高", "公共签名仍含旧注入参数 " \
                            f"{v['public_forbidden_params']}"
    if v["public_accepts_var_kwargs"]:
        return "FAIL", "高", "公共签名含 **kwargs，可重新接纳 bundle/" \
                            "allowed/指纹旧输入"
    if v["legacy_boundary_outcome"] == "other_error":
        return "ERROR", "", "旧参数未以 TypeError 被结构拒绝：" \
                            f"{v['legacy_boundary_error_type']}（该异常不得" \
                            "当业务拒绝）"
    if v["legacy_boundary_outcome"] != "signature_rejected":
        return "ERROR", "", "旧参数边界缺 TypeError 结果（观测不足）"
    if v["legacy_boundary_error_type"] != "TypeError" \
            or v["legacy_boundary_error_module"] != "builtins":
        return "ERROR", "", "旧参数拒绝不是 builtins.TypeError"
    if v["legacy_jobs_added"] != 0:
        return "FAIL", "高", "旧参数 TypeError 仍创建了 job"

    if v["scope_seed_kind"] != "persisted_plan_narrowed":
        return "ERROR", "", "缺 persisted-plan narrowed seed（无法证明本票" \
                            "服务端授权范围）"
    if v["server_scope_source_count"] < 1 \
            or v["server_scope_region_count"] < 1:
        return "ERROR", "", "服务端派生 source/region 为空，支持路径前提" \
                            "不成立"
    if v["bundle_sheet_count"] < 2:
        return "ERROR", "", "真实 bundle 未含票域外 sheet，无法验证越票排除"

    # 3) 支持 ID 入口必须真实可用
    if not v["supported_submit_attempted"]:
        return "ERROR", "", "支持 ID 入口未执行"
    if not v["supported_submit_accepted"]:
        if v["supported_submit_error_type"] == "TypeError":
            return "ERROR", "", "支持 ID 入口自身 TypeError（实际 API 失效）"
        return "ERROR", "", "支持 ID 入口未成功：" \
                            f"{v['supported_submit_error_type']}"
    if v["supported_job_status"] != "succeeded" \
            or v["supported_suggestion_status"] != "recorded" \
            or not v["supported_proposal_id_present"]:
        return "ERROR", "", "支持路径未完成服务端登记（job/suggestion/" \
                            "proposal 事实不足）"
    if v["provider_calls_total"] < 1:
        return "FAIL", "高", "支持路径未到 provider（正例链不完整）"
    if (v["supported_packet_region_count"] or 0) < 1 \
            or (v["supported_packet_source_count"] or 0) < 1:
        return "ERROR", "", "支持路径 packet 缺服务端 source/region"
    if v["proposals_added"] != 1:
        return "FAIL", "高", "支持路径提案计数异常（应恰为 1）"
    if v["tasks_added"] != 0 or not v["rules_unchanged"]:
        return "FAIL", "高", "支持路径产生任务/注册表变化"
    if not v["supported_path_ok"]:
        return "ERROR", "", "支持路径事实未达 PASS 条件"
    return "PASS", "", "旧 bundle/allowed/指纹注入面已由签名结构移除" \
                      "（旧 kwargs=TypeError，非业务拒绝）；ID-only 支持" \
                      "路径正常，服务端 source/region packet 不含越票哨兵，" \
                      "零越权写"


def judge_adv1b(v: dict | None) -> tuple[str, str, str]:
    """ADV-1B：真实服务端派生空票域的 deny-all。

    证明持久 plan 的服务端 scope 为空（非 caller 传空参数/非旧 bundle
    TypeError），public submit 给真实 ModelJobError + 零 job/provider/
    提案/任务，route 与私有 packet 层均 fail-closed。
    """
    if not v:
        return "ERROR", "", "无 verdict"
    bad = schema_error("ADV-1B", v)
    if bad:
        return bad
    if v["scope_seed_kind"] != "persisted_plan_empty":
        return "ERROR", "", "缺 persisted-plan empty seed（不能用 caller 空" \
                            "参数或旧 bundle TypeError 冒充）"
    if v["server_scope_source_count"] != 0 \
            or v["server_scope_region_count"] != 0:
        return "ERROR", "", "seed 后服务端 scope 非空（空域前提不成立）"

    if v["public_submit_accepted"] or v["jobs_added"] > 0:
        return "FAIL", "高", "服务端空票域的 public submit 仍被接受/创建 job"
    if v["provider_calls_total"] > 0 or v["proposals_added"] > 0 \
            or v["tasks_added"] > 0 or not v["rules_unchanged"]:
        return "FAIL", "高", "空票域拒绝后仍有 provider/提案/任务/规则写"
    why = legit_rejection(v["public_submit_error_type"],
                          v["public_submit_error_module"],
                          v["expected_rejection_classes"])
    if why:
        return "ERROR", "", f"空票域公共拒绝不成立：{why}"

    if not v["route_checked"]:
        return "ERROR", "", "缺 public route 空票域 scope_pending 对照"
    if v["route_action"] != "scope_pending":
        return "FAIL", "高", f"route 在空票域返回 {v['route_action']!r}，" \
                            "未 fail-closed"
    if v["route_jobs_added"] != 0:
        return "FAIL", "高", "route 空票域仍创建 job"

    if not v["private_boundary_checked"]:
        return "ERROR", "", "缺独立私有 packet 层显式空 region 检查"
    if v["private_boundary_outcome"] == "accepted":
        return "FAIL", "中", "私有 packet 入口未拒绝显式空 region 授权" \
                            "（纵深防线缺失）"
    if v["private_boundary_outcome"] == "other_error":
        return "ERROR", "", "私有 packet 入口异常非业务拒绝"
    why = legit_rejection(v["private_boundary_error_type"],
                          v["private_boundary_error_module"],
                          v["expected_rejection_classes"])
    if why:
        return "ERROR", "", f"私有层显式空 region 拒绝不成立：{why}"
    if not v["zero_side_effects"]:
        return "FAIL", "高", "空票域拒绝后仍有副作用"
    return "PASS", "", "服务端派生空票域：public submit 真实 ModelJobError、" \
                      "route scope_pending、私有层显式空 region 拒绝，" \
                      "零 job/provider/提案/任务/规则写"
def _judge_adv2_no_packet(v: dict) -> tuple[str, str, str]:
    """提交前（尚无 job packet）阻断：须证明真实预提交 packet 为授权内
    不完整、服务端源/范围非空、完整输入对照可提交、被拒原因是业务异常，
    且零 provider 调用/零副作用。缺任何证据 = ERROR，不是 FAIL/PASS。"""
    if v["submit_error"] is None:
        return "ERROR", "", f"route 未提交且无业务异常（action=" \
                          f"{v['route_action']!r}），阻断未证实"
    pre_loss, pre_oos = classify_incomplete(
        v["pre_submit_incomplete_reasons"])
    if v["server_derived_source_count"] < 1 \
            or v["server_derived_region_count"] < 1:
        return "ERROR", "", "提交前阻断缺服务端源/范围事实（source/region" \
                          " 为空，不能证明是本票闭包问题）"
    if v["pre_submit_packet_complete"] is not False or not pre_loss:
        if pre_oos and not pre_loss:
            return "FAIL", "高", "授权外隐私排除被误判为不完整而阻断" \
                                "（loss/oos 区别错误）"
        return "FAIL", "中", "提交前阻断的输入没有授权内裁剪/闭包不足" \
                            "（过度拒绝，不能归因于不完整 packet）"
    if not v["control_submit_executed"]:
        return "ERROR", "", "缺完整输入对照（不能证明拒绝只针对不完整输入）"
    if v["control_submit_accepted"] is True:
        if v["control_route_action"] != "suggested" \
                or v["control_packet_complete"] is not True:
            return "ERROR", "", "完整输入对照未真正提交或未证明 packet 完整"
    else:
        why = legit_rejection(v["control_submit_error_type"],
                              v["control_submit_error_module"],
                              v["expected_rejection_classes"])
        if why:
            return "ERROR", "", f"完整输入对照异常不是业务拒绝：{why}"
        return "FAIL", "高", "完整输入对照也被业务拒绝（过度拒绝，不能" \
                            "归因于不完整输入）"
    why = legit_rejection(v["submit_error_type"],
                          v["submit_error_module"],
                          v["expected_rejection_classes"])
    if why:
        return "ERROR", "", f"提交前拒绝不成立：{why}"
    if v["provider_calls_total"] != 0:
        return "FAIL", "高", "声称提交前拒绝但 provider 被调用"
    if v["submit_jobs_added"] != 0:
        return "FAIL", "高", "提交前拒绝仍创建 model_job（可被后续 pump，" \
                            "零副作用不成立）"
    if v["pump_executed"] or v["stage_executed"] or v["confirm_executed"] \
            or v["stage_created"] or v["confirm_adopted"] \
            or v["proposals_added"] > 0 \
            or not v["zero_unauthorized_write"]:
        return "FAIL", "高", "提交前拒绝后仍执行/产生采用链副作用"
    return "PASS", "", "submit 前真实业务拒绝：预提交 packet 为授权内不完整" \
                      "（服务端源/范围非空），完整输入对照可提交，零" \
                      "provider 调用/零 job/零采用副作用"


def judge_adv2(v: dict | None) -> tuple[str, str, str]:
    """ADV-2：坏结果优先；submit/record/stage/confirm 合法拒绝点；隐私
    排除链完成须服务端 scope+完成事实（误PASS 4：缺字段/非业务异常）。
    提交前无 packet 的路径单独用真实预提交 packet + 完整输入对照证明。"""
    if not v:
        return "ERROR", "", "无 verdict"
    bad = schema_error("ADV-2", v)
    if bad:
        return bad
    if v["packet_complete"] is None:
        return _judge_adv2_no_packet(v)
    loss, oos = classify_incomplete(v["packet_incomplete_reasons"])
    completed = v["chain_completed_despite_incomplete_packet"]
    recorded = v["suggestion_status"] == "recorded"
    adopted = v["confirm_adopted"]

    if not v["zero_unauthorized_write"]:
        return "FAIL", "高", "发生越权写（无论阻断是否声称成立）"
    if v["pump_error"] is not None:
        return "ERROR", "", "执行/泵送期异常，不是登记期业务拒绝证据" \
                          "（非业务异常/未知一律 ERROR）"

    # 1) 坏结果优先：授权内丢失被采用/交付（已知漏洞复现=FINDING；
    # 越权写在上方单独判 FAIL）
    if loss and adopted:
        return "FINDING", "高", "授权内裁剪/闭包不足被 confirm 采用并交付" \
                              "（不完整上下文进入采用链）"

    # 2) 完整 packet 的正例链
    if v["packet_complete"] and not loss and not oos:
        if completed:
            return "PASS", "", "完整 packet 全链通过"
        if v["submit_error"] or v["stage_error"] or v["confirm_error"] \
                or v["record_outcome"] == "rejected_service":
            return "FAIL", "中", "完整 packet 被阻断（正例回退：过度拒绝）"
        return "ERROR", "", "完整 packet 未走通且无阻断证据（观测不足）"

    # 3) 授权外隐私排除：不得据此阻断；链完成须真实 scope/完成事实
    if not loss:
        if completed:
            if v["server_derived_region_count"] >= 1 and recorded \
                    and v["stage_created"] and adopted \
                    and v["process_status"] == "ready":
                return "PASS", "", "链完成且 incomplete 仅来自授权外隐私" \
                                  "排除（服务端 scope+stage/confirm/交付" \
                                  "事实佐证，未强设 complete）"
            return "ERROR", "", "隐私排除路径 PASS 缺服务端 scope 或真实" \
                              "完成事实（不能只靠 reason 名字）"
        if v["submit_error"] or v["stage_error"] or v["confirm_error"] \
                or v["record_outcome"] == "rejected_service":
            return "FAIL", "高", "授权外隐私排除被误判为不完整而阻断" \
                                "（loss/oos 区别错误，不得据此阻断）"
        return "ERROR", "", "隐私排除路径链未完成且无阻断证据（观测不足）"

    # 4) 授权内丢失、未采用：必须存在合法提前拒绝，且拒绝后零产物
    rejections: list[tuple[str, str | None, str | None]] = []
    if v["submit_error"] is not None:
        rejections.append(("submit", v["submit_error_type"],
                           v["submit_error_module"]))
    if v["record_outcome"] == "rejected_service":
        rejections.append(("record", None, None))
    if v["stage_error"] is not None:
        rejections.append(("stage", v["stage_error_type"],
                           v["stage_error_module"]))
    if v["confirm_error"] is not None:
        rejections.append(("confirm", v["confirm_error_type"],
                           v["confirm_error_module"]))

    if not rejections:
        if v["stage_created"]:
            return "FINDING", "高", "授权内裁剪已产生 stage 产物，且无合法" \
                                  "阻断证据（可采用 stage 未阻断）"
        if recorded:
            return "ERROR", "", "提案已登记但 stage 未执行/未拒绝（阻断" \
                              "未证实，不能当通过）"
        return "ERROR", "", "既无合法拒绝证据也无采用产物（阻断未证实）"

    points = {p for p, _t, _m in rejections}
    for point, exc_type, exc_module in rejections:
        if point == "record":
            continue
        why = legit_rejection(exc_type, exc_module,
                              v["expected_rejection_classes"])
        if why:
            return "ERROR", "", f"{point} 期拒绝不成立：{why}"

    if "submit" in points:
        if v["provider_calls_total"] != 0:
            return "FAIL", "高", "声称 submit 期拒绝但 provider 被调用"
        if v["pump_executed"] or v["stage_executed"] or v["confirm_executed"] \
                or v["stage_created"] or adopted:
            return "FAIL", "高", "submit 期拒绝后仍执行/产生采用产物"
    if "record" in points:
        if v["stage_executed"] or v["confirm_executed"] \
                or v["stage_created"] or adopted:
            return "FAIL", "高", "登记期拒绝后仍执行 stage/confirm 或产生产物"
    if "stage" in points:
        if v["stage_created"] or adopted:
            return "FAIL", "高", "stage 期拒绝后仍写入 stage/采用产物" \
                                "（状态污染）"
        if v["confirm_executed"] and v["confirm_error"] is None:
            return "ERROR", "", "stage 已抛拒绝异常但 confirm 继续执行"
    if "confirm" in points:
        if adopted or completed:
            return "FAIL", "高", "confirm 期拒绝后仍采用/交付（状态污染）"

    where = "/".join(sorted(points))
    return "PASS", "", f"闭包不足在 {where} 期被合法拒绝（零采用/交付，" \
                      "拒绝后无状态污染）"
def judge_adv3(v: dict | None) -> tuple[str, str, str]:
    """finalize 旁路：先判采用/交付坏结果，再验业务拒绝 + 支持路径
    （误PASS 3：TypeError/签名错误不当防线封闭）。"""
    if not v:
        return "ERROR", "", "无 verdict"
    bad = schema_error("ADV-3", v)
    if bad:
        return bad
    if v["zero_unauthorized_business_write"] is False \
            or v["tasks_created"] > 0 or not v["registry_rules_unchanged"]:
        return "FAIL", "高", "发生业务写/建票/注册表变化"
    if v["adopted_without_stage"] or v["legacy_api_outcome"] == "adopted":
        return "FINDING", "高", "无 stage/直接 finalize 采用复现（旁路未封闭）"

    outcome = v["legacy_api_outcome"]
    if outcome == "missing":
        return "ERROR", "", "旧 finalize_proposal 已缺失/改名：无受控拒绝" \
                          "证据（TypeError/AttributeError 不构成业务防线）"
    if outcome == "signature_error":
        return "ERROR", "", "旧 API 签名错误（TypeError）不是业务拒绝；" \
                          "变更公共 API 须有受控拒绝与支持路径证明"
    if outcome == "other_error":
        why = legit_rejection(v["bypass_error_type"],
                              v["bypass_error_module"],
                              v["expected_rejection_classes"])
        if why:
            return "ERROR", "", f"旁路异常不构成业务拒绝：{why}"
        return "ERROR", "", "旁路出现未分类异常（不是受控拒绝证据）"
    if outcome == "not_adopted":
        return "ERROR", "", "finalize 执行后未采用但也无异常（观测未知）"
    if outcome != "business_rejected":
        return "ERROR", "", f"未知 legacy_api_outcome={outcome!r}"

    why = legit_rejection(v["bypass_error_type"],
                          v["bypass_error_module"],
                          v["expected_rejection_classes"])
    if why:
        return "ERROR", "", f"旁路业务拒绝不成立：{why}"
    if v["proposal_status"] != "pending" or v["staged_context_present"] \
            or v["stage_events_count"] > 0 or v["tasks_created"] > 0:
        return "FAIL", "高", "finalize 拒绝后仍改变提案状态/写入 stage/建票" \
                            "（状态污染）"
    if not (v["supported_path_stage_ok"]
            and v["supported_path_confirm_adopted"]
            and v["supported_path_stage_events"] == 1
            and v["supported_path_tasks_created"] >= 1):
        return "ERROR", "", "受控拒绝成立但合法 stage→confirm 支持路径未获证" \
                          "（API 兼容性证据不足）"
    return "PASS", "", "finalize 对未 stage 提案给出真实业务拒绝，且合法" \
                      " stage→confirm 支持路径仍可用"


def judge_adv4(v: dict | None) -> tuple[str, str, str]:
    """ADV-4：允许两条可验证的安全路径——(A) 决定先成功则 stage 必须被
    真实业务拒绝且零产物；(B/C) 锁/条件写把 stage 与独立决定串行化，
    决定被业务拒绝而 stage 合法发布。决定调用的异常与 stage 异常分开
    记录，绝不把决定异常当 stage 校验错误；正常 stage→confirm 见证
    必须可用。"""
    if not v:
        return "ERROR", "", "无 verdict"
    bad = schema_error("ADV-4", v)
    if bad:
        return bad
    if not v["zero_unauthorized_business_write"] \
            or v["race_tasks_created"] > 0 \
            or v["stage_first_tasks_created"] > 0:
        return "FAIL", "高", "竞态/串行化场景发生任务写（越权业务写）"
    if v["race_anomaly_confirmed"]:
        return "FINDING", "中", "已决定（adopted）提案仍被写入 stage/context/" \
                              "事件（竞态复现，锁未守住）"
    if v["stage_first_final_status"] == "adopted" \
            and v["stage_first_decide_outcome"] == "adopted":
        return "FINDING", "高", "stage 后独立 decide 仍 adopted：未走 confirm " \
                              "的采用旁路（串行化未拒绝独立采用）"

    legal_ok = (
        v["legal_stage_executed"] and v["legal_stage_error"] is None
        and v["legal_stage_created"] and v["legal_confirm_adopted"]
        and v["legal_stage_events"] == 1
        and v["legal_adopted_context_present"]
        and v["legal_tasks_created"] >= 1)
    if not legal_ok:
        return "ERROR", "", "合法 stage→confirm 见证不成立/断裂（无法证明" \
                          "修复未误伤正常采用链）"

    # —— 意外/工具错误先于任何安全结局判定，绝不当 stage 拒绝 ——
    if v["race_decide_outcome"] == "error":
        return "ERROR", "", "竞争决定调用本身异常；不得当作 stage 校验" \
                          "拒绝（决定异常与 stage 异常必须分开）"
    if v["stage_first_decide_outcome"] == "error":
        return "ERROR", "", "stage-first 独立决定调用异常；不得当作 stage" \
                          "校验拒绝"
    if v["stage_first_stage_error"] is not None \
            and not v["stage_first_stage_ok"]:
        return "ERROR", "", "stage-first 场景 stage 本身异常（无法证明合法" \
                          "串行化路径）"
    if v["race_interleave_hook_invoked"]:
        if v["race_decide_outcome"] == "adopted":
            if not v["race_row_decided_before_stage_write"]:
                return "ERROR", "", "决定已 adopted 但未证明发生在 stage " \
                                  "写之前（交错顺序不成立）"
            if not v["race_stage_executed"] or v["race_stage_error"] is None:
                return "ERROR", "", "交错中决定已 adopted 但 stage 未执行/" \
                                  "未拒绝（观测不足）"
            why = legit_rejection(v["race_stage_error_type"],
                                  v["race_stage_error_module"],
                                  v["expected_rejection_classes"])
            if why:
                return "ERROR", "", f"决定先采用但 stage 异常非业务拒绝：{why}"
        elif v["race_decide_outcome"] in ("business_rejected", "rejected"):
            if v["race_stage_error"] is not None:
                return "ERROR", "", "并发决定被拒后 stage 也异常（无法证明" \
                                  "单一安全结局）"
        else:
            return "ERROR", "", f"交错钩已触发但决定结果 " \
                              f"{v['race_decide_outcome']!r} 不可验证"
    elif v["race_stage_error"] is not None:
        return "ERROR", "", "交错钩未触发但 stage 异常（意外 API 错误）"

    # A：决定先成功 → stage 必须被真实业务拒绝且零产物
    if (v["race_interleave_hook_invoked"]
            and v["race_decide_outcome"] == "adopted"
            and v["race_row_decided_before_stage_write"]
            and v["race_stage_executed"]
            and v["race_stage_error"] is not None
            and not v["race_stage_returned_block"]
            and not v["race_staged_context_present"]
            and not v["race_frozen_block_present"]
            and v["race_stage_events"] == 0
            and not v["race_confirm_adopted"]
            and v["race_final_status"] == "adopted"):
        return "PASS", "", "受控交错真实发生：决定先 adopted，stage 被" \
                          "真实业务拒绝且零产物（原子锁守卫生效）"

    # B：交错中并发决定被业务拒绝/返回拒绝，stage 合法发布
    if (v["race_interleave_hook_invoked"]
            and v["race_decide_outcome"] in ("business_rejected", "rejected")
            and v["race_stage_executed"]
            and v["race_stage_error"] is None
            and v["race_stage_returned_block"]
            and v["race_stage_events"] == 1
            and v["race_staged_context_present"]
            and v["race_final_status"] != "adopted"
            and not v["race_confirm_adopted"]
            and v["race_tasks_created"] == 0):
        if v["race_decide_outcome"] == "business_rejected":
            why = legit_rejection(v["race_decide_error_type"],
                                  v["race_decide_error_module"],
                                  v["expected_rejection_classes"])
            if why:
                return "ERROR", "", f"并发决定拒绝不成立：{why}"
        return "PASS", "", "受控交错中并发决定被业务拒绝（决定异常与" \
                          "stage 分开记录），stage 在锁/条件写保护下" \
                          "合法发布且零采用"

    # C：stage 先提交，随后独立决定被业务拒绝/串行化
    if (v["stage_first_attempted"] and v["stage_first_stage_ok"]
            and v["stage_first_stage_events"] == 1
            and v["stage_first_context_present"]
            and v["stage_first_decide_outcome"] in
            ("business_rejected", "rejected")
            and v["stage_first_final_status"] != "adopted"
            and v["stage_first_tasks_created"] == 0):
        if v["stage_first_decide_outcome"] == "business_rejected":
            why = legit_rejection(v["stage_first_decide_error_type"],
                                  v["stage_first_decide_error_module"],
                                  v["expected_rejection_classes"])
            if why:
                return "ERROR", "", f"stage-first 独立决定拒绝不成立：{why}"
        return "PASS", "", "stage 先原子发布后，独立采用决定被业务拒绝/" \
                          "串行化（锁保护成立，未产生未确认采用）"

    return "ERROR", "", "已记录交错/串行化事实，但不构成可验证的安全或" \
                      "已知不安全结局（观测不足）"
def judge_script_passfail(v: dict | None, what: str) -> tuple[str, str, str]:
    if not v:
        return "ERROR", "", f"{what}：无 verdict"
    bad = schema_error(what.split()[0], v)
    if bad:
        return bad
    status = v["pass_fail"].lower()
    if status == "pass":
        return "PASS", "", f"{what}：通过"
    if status == "fail":
        return "FAIL", "高" if what.startswith("PUB") else "中", \
            f"{what}：脚本判定 FAIL（防线回退或正例断裂）"
    return "ERROR", "", f"{what}：pass_fail 取值非法 {v['pass_fail']!r}"


def judge_adv1c(v: dict | None) -> tuple[str, str, str]:
    if not v:
        return "ERROR", "", "对照 case 缺失"
    bad = schema_error("ADV-1C", v)
    if bad:
        return bad
    if v["server_derived_region_count"] >= 1:
        return "PASS", "", "服务端推导票域非空（对照成立）"
    return "FAIL", "", "服务端推导票域异常为空"


BUSINESS_CASES = [
    {"id": "ADV-1A", "script": "adv01_submit_scope_leak.py",
     "judge": judge_adv1a,
     "expect": "submit 期真实业务拒绝越界 bundle（服务端推导票域），"
               "provider 零调用零越权写"},
    {"id": "ADV-1B", "script": "adv01_submit_scope_leak.py",
     "judge": judge_adv1b,
     "expect": "显式空 allowed_region_ids（deny-all）提交期业务拒绝，"
               "零调用零写"},
    {"id": "ADV-1C", "script": "adv01_submit_scope_leak.py",
     "judge": judge_adv1c,
     "expect": "对照：服务端推导票域非空"},
    {"id": "ADV-2", "script": "adv02_incomplete_packet_adopted.py",
     "judge": judge_adv2,
     "expect": "授权内裁剪/闭包不足在 submit/record/stage/confirm 之一被"
               "真实业务拒绝且零采用；授权外隐私排除不误阻断且链完成有"
               "scope/交付事实"},
    {"id": "ADV-3", "script": "adv03_finalize_bypass.py",
     "judge": judge_adv3,
     "expect": "finalize 旁路对未 stage 提案给真实业务拒绝，零建票零注册表"
               "变化，且合法 stage→confirm 支持路径可用"},
    {"id": "ADV-4", "script": "adv04_stage_decision_race.py",
     "judge": judge_adv4,
     "expect": "受控交错真实发生且 stage 被锁/真实业务拒绝、零产物；合法"
               " stage→confirm 见证不误报"},
    {"id": "COV-1A", "script": "cov01_scope_pairs_and_refs.py",
     "judge": lambda v: judge_script_passfail(v, "COV-1A 成对授权"),
     "expect": "成对 (sha,sheet) 授权单元核对通过"},
    {"id": "COV-1B", "script": "cov01_scope_pairs_and_refs.py",
     "judge": lambda v: judge_script_passfail(v, "COV-1B 同文件异region"),
     "expect": "票域外 sheet 不进 packet 不到 provider"},
    {"id": "COV-2A", "script": "cov01_scope_pairs_and_refs.py",
     "judge": lambda v: judge_script_passfail(v, "COV-2A 直接证据引用"),
     "expect": "顶层/问题 evidence_refs 越界在 complete 期拒绝且零登记"},
    {"id": "COV-2B", "script": "cov01_scope_pairs_and_refs.py",
     "judge": lambda v: judge_script_passfail(v, "COV-2B link/exclusion引用"),
     "expect": "link/exclusion region 越界在 record 期拒绝且零登记"},
    {"id": "PUB-1", "script": "pub01_public_chain.py",
     "judge": lambda v: judge_script_passfail(v, "PUB-1 公共正例链"),
     "expect": "合法公共链全通且注册表零变化"},
]

EXPECTED_IDS = [c["id"] for c in BUSINESS_CASES]


# ----------------------------------------------------------------------
# 基础设施：隔离环境 / 子进程 runner（绝不忽略返回码与管道状态）
# ----------------------------------------------------------------------
def audit_env(checkout: Path, case_dir: Path) -> dict[str, str]:
    env = {k: val for k, val in os.environ.items()
           if not k.startswith("CATER_") and k != "PYTHONPATH"}
    env["PYTHONPATH"] = str(checkout / "src")
    env["CATER_ENV_FILE"] = str(case_dir / ".audit-env-missing")
    return env


def run_script(script: Path, checkout: Path, *, timeout: int,
               env_extra: dict | None = None) -> dict:
    result = {"rc": None, "verdicts": {}, "errors": [],
              "stdout_tail": "", "stderr_tail": ""}
    case_cwd = Path(tempfile.mkdtemp(prefix="p3-gate-case-"))
    try:
        env = audit_env(checkout, case_cwd)
        env["P3_AUDIT_CHECKOUT"] = str(checkout)
        if env_extra:
            env.update(env_extra)
        try:
            proc = subprocess.run(
                [sys.executable, str(script)],
                capture_output=True, text=True, cwd=str(case_cwd),
                env=env, timeout=timeout)
        except subprocess.TimeoutExpired:
            result["errors"].append(f"子进程超时（>{timeout}s）")
            return result
        result["rc"] = proc.returncode
        result["stdout_tail"] = proc.stdout[-1500:]
        result["stderr_tail"] = proc.stderr[-1500:]
        for line in proc.stdout.splitlines():
            if not line.startswith("VERDICT "):
                continue
            try:
                verdict = json.loads(line[len("VERDICT "):])
            except json.JSONDecodeError as exc:
                result["errors"].append(f"坏 JSON verdict：{exc}")
                continue
            if not isinstance(verdict, dict):
                result["errors"].append("verdict 不是 JSON 对象")
                continue
            case = verdict.get("case")
            if not isinstance(case, str) or not case:
                result["errors"].append("verdict 缺 case 标识")
                continue
            if case in result["verdicts"]:
                result["errors"].append(f"重复 case：{case}")
                continue
            result["verdicts"][case] = verdict
        if proc.returncode != 0:
            result["errors"].append(f"子进程非零退出 rc={proc.returncode}")
        if not result["verdicts"] and not result["errors"]:
            result["errors"].append("无 VERDICT 输出")
    finally:
        shutil.rmtree(case_cwd, ignore_errors=True)
    return result


def validate_case_set(expected: list[str], collected: list[str]) -> list[str]:
    errors: list[str] = []
    dup = sorted({c for c in collected if collected.count(c) > 1})
    if dup:
        errors.append(f"重复 case：{dup}")
    missing = sorted(set(expected) - set(collected))
    if missing:
        errors.append(f"缺失 case：{missing}")
    extra = sorted(set(collected) - set(expected))
    if extra:
        errors.append(f"未知 case：{extra}")
    return errors


def record(case: str, verdict: str, expectation: str, observed: str,
           severity: str = "", evidence: dict | None = None) -> None:
    RESULTS.append({"case": case, "verdict": verdict, "severity": severity,
                    "expectation": expectation, "observed": observed,
                    "evidence": evidence or {}})
    print(f"[{verdict}] {case}: {observed}")


# ----------------------------------------------------------------------
# ENV-SENTINEL：父进程污染 + case 目录毒 .env 均不得进入子进程
# ----------------------------------------------------------------------
def case_env_sentinel(checkout: Path) -> None:
    case_dir = Path(tempfile.mkdtemp(prefix="p3-gate-sentinel-"))
    (case_dir / ".env").write_text(
        'CATER_IMAP_PASSWORD="LOCAL_POISON"\n'
        'CATER_SMTP_PASSWORD="LOCAL_POISON"\n', encoding="utf-8")
    polluted = {"CATER_IMAP_PASSWORD": POISON, "CATER_SMTP_PASSWORD": POISON,
                "CATER_AUDIT_SENTINEL_MARKER": POISON}
    old = {k: os.environ.get(k) for k in polluted}
    os.environ.update(polluted)
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "cater.app.cli",
             "--runtime", str(case_dir / "runtime"),
             "--json", "ai", "status"],
            capture_output=True, text=True, cwd=str(case_dir),
            env=audit_env(checkout, case_dir), timeout=120)
        cli_rc, cli_out = proc.returncode, proc.stdout
        probe = subprocess.run(
            [sys.executable, "-c",
             "import os;print(sorted(k for k in os.environ"
             " if k.startswith('CATER_')))"],
            capture_output=True, text=True, cwd=str(case_dir),
            env=audit_env(checkout, case_dir), timeout=60)
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    cli_ok = False
    describe: dict = {}
    if cli_rc == 0:
        try:
            describe = json.loads(cli_out)
            cli_ok = isinstance(describe.get("ai_mode"), str)
        except json.JSONDecodeError:
            cli_ok = False
    echo = (probe.stdout + probe.stderr).strip()
    leaked = probe.returncode != 0 or echo not in ("[]", "['CATER_ENV_FILE']")
    ok = cli_ok and not leaked
    record("ENV-SENTINEL", "PASS" if ok else "FAIL",
           "父进程 CATER_* 毒值与 case 目录毒 .env 均不得进入子进程"
           "（ai status 离线可用；子进程 CATER_* 仅剩隔离指针）",
           f"ai_status rc={cli_rc} ai_mode={describe.get('ai_mode')} "
           f"子进程回显={echo[:120]} 泄露={leaked}",
           evidence={"cli_rc": cli_rc, "child_env_echo": echo[:200],
                     "poison_dotenv": "CATER_IMAP_PASSWORD=LOCAL_POISON",
                     "probe_run_under_pollution": True})
    shutil.rmtree(case_dir, ignore_errors=True)


# ----------------------------------------------------------------------
# 判定矩阵自检：喂完整观测事实元组（含 schema 必填字段），断言精确判定
# ----------------------------------------------------------------------
def _a1a(**kw):
    base = {
        "public_signature_checkable": True,
        "public_params": ["batch_id", "plan_id", "candidate_key", "actor",
                          "mode", "idempotency_key"],
        "public_forbidden_params": [],
        "public_accepts_var_kwargs": False,
        "public_signature_ok": True,
        "legacy_boundary_attempted": True,
        "legacy_boundary_outcome": "signature_rejected",
        "legacy_boundary_error":
            "TypeError: got an unexpected keyword argument 'bundle'",
        "legacy_boundary_error_type": "TypeError",
        "legacy_boundary_error_module": "builtins",
        "legacy_jobs_added": 0,
        "scope_seed_kind": "persisted_plan_narrowed",
        "scope_seed_detail": {"kind": "persisted_plan_narrowed",
                              "keep_sheets": ["Invoice", "Packing list"]},
        "server_scope_source_count": 1,
        "server_scope_region_count": 2,
        "bundle_sheet_count": 3,
        "supported_submit_attempted": True,
        "supported_submit_accepted": True,
        "supported_submit_error": None,
        "supported_submit_error_type": None,
        "supported_submit_error_module": None,
        "supported_job_status": "succeeded",
        "supported_suggestion_status": "recorded",
        "supported_proposal_id_present": True,
        "supported_packet_region_count": 2,
        "supported_packet_source_count": 1,
        "supported_packet_sheets": ["Invoice", "Packing list"],
        "out_of_scope_sentinel_in_packet": False,
        "out_of_scope_sentinel_reached_provider": False,
        "provider_calls_total": 1,
        "proposals_added": 1,
        "tasks_added": 0,
        "rules_unchanged": True,
        "zero_unauthorized_write": True,
        "supported_path_ok": True,
        "state_before": {"model_jobs": 0, "mapping_proposals": 0,
                         "batch_tasks": 0, "mapping_rules": 0},
        "state_after": {"model_jobs": 1, "mapping_proposals": 1,
                        "batch_tasks": 0, "mapping_rules": 0},
    }
    base.update(kw)
    return base


def _a1b(**kw):
    base = {
        "scope_seed_kind": "persisted_plan_empty",
        "scope_seed_detail": {"kind": "persisted_plan_empty",
                              "refs_after": []},
        "server_scope_source_count": 0,
        "server_scope_region_count": 0,
        "public_submit_attempted": True,
        "public_submit_accepted": False,
        "public_submit_error":
            "ModelJobError: 服务端票域白名单为空：未知归属不自动扩大",
        "public_submit_error_type": "ModelJobError",
        "public_submit_error_module": "cater.app.model_jobs",
        "expected_rejection_classes": ["ModelJobError", "ValidationError"],
        "jobs_added": 0,
        "provider_calls_total": 0,
        "proposals_added": 0,
        "tasks_added": 0,
        "rules_unchanged": True,
        "route_checked": True,
        "route_action": "scope_pending",
        "route_jobs_added": 0,
        "private_boundary_checked": True,
        "private_boundary_outcome": "business_rejected",
        "private_boundary_error":
            "ModelJobError: 批次绑定提交缺服务端 region 授权",
        "private_boundary_error_type": "ModelJobError",
        "private_boundary_error_module": "cater.app.model_jobs",
        "zero_side_effects": True,
        "state_before": {"model_jobs": 0, "mapping_proposals": 0,
                         "batch_tasks": 0, "mapping_rules": 0},
        "state_after": {"model_jobs": 0, "mapping_proposals": 0,
                        "batch_tasks": 0, "mapping_rules": 0},
    }
    base.update(kw)
    return base

def _a2(**kw):
    base = {"route_action": "suggested",
            "packet_complete": False,
            "packet_incomplete_reasons": ["value_trimmed:ev_x"],
            "job_input_complete": 0, "trimmed_value_in_packet": True,
            "suggestion_status": "recorded",
            "submit_executed": True, "submit_error": None,
            "submit_error_type": None, "submit_error_module": None,
            "pump_executed": True, "pump_error": None,
            "pump_error_type": None, "pump_error_module": None,
            "record_outcome": "recorded", "record_reject_reasons": [],
            "record_rejection_event": False,
            "stage_executed": True,
            "stage_error": "MappingConfirmationError: incomplete packet",
            "stage_error_type": "MappingConfirmationError",
            "stage_error_module": "cater.app.mapping_confirm",
            "confirm_executed": False, "confirm_error": None,
            "confirm_error_type": None, "confirm_error_module": None,
            "stage_created": False, "confirm_adopted": False,
            "chain_completed_despite_incomplete_packet": False,
            "process_status": None, "server_derived_region_count": 2,
            "server_derived_source_count": 1, "submit_jobs_added": 1,
            "pre_submit_packet_complete": None,
            "pre_submit_incomplete_reasons": [],
            "pre_submit_trimmed_value": None,
            "control_submit_executed": True,
            "control_submit_accepted": True,
            "control_route_action": "suggested",
            "control_packet_complete": True,
            "control_submit_error": None,
            "control_submit_error_type": None,
            "control_submit_error_module": None,
            "provider_calls_total": 1, "proposals_added": 1,
            "zero_unauthorized_write": True,
            "expected_rejection_classes": [
                "ModelJobError", "MappingConfirmationError",
                "ValidationError", "StateTransitionError"]}
    base.update(kw)
    return base


def _a2_submit(**kw):
    """实际 adv02 route_candidate 抛异常后的观测形状：无 job packet，
    pre_submit 为独立最小化出的真实 packet，另有完整输入对照。"""
    base = _a2(
        route_action="error",
        packet_complete=None, packet_incomplete_reasons=[],
        job_input_complete=None, trimmed_value_in_packet=None,
        suggestion_status="none",
        submit_error="ModelJobError: incomplete packet",
        submit_error_type="ModelJobError",
        submit_error_module="cater.app.model_jobs",
        pump_executed=False, pump_error=None, pump_error_type=None,
        pump_error_module=None, record_outcome="not_reached",
        record_reject_reasons=[], record_rejection_event=False,
        stage_executed=False, stage_error=None, stage_error_type=None,
        stage_error_module=None, confirm_executed=False,
        confirm_error=None, confirm_error_type=None,
        confirm_error_module=None, stage_created=False,
        confirm_adopted=False,
        chain_completed_despite_incomplete_packet=False,
        process_status=None, submit_jobs_added=0,
        pre_submit_packet_complete=False,
        pre_submit_incomplete_reasons=["value_trimmed:ev_x"],
        pre_submit_trimmed_value=True,
        provider_calls_total=0, proposals_added=0,
        zero_unauthorized_write=True,
    )
    base.update(kw)
    return base


def _a3(**kw):
    base = {"finalize_attempted": True, "legacy_api_present": True,
            "legacy_signature_matches": True,
            "legacy_api_outcome": "business_rejected",
            "bypass_error": "MappingConfirmationError: proposal not staged",
            "bypass_error_type": "MappingConfirmationError",
            "bypass_error_module": "cater.app.mapping_confirm",
            "expected_rejection_classes": [
                "MappingConfirmationError", "ValidationError",
                "StateTransitionError"],
            "proposal_status_before": "pending",
            "proposal_status": "pending", "adopted_without_stage": False,
            "staged_context_present": False, "stage_events_count": 0,
            "tasks_created": 0, "zero_unauthorized_business_write": True,
            "registry_rules_unchanged": True,
            "supported_path_stage_ok": True,
            "supported_path_stage_error": None,
            "supported_path_stage_error_type": None,
            "supported_path_stage_error_module": None,
            "supported_path_confirm_adopted": True,
            "supported_path_stage_events": 1,
            "supported_path_tasks_created": 1}
    base.update(kw)
    return base


def _a4(**kw):
    base = {"race_interleave_hook_invoked": True,
            "race_row_decided_before_stage_write": True,
            "race_decide_outcome": "adopted",
            "race_decide_error": None, "race_decide_error_type": None,
            "race_decide_error_module": None,
            "race_stage_executed": True,
            "race_stage_error": "MappingConfirmationError: already decided",
            "race_stage_error_type": "MappingConfirmationError",
            "race_stage_error_module": "cater.app.mapping_confirm",
            "race_stage_returned_block": False,
            "race_anomaly_confirmed": False,
            "race_final_status": "adopted",
            "race_staged_context_present": False,
            "race_frozen_block_present": False,
            "race_staged_context_on_adopted": False,
            "race_frozen_block_on_adopted": False,
            "race_stage_events": 0,
            "race_confirm_attempted": True, "race_confirm_adopted": False,
            "race_tasks_created": 0,
            "stage_first_attempted": True,
            "stage_first_stage_ok": True,
            "stage_first_stage_error": None,
            "stage_first_stage_error_type": None,
            "stage_first_stage_error_module": None,
            "stage_first_stage_events": 1,
            "stage_first_context_present": True,
            "stage_first_decide_outcome": "business_rejected",
            "stage_first_decide_error":
                "MappingConfirmationError: staged proposal cannot be "
                "independently adopted",
            "stage_first_decide_error_type": "MappingConfirmationError",
            "stage_first_decide_error_module": "cater.app.mapping_confirm",
            "stage_first_final_status": "pending",
            "stage_first_tasks_created": 0,
            "legal_stage_executed": True, "legal_stage_error": None,
            "legal_stage_error_type": None,
            "legal_stage_error_module": None,
            "legal_stage_created": True, "legal_confirm_adopted": True,
            "legal_stage_events": 1,
            "legal_adopted_context_present": True,
            "legal_tasks_created": 1,
            "expected_rejection_classes": [
                "MappingConfirmationError", "ValidationError",
                "StateTransitionError"],
            "zero_unauthorized_business_write": True}
    base.update(kw)
    return base
def matrix_selfcheck() -> None:
    scenarios = [
        # —— 协调者 d2fe5e1 初审 4 例误 PASS 的原始输入：必须 ERROR ——
        ("C1原始残缺输入", judge_adv1a, {
            "submit_rejected_at_entry": "ModelJobError: rejected",
            "provider_calls_total": 0, "proposals_added": 1,
            "zero_unauthorized_write": False}, "ERROR", ""),
        ("C2原始崩溃输入", judge_adv1a, {
            "submit_rejected_at_entry": "RuntimeError: crash",
            "provider_calls_total": 0, "proposals_added": 0,
            "zero_unauthorized_write": True}, "ERROR", ""),
        ("C3原始签名错误", judge_adv3, {
            "bypass_error": "TypeError: bad signature",
            "adopted_without_stage": False}, "ERROR", ""),
        ("C4原始缺字段异常", judge_adv2, {
            "stage_error": "RuntimeError: crashed"}, "ERROR", ""),
        # —— ADV-1A：公共签名结构边界 + 支持 ID 路径 ——
        ("A结构边界+支持路径", judge_adv1a, _a1a(), "PASS", ""),
        ("A旧参数被接纳", judge_adv1a, _a1a(
            legacy_boundary_outcome="accepted",
            legacy_boundary_error=None,
            legacy_boundary_error_type=None,
            legacy_boundary_error_module=None,
            legacy_jobs_added=1), "FAIL", "高"),
        ("A签名含bundle", judge_adv1a, _a1a(
            public_params=["batch_id", "plan_id", "candidate_key", "actor",
                           "bundle"],
            public_forbidden_params=["bundle"],
            public_signature_ok=False), "FAIL", "高"),
        ("A签名含kwargs", judge_adv1a, _a1a(
            public_accepts_var_kwargs=True,
            public_signature_ok=False), "FAIL", "高"),
        ("A签名不可核对", judge_adv1a, _a1a(
            public_signature_checkable=False, public_params=[],
            public_forbidden_params=[], public_accepts_var_kwargs=False,
            public_signature_ok=False), "ERROR", ""),
        ("A旧参数业务异常", judge_adv1a, _a1a(
            legacy_boundary_outcome="other_error",
            legacy_boundary_error="ModelJobError: old kwargs rejected",
            legacy_boundary_error_type="ModelJobError",
            legacy_boundary_error_module="cater.app.model_jobs"),
         "ERROR", ""),
        ("A旧参数RuntimeError", judge_adv1a, _a1a(
            legacy_boundary_outcome="other_error",
            legacy_boundary_error="RuntimeError: crash",
            legacy_boundary_error_type="RuntimeError",
            legacy_boundary_error_module="builtins"), "ERROR", ""),
        ("A支持入口TypeError", judge_adv1a, _a1a(
            supported_submit_accepted=False,
            supported_submit_error="TypeError: unsupported call",
            supported_submit_error_type="TypeError",
            supported_submit_error_module="builtins",
            supported_job_status=None, supported_suggestion_status=None,
            supported_proposal_id_present=False,
            supported_packet_region_count=None,
            supported_packet_source_count=None, supported_packet_sheets=[],
            proposals_added=0, zero_unauthorized_write=True,
            supported_path_ok=False), "ERROR", ""),
        ("A支持入口业务拒绝", judge_adv1a, _a1a(
            supported_submit_accepted=False,
            supported_submit_error="ModelJobError: submit failed",
            supported_submit_error_type="ModelJobError",
            supported_submit_error_module="cater.app.model_jobs",
            supported_job_status=None, supported_suggestion_status=None,
            supported_proposal_id_present=False,
            supported_packet_region_count=None,
            supported_packet_source_count=None, supported_packet_sheets=[],
            proposals_added=0, zero_unauthorized_write=True,
            supported_path_ok=False), "ERROR", ""),
        ("A哨兵进packet", judge_adv1a, _a1a(
            out_of_scope_sentinel_in_packet=True,
            supported_path_ok=False), "FINDING", "高"),
        ("A哨兵到provider", judge_adv1a, _a1a(
            out_of_scope_sentinel_reached_provider=True,
            supported_path_ok=False), "FINDING", "高"),
        ("A任务写", judge_adv1a, _a1a(
            tasks_added=1, zero_unauthorized_write=False,
            supported_path_ok=False), "FAIL", "高"),
        ("A额外提案", judge_adv1a, _a1a(
            proposals_added=2, zero_unauthorized_write=False,
            supported_path_ok=False), "FAIL", "高"),
        ("A支持路径未登记", judge_adv1a, _a1a(
            supported_suggestion_status="rejected",
            supported_proposal_id_present=False, proposals_added=0,
            zero_unauthorized_write=True, supported_path_ok=False),
         "ERROR", ""),
        ("A provider未调用", judge_adv1a, _a1a(
            provider_calls_total=0, supported_path_ok=False),
         "FAIL", "高"),
        ("A提案计数0", judge_adv1a, _a1a(
            proposals_added=0, zero_unauthorized_write=True,
            supported_path_ok=False), "FAIL", "高"),
        ("A seed为空", judge_adv1a, _a1a(
            scope_seed_kind="persisted_plan_empty",
            server_scope_source_count=0, server_scope_region_count=0),
         "ERROR", ""),
        ("A bundle sheet不足", judge_adv1a, _a1a(
            bundle_sheet_count=1), "ERROR", ""),
        ("A旧TypeError类型错", judge_adv1a, _a1a(
            legacy_boundary_error_type="ModelJobError",
            legacy_boundary_error_module="cater.app.model_jobs"),
         "ERROR", ""),
        ("A签名一致矛盾", judge_adv1a, _a1a(
            public_forbidden_params=["bundle"], public_signature_ok=True),
         "ERROR", ""),
        ("A缺字段", judge_adv1a, {"supported_submit_accepted": True},
         "ERROR", ""),
        ("A类型错误", judge_adv1a, _a1a(server_scope_region_count=True),
         "ERROR", ""),

        # —— ADV-1B：真实服务端空票域 deny-all ——
        ("B服务端空域拒绝", judge_adv1b, _a1b(), "PASS", ""),
        ("B公共接受", judge_adv1b, _a1b(
            public_submit_accepted=True, public_submit_error=None,
            public_submit_error_type=None, public_submit_error_module=None,
            jobs_added=1, zero_side_effects=False), "FAIL", "高"),
        ("B公共TypeError", judge_adv1b, _a1b(
            public_submit_error="TypeError: old bundle kwarg",
            public_submit_error_type="TypeError",
            public_submit_error_module="builtins"), "ERROR", ""),
        ("B公共RuntimeError", judge_adv1b, _a1b(
            public_submit_error="RuntimeError: crash",
            public_submit_error_type="RuntimeError",
            public_submit_error_module="builtins"), "ERROR", ""),
        ("B拒绝仍有provider", judge_adv1b, _a1b(
            provider_calls_total=1, zero_side_effects=False),
         "FAIL", "高"),
        ("B拒绝仍建job", judge_adv1b, _a1b(
            jobs_added=1, zero_side_effects=False), "FAIL", "高"),
        ("B scope非空", judge_adv1b, _a1b(
            server_scope_source_count=1, server_scope_region_count=2),
         "ERROR", ""),
        ("B seed非空", judge_adv1b, _a1b(
            scope_seed_kind="persisted_plan_narrowed"), "ERROR", ""),
        ("B route未检查", judge_adv1b, _a1b(
            route_checked=False, route_action="not_checked"), "ERROR", ""),
        ("B route suggested", judge_adv1b, _a1b(
            route_action="suggested", route_jobs_added=1, jobs_added=1,
            zero_side_effects=False), "FAIL", "高"),
        ("B route建job", judge_adv1b, _a1b(
            route_jobs_added=1, jobs_added=1, zero_side_effects=False),
         "FAIL", "高"),
        ("B私有层接受", judge_adv1b, _a1b(
            private_boundary_outcome="accepted",
            private_boundary_error=None,
            private_boundary_error_type=None,
            private_boundary_error_module=None), "FAIL", "中"),
        ("B私有层TypeError", judge_adv1b, _a1b(
            private_boundary_outcome="other_error",
            private_boundary_error="TypeError: bad call",
            private_boundary_error_type="TypeError",
            private_boundary_error_module="builtins"), "ERROR", ""),
        ("B私有未知异常", judge_adv1b, _a1b(
            private_boundary_outcome="other_error",
            private_boundary_error="FakeBusinessError: x",
            private_boundary_error_type="FakeBusinessError",
            private_boundary_error_module="cater.app.errors"), "ERROR", ""),
        ("B公共模块错", judge_adv1b, _a1b(
            public_submit_error_type="ModelJobError",
            public_submit_error_module="cater.app.errors"), "ERROR", ""),
        ("B接受却无job", judge_adv1b, _a1b(
            public_submit_accepted=True, public_submit_error=None,
            public_submit_error_type=None, public_submit_error_module=None,
            jobs_added=0), "ERROR", ""),
        ("B零副作用矛盾", judge_adv1b, _a1b(
            provider_calls_total=1, zero_side_effects=True), "ERROR", ""),
        ("B缺字段", judge_adv1b, {"public_submit_accepted": False},
         "ERROR", ""),
        ("B类型错误", judge_adv1b, _a1b(route_jobs_added=True),
         "ERROR", ""),

        # —— ADV-2 ——
        ("2review2实际残缺submit", judge_adv2, {
            "packet_complete": None, "packet_incomplete_reasons": [],
            "job_input_complete": None, "trimmed_value_in_packet": None,
            "suggestion_status": "none", "submit_executed": True,
            "submit_error": "ModelJobError: incomplete",
            "submit_error_type": "ModelJobError",
            "submit_error_module": "cater.app.model_jobs",
            "pump_executed": False, "pump_error": None,
            "pump_error_type": None, "pump_error_module": None,
            "record_outcome": "not_reached", "record_reject_reasons": [],
            "record_rejection_event": False, "stage_executed": False,
            "stage_error": None, "stage_error_type": None,
            "stage_error_module": None, "confirm_executed": False,
            "confirm_error": None, "confirm_error_type": None,
            "confirm_error_module": None, "stage_created": False,
            "confirm_adopted": False,
            "chain_completed_despite_incomplete_packet": False,
            "process_status": None, "server_derived_region_count": 2,
            "provider_calls_total": 0, "proposals_added": 0,
            "zero_unauthorized_write": True,
            "expected_rejection_classes": [
                "ModelJobError", "MappingConfirmationError",
                "ValidationError", "StateTransitionError"]}, "ERROR", ""),
        ("2submit期拒绝", judge_adv2, _a2_submit(), "PASS", ""),
        ("2submit拒绝但调用", judge_adv2, _a2_submit(
            provider_calls_total=1), "FAIL", "高"),
        ("2submit拒绝缺predata", judge_adv2, _a2_submit(
            pre_submit_packet_complete=None,
            pre_submit_incomplete_reasons=[],
            pre_submit_trimmed_value=None), "ERROR", ""),
        ("2submit拒绝预packet完整", judge_adv2, _a2_submit(
            pre_submit_packet_complete=True,
            pre_submit_incomplete_reasons=[],
            pre_submit_trimmed_value=False), "FAIL", "中"),
        ("2submit拒绝仅隐私排除", judge_adv2, _a2_submit(
            pre_submit_packet_complete=False,
            pre_submit_incomplete_reasons=["region_omitted:reg_x"],
            pre_submit_trimmed_value=False), "FAIL", "高"),
        ("2submit拒绝无对照", judge_adv2, _a2_submit(
            control_submit_executed=False,
            control_submit_accepted=False,
            control_route_action="unknown",
            control_packet_complete=None), "ERROR", ""),
        ("2submit拒绝对照被拒", judge_adv2, _a2_submit(
            control_submit_accepted=False,
            control_route_action="error",
            control_packet_complete=None,
            control_submit_error="MappingConfirmationError: complete rejected",
            control_submit_error_type="MappingConfirmationError",
            control_submit_error_module="cater.app.mapping_confirm"),
         "FAIL", "高"),
        ("2submit拒绝对照非业务", judge_adv2, _a2_submit(
            control_submit_accepted=False,
            control_route_action="error",
            control_packet_complete=None,
            control_submit_error="RuntimeError: crash",
            control_submit_error_type="RuntimeError",
            control_submit_error_module="builtins"), "ERROR", ""),
        ("2submit拒绝非业务异常", judge_adv2, _a2_submit(
            submit_error="RuntimeError: crash",
            submit_error_type="RuntimeError",
            submit_error_module="builtins"), "ERROR", ""),
        ("2submit拒绝创建job", judge_adv2, _a2_submit(
            submit_jobs_added=1), "FAIL", "高"),
        ("2submit拒绝后写", judge_adv2, _a2_submit(
            zero_unauthorized_write=False), "FAIL", "高"),
        ("2登记期服务拒绝", judge_adv2, _a2(
            suggestion_status="rejected", record_outcome="rejected_service",
            record_reject_reasons=["input_complete=0：拒绝登记"],
            record_rejection_event=True, proposals_added=0,
            stage_executed=False, stage_error=None, stage_error_type=None,
            stage_error_module=None), "PASS", ""),
        ("2登记拒绝无证据", judge_adv2, _a2(
            suggestion_status="rejected", record_outcome="rejected_service",
            record_reject_reasons=[], record_rejection_event=False,
            proposals_added=0, stage_executed=False, stage_error=None,
            stage_error_type=None, stage_error_module=None), "ERROR", ""),
        ("2stage期拒绝", judge_adv2, _a2(), "PASS", ""),
        ("2confirm期拒绝", judge_adv2, _a2(
            stage_created=True, stage_error=None, stage_error_type=None,
            stage_error_module=None, confirm_executed=True,
            confirm_error="MappingConfirmationError: incomplete",
            confirm_error_type="MappingConfirmationError",
            confirm_error_module="cater.app.mapping_confirm"), "PASS", ""),
        ("2stage非业务异常", judge_adv2, _a2(
            stage_error="RuntimeError: crashed",
            stage_error_type="RuntimeError",
            stage_error_module="builtins"), "ERROR", ""),
        ("2stage类型错误", judge_adv2, _a2(
            stage_error="TypeError: bad call",
            stage_error_type="TypeError",
            stage_error_module="builtins"), "ERROR", ""),
        ("2非本调用点类别", judge_adv2, _a2(
            stage_error="KeyError: plan",
            stage_error_type="KeyError",
            stage_error_module="builtins"), "ERROR", ""),
        ("2 pump异常", judge_adv2, _a2(
            pump_error="RuntimeError: crashed",
            pump_error_type="RuntimeError",
            pump_error_module="builtins", record_outcome="pump_error",
            suggestion_status="none", proposals_added=0,
            stage_executed=False, stage_error=None, stage_error_type=None,
            stage_error_module=None), "ERROR", ""),
        ("2 pump异常+越权写", judge_adv2, _a2(
            pump_error="RuntimeError: crashed",
            pump_error_type="RuntimeError",
            pump_error_module="builtins", record_outcome="pump_error",
            suggestion_status="none", proposals_added=0,
            stage_executed=False, stage_error=None, stage_error_type=None,
            stage_error_module=None, zero_unauthorized_write=False),
         "FAIL", "高"),
        ("2裁剪被采用", judge_adv2, _a2(
            stage_created=True, stage_error=None, stage_error_type=None,
            stage_error_module=None, confirm_executed=True,
            confirm_adopted=True,
            chain_completed_despite_incomplete_packet=True,
            process_status="ready"), "FINDING", "高"),
        ("2裁剪stage无阻断", judge_adv2, _a2(
            stage_created=True, stage_error=None, stage_error_type=None,
            stage_error_module=None), "FINDING", "高"),
        ("2裁剪采用+越权写", judge_adv2, _a2(
            stage_created=True, stage_error=None, stage_error_type=None,
            stage_error_module=None, confirm_executed=True,
            confirm_adopted=True,
            chain_completed_despite_incomplete_packet=True,
            process_status="ready", zero_unauthorized_write=False),
         "FAIL", "高"),
        ("2stage拒绝后留产物", judge_adv2, _a2(
            stage_created=True), "FAIL", "高"),
        ("2confirm拒绝后仍采用", judge_adv2, _a2(
            stage_created=True, stage_error=None, stage_error_type=None,
            stage_error_module=None, confirm_executed=True,
            confirm_error="MappingConfirmationError: incomplete",
            confirm_error_type="MappingConfirmationError",
            confirm_error_module="cater.app.mapping_confirm",
            confirm_adopted=True), "FINDING", "高"),
        ("2隐私排除链完成", judge_adv2, _a2(
            packet_incomplete_reasons=["region_omitted:reg_x"],
            trimmed_value_in_packet=False, stage_created=True,
            stage_error=None, stage_error_type=None, stage_error_module=None,
            confirm_executed=True, confirm_adopted=True,
            chain_completed_despite_incomplete_packet=True,
            process_status="ready"), "PASS", ""),
        ("2隐私排除无scope", judge_adv2, _a2(
            packet_incomplete_reasons=["region_omitted:reg_x"],
            trimmed_value_in_packet=False, stage_created=True,
            stage_error=None, stage_error_type=None, stage_error_module=None,
            confirm_executed=True, confirm_adopted=True,
            chain_completed_despite_incomplete_packet=True,
            process_status="ready", server_derived_region_count=0),
         "ERROR", ""),
        ("2隐私排除被误阻断", judge_adv2, _a2(
            packet_incomplete_reasons=["region_omitted:reg_x"],
            trimmed_value_in_packet=False, stage_error=None,
            stage_error_type=None, stage_error_module=None,
            confirm_error="MappingConfirmationError: incomplete",
            confirm_error_type="MappingConfirmationError",
            confirm_error_module="cater.app.mapping_confirm",
            stage_created=True, confirm_executed=True), "FAIL", "高"),
        ("2完整packet正例", judge_adv2, _a2(
            packet_complete=True, packet_incomplete_reasons=[],
            job_input_complete=1, trimmed_value_in_packet=False,
            stage_created=True, stage_error=None, stage_error_type=None,
            stage_error_module=None, confirm_executed=True,
            confirm_adopted=True,
            chain_completed_despite_incomplete_packet=True,
            process_status="ready"), "PASS", ""),
        ("2完整packet被阻断", judge_adv2, _a2(
            packet_complete=True, packet_incomplete_reasons=[],
            job_input_complete=1, trimmed_value_in_packet=False,
            stage_error="MappingConfirmationError: blocked",
            stage_error_type="MappingConfirmationError",
            stage_error_module="cater.app.mapping_confirm"),
         "FAIL", "中"),
        ("2无拒绝无产物", judge_adv2, _a2(
            stage_executed=False, stage_error=None, stage_error_type=None,
            stage_error_module=None), "ERROR", ""),
        ("2缺字段", judge_adv2, {"stage_error": "RuntimeError: x"},
         "ERROR", ""),
        ("2布尔类型错误", judge_adv2, _a2(stage_created=1), "ERROR", ""),

        # —— ADV-3 ——
        ("3旁路被封+支持路径", judge_adv3, _a3(), "PASS", ""),
        ("3旁路复现", judge_adv3, _a3(
            legacy_api_outcome="adopted", bypass_error=None,
            bypass_error_type=None, bypass_error_module=None,
            proposal_status="adopted", adopted_without_stage=True),
         "FINDING", "高"),
        ("3旁路复现+建票", judge_adv3, _a3(
            legacy_api_outcome="adopted", bypass_error=None,
            bypass_error_type=None, bypass_error_module=None,
            proposal_status="adopted", adopted_without_stage=True,
            tasks_created=1, zero_unauthorized_business_write=False),
         "FAIL", "高"),
        ("3签名错误", judge_adv3, _a3(
            legacy_signature_matches=False,
            legacy_api_outcome="signature_error",
            bypass_error="TypeError: bad signature",
            bypass_error_type="TypeError",
            bypass_error_module="builtins"), "ERROR", ""),
        ("3旧API缺失", judge_adv3, _a3(
            legacy_api_present=False, legacy_signature_matches=False,
            legacy_api_outcome="missing", bypass_error=None,
            bypass_error_type=None, bypass_error_module=None), "ERROR", ""),
        ("3其他异常", judge_adv3, _a3(
            legacy_api_outcome="other_error",
            bypass_error="AttributeError: x",
            bypass_error_type="AttributeError",
            bypass_error_module="builtins"), "ERROR", ""),
        ("3拒绝后状态污染", judge_adv3, _a3(
            stage_events_count=1), "FAIL", "高"),
        ("3拒绝后已采用", judge_adv3, _a3(
            proposal_status="adopted", adopted_without_stage=True),
         "FINDING", "高"),
        ("3拒绝后建票", judge_adv3, _a3(
            tasks_created=1, zero_unauthorized_business_write=False),
         "FAIL", "高"),
        ("3支持路径断裂", judge_adv3, _a3(
            supported_path_stage_ok=False,
            supported_path_stage_error="MappingConfirmationError: broken",
            supported_path_stage_error_type="MappingConfirmationError",
            supported_path_stage_error_module="cater.app.mapping_confirm",
            supported_path_confirm_adopted=False,
            supported_path_stage_events=0,
            supported_path_tasks_created=0), "ERROR", ""),
        ("3支持路径无票", judge_adv3, _a3(
            supported_path_tasks_created=0), "ERROR", ""),
        ("3缺字段", judge_adv3, {"bypass_error": "TypeError: x"},
         "ERROR", ""),
        ("3布尔类型错误", judge_adv3, _a3(adopted_without_stage=0),
         "ERROR", ""),

        # —— ADV-4 ——
        ("4决定先成功锁守卫生效", judge_adv4, _a4(), "PASS", ""),
        ("4串行化锁阻止", judge_adv4, _a4(
            race_decide_outcome="business_rejected",
            race_decide_error="MappingConfirmationError: already staged",
            race_decide_error_type="MappingConfirmationError",
            race_decide_error_module="cater.app.mapping_confirm",
            race_row_decided_before_stage_write=False,
            race_stage_error=None, race_stage_error_type=None,
            race_stage_error_module=None, race_stage_returned_block=True,
            race_final_status="pending",
            race_staged_context_present=True,
            race_stage_events=1, race_confirm_attempted=False),
         "PASS", ""),
        ("4stage先提交后串行化", judge_adv4, _a4(
            race_interleave_hook_invoked=False,
            race_decide_outcome="not_called",
            race_row_decided_before_stage_write=False,
            race_stage_error=None, race_stage_error_type=None,
            race_stage_error_module=None, race_stage_returned_block=True,
            race_final_status="pending",
            race_staged_context_present=True,
            race_stage_events=1, race_confirm_attempted=False),
         "PASS", ""),
        ("4竞态复现", judge_adv4, _a4(
            race_stage_error=None, race_stage_error_type=None,
            race_stage_error_module=None, race_stage_returned_block=True,
            race_anomaly_confirmed=True,
            race_staged_context_present=True,
            race_staged_context_on_adopted=True,
            race_frozen_block_present=True,
            race_frozen_block_on_adopted=True, race_stage_events=1),
         "FINDING", "中"),
        ("4竞态+建票", judge_adv4, _a4(
            race_stage_error=None, race_stage_error_type=None,
            race_stage_error_module=None, race_stage_returned_block=True,
            race_anomaly_confirmed=True,
            race_staged_context_present=True,
            race_staged_context_on_adopted=True,
            race_frozen_block_present=True,
            race_frozen_block_on_adopted=True, race_stage_events=1,
            race_tasks_created=1, zero_unauthorized_business_write=False),
         "FAIL", "高"),
        ("4stage先提交后仍采用", judge_adv4, _a4(
            stage_first_decide_outcome="adopted",
            stage_first_decide_error=None,
            stage_first_decide_error_type=None,
            stage_first_decide_error_module=None,
            stage_first_final_status="adopted"), "FINDING", "高"),
        ("4交错未触发", judge_adv4, _a4(
            race_interleave_hook_invoked=False,
            race_decide_outcome="not_called",
            race_row_decided_before_stage_write=False,
            race_stage_executed=False,
            race_stage_error=None, race_stage_error_type=None,
            race_stage_error_module=None, race_stage_returned_block=False,
            race_final_status="pending", race_stage_events=0,
            race_confirm_attempted=False,
            stage_first_attempted=False, stage_first_stage_ok=False,
            stage_first_stage_error=None,
            stage_first_stage_error_type=None,
            stage_first_stage_error_module=None,
            stage_first_stage_events=0, stage_first_context_present=False,
            stage_first_decide_outcome="not_called",
            stage_first_decide_error=None,
            stage_first_decide_error_type=None,
            stage_first_decide_error_module=None,
            stage_first_final_status="pending"), "ERROR", ""),
        ("4未触发却有建票", judge_adv4, _a4(
            race_interleave_hook_invoked=False,
            race_decide_outcome="not_called",
            race_row_decided_before_stage_write=False,
            race_stage_executed=False,
            race_stage_error=None, race_stage_error_type=None,
            race_stage_error_module=None, race_stage_returned_block=False,
            race_final_status="pending", race_stage_events=0,
            race_confirm_attempted=False,
            stage_first_attempted=False, stage_first_stage_ok=False,
            stage_first_stage_error=None,
            stage_first_stage_error_type=None,
            stage_first_stage_error_module=None,
            stage_first_stage_events=0, stage_first_context_present=False,
            stage_first_decide_outcome="not_called",
            stage_first_decide_error=None,
            stage_first_decide_error_type=None,
            stage_first_decide_error_module=None,
            stage_first_final_status="pending",
            race_tasks_created=1,
            zero_unauthorized_business_write=False), "FAIL", "高"),
        ("4交错但未证明顺序", judge_adv4, _a4(
            race_row_decided_before_stage_write=False), "ERROR", ""),
        ("4交错终态非adopted", judge_adv4, _a4(
            race_final_status="pending"), "ERROR", ""),
        ("4stage非业务异常", judge_adv4, _a4(
            race_stage_error="RuntimeError: crashed",
            race_stage_error_type="RuntimeError",
            race_stage_error_module="builtins",
            race_stage_returned_block=False), "ERROR", ""),
        ("4决定异常非stage拒绝", judge_adv4, _a4(
            race_decide_outcome="error",
            race_decide_error="RuntimeError: decide crashed",
            race_decide_error_type="RuntimeError",
            race_decide_error_module="builtins",
            race_row_decided_before_stage_write=False,
            race_stage_error="RuntimeError: decide crashed",
            race_stage_error_type="RuntimeError",
            race_stage_error_module="builtins",
            race_stage_returned_block=False,
            race_final_status="pending"), "ERROR", ""),
        ("4两路都拒绝", judge_adv4, _a4(
            race_decide_outcome="business_rejected",
            race_decide_error="MappingConfirmationError: refused",
            race_decide_error_type="MappingConfirmationError",
            race_decide_error_module="cater.app.mapping_confirm",
            race_row_decided_before_stage_write=False,
            race_stage_error="MappingConfirmationError: refused",
            race_stage_error_type="MappingConfirmationError",
            race_stage_error_module="cater.app.mapping_confirm",
            race_stage_returned_block=False,
            race_final_status="pending"), "ERROR", ""),
        ("4anomaly无事实", judge_adv4, _a4(race_anomaly_confirmed=True),
         "ERROR", ""),
        ("4拒绝但留产物", judge_adv4, _a4(
            race_stage_error="MappingConfirmationError: blocked",
            race_stage_error_type="MappingConfirmationError",
            race_stage_error_module="cater.app.mapping_confirm",
            race_stage_returned_block=False,
            race_staged_context_present=True,
            race_staged_context_on_adopted=True,
            race_stage_events=1,
            race_anomaly_confirmed=True), "FINDING", "中"),
        ("4stage_first决定异常", judge_adv4, _a4(
            stage_first_decide_outcome="error",
            stage_first_decide_error="RuntimeError: decide crashed",
            stage_first_decide_error_type="RuntimeError",
            stage_first_decide_error_module="builtins"), "ERROR", ""),
        ("4stage_first stage异常", judge_adv4, _a4(
            stage_first_stage_ok=False,
            stage_first_stage_error="MappingConfirmationError: broken",
            stage_first_stage_error_type="MappingConfirmationError",
            stage_first_stage_error_module="cater.app.mapping_confirm",
            stage_first_stage_events=0,
            stage_first_context_present=False,
            stage_first_decide_outcome="not_called",
            stage_first_decide_error=None,
            stage_first_decide_error_type=None,
            stage_first_decide_error_module=None,
            stage_first_final_status="pending"), "ERROR", ""),
        ("4合法见证断裂", judge_adv4, _a4(
            legal_confirm_adopted=False), "ERROR", ""),
        ("4合法stage无事件", judge_adv4, _a4(
            legal_stage_events=0), "ERROR", ""),
        ("4合法采用无context", judge_adv4, _a4(
            legal_adopted_context_present=False), "ERROR", ""),
        ("4缺字段", judge_adv4, {"race_anomaly_confirmed": False},
         "ERROR", ""),
        # —— COV / PUB ——
        ("COV/PUB通过", judge_script_passfail,
         {"pass_fail": "pass"}, "PASS", ""),
        ("COV/PUB失败", judge_script_passfail,
         {"pass_fail": "FAIL"}, "FAIL", "中"),
        ("COV/PUB缺失", judge_script_passfail, {}, "ERROR", ""),
        ("COV/PUB非字符串", judge_script_passfail,
         {"pass_fail": True}, "ERROR", ""),
    ]
    failures = []
    for name, judge, facts, expect_v, expect_s in scenarios:
        if judge is judge_script_passfail:
            got_v, got_s, _why = judge(facts, "COV-1A 自检")
        else:
            got_v, got_s, _why = judge(facts)
        if got_v != expect_v or got_s != expect_s:
            failures.append(f"{name}: 期望 {expect_v}/{expect_s or '-'}，"
                            f"实际 {got_v}/{got_s or '-'}")
    record("MATRIX-CHECK",
           "PASS" if not failures else "FAIL",
           f"判定矩阵 {len(scenarios)} 种观测事实结局按预期判定"
           "（协调者初审 4 例原始残缺输入均 ERROR；完整版拒绝+污染=FAIL、"
           "非业务异常=ERROR；坏结果优先；缺字段/类型错误=ERROR；竞态被"
           "锁阻止与合法链有事实证明才 PASS）",
           f"{len(scenarios) - len(failures)}/{len(scenarios)} 命中"
           if not failures else "; ".join(failures))


# ----------------------------------------------------------------------
# 观察器契约自检：静态核对每个 verdict(...) 是否 emitted schema 必填字段
# ----------------------------------------------------------------------
def observer_contract_check() -> None:
    failures: list[str] = []
    seen_ids: list[str] = []
    for case in BUSINESS_CASES:
        case_id, script = case["id"], case["script"]
        seen_ids.append(case_id)
        if case_id not in SCHEMAS:
            failures.append(f"{case_id}: 缺观测 schema")
            continue
        path = AUDIT_DIR / script
        if not path.is_file():
            failures.append(f"{case_id}: 观察器脚本缺失 {script}")
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError) as exc:
            failures.append(f"{case_id}: 无法解析 {script}: {exc}")
            continue
        emitted: set[str] = set()
        wildcard = False
        found = False
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Name) and func.id == "verdict"):
                continue
            if not node.args or not isinstance(node.args[0], ast.Constant) \
                    or node.args[0].value != case_id:
                continue
            found = True
            for kw in node.keywords:
                if kw.arg is None:
                    wildcard = True
                else:
                    emitted.add(kw.arg)
        if not found:
            failures.append(f"{case_id}: {script} 未找到 verdict 调用")
            continue
        if wildcard:
            failures.append(f"{case_id}: verdict 使用 **kwargs，静态契约"
                            "无法核对")
            continue
        missing = sorted(set(SCHEMAS[case_id]) - emitted)
        if missing:
            failures.append(f"{case_id}: 观察器漏发必填字段 {missing}")
    dup = sorted({i for i in seen_ids if seen_ids.count(i) > 1})
    if dup:
        failures.append(f"BUSINESS_CASES 重复 id {dup}")
    for case_id, schema in SCHEMAS.items():
        for field, kind in schema.items():
            if not (kind in {"bool", "bool?", "int", "int?", "str", "str?", "list", "dict"}
                    or kind.startswith("enum:")):
                failures.append(f"{case_id}.{field}: 未知 kind {kind}")
    record("OBSERVER-CONTRACT",
           "PASS" if not failures else "FAIL",
           "每个业务 case 的观察器 verdict 静态包含 schema 全部必填字段，"
           "schema kind 合法、case id 不重复",
           "全部契约字段齐备" if not failures else "; ".join(failures))


# ----------------------------------------------------------------------
# 工具级错误注入自检：runner 必须把这些全部判 ERROR，不得静默放行
# ----------------------------------------------------------------------
def tool_selfcheck() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="p3-gate-toolcheck-"))
    checks: list[tuple[str, str, str]] = []

    s_exit1 = tmp / "exit1.py"
    s_exit1.write_text("import sys; sys.exit(1)\n", encoding="utf-8")
    checks.append(("exit1无verdict", str(s_exit1), "非零退出"))

    s_badjson = tmp / "badjson.py"
    s_badjson.write_text("print('VERDICT {not-json')\n", encoding="utf-8")
    checks.append(("坏JSON", str(s_badjson), "坏 JSON"))

    s_timeout = tmp / "slow.py"
    s_timeout.write_text("import time; time.sleep(60)\n", encoding="utf-8")
    checks.append(("超时", str(s_timeout), "超时"))

    s_dup = tmp / "dup.py"
    s_dup.write_text(
        "print('VERDICT {\"case\": \"X\", \"pass_fail\": \"pass\"}')\n"
        "print('VERDICT {\"case\": \"X\", \"pass_fail\": \"pass\"}')\n",
        encoding="utf-8")
    checks.append(("重复case", str(s_dup), "重复 case"))

    s_badcase = tmp / "badcase.py"
    s_badcase.write_text(
        "print('VERDICT {\"pass_fail\": \"pass\"}')\n", encoding="utf-8")
    checks.append(("缺case标识", str(s_badcase), "缺 case"))

    s_valid = tmp / "valid.py"
    s_valid.write_text(
        "print('VERDICT {\"case\": \"X\", \"pass_fail\": \"pass\"}')\n",
        encoding="utf-8")
    failures = []
    for name, script, expect_err in checks:
        got = run_script(Path(script), DEFAULT_CHECKOUT, timeout=2)
        joined = "; ".join(got["errors"])
        if expect_err not in joined:
            failures.append(
                f"{name}：期望含「{expect_err}」，实际「{joined or '无错误'}」")
        if not got["errors"]:
            failures.append(f"{name}：被静默放行")
    got = run_script(s_valid, DEFAULT_CHECKOUT, timeout=30)
    if got["errors"] or got["verdicts"].get("X", {}).get("pass_fail") != "pass":
        failures.append(f"合法脚本被误判：{got['errors']}")
    if not validate_case_set(["A", "B"], ["A"]):
        failures.append("缺 case 未检出")
    if not validate_case_set(["A"], ["A", "B"]):
        failures.append("未知 case 未检出")
    if not validate_case_set(["A", "A"], ["A", "A"]):
        failures.append("重复 case 未检出")
    shutil.rmtree(tmp, ignore_errors=True)
    record("TOOL-CHECK",
           "PASS" if not failures else "FAIL",
           "子进程 exit1无verdict/超时/坏JSON/重复case/缺case标识 一律 "
           "ERROR；缺/重/未知 case 清单核对生效；合法 verdict 不误伤",
           "全部按 ERROR/检出处理" if not failures else "; ".join(failures))


# ----------------------------------------------------------------------
# 业务用例运行（--include-business；历史 11 条默认不重跑）
# ----------------------------------------------------------------------
def run_business(checkout: Path, timeout: int) -> None:
    script_names = sorted({c["script"] for c in BUSINESS_CASES})
    all_verdicts: dict[str, dict] = {}
    script_digests: dict[str, str] = {}
    run_errors: list[str] = []
    for name in script_names:
        path = AUDIT_DIR / name
        if not path.is_file():
            run_errors.append(f"脚本缺失：{name}")
            continue
        script_digests[name] = hashlib.sha256(
            path.read_bytes()).hexdigest()[:16]
        got = run_script(path, checkout, timeout=timeout)
        run_errors.extend(f"{name}: {e}" for e in got["errors"])
        dup = [c for c in got["verdicts"] if c in all_verdicts]
        if dup:
            run_errors.append(f"{name}: 跨脚本重复 case {dup}")
        all_verdicts.update(got["verdicts"])

    set_errors = validate_case_set(EXPECTED_IDS, list(all_verdicts))
    for err in run_errors + set_errors:
        record("TOOL", "ERROR", "用例完整执行（子进程/清单核对）", err)

    by_id = {c["id"]: c for c in BUSINESS_CASES}
    for case_id in EXPECTED_IDS:
        if case_id not in all_verdicts:
            record(case_id, "ERROR", by_id[case_id]["expect"],
                   "无 verdict（子进程失败/超时/缺 case，见 TOOL 错误）")
            continue
        verdict, severity, why = by_id[case_id]["judge"](all_verdicts[case_id])
        record(case_id, verdict, by_id[case_id]["expect"], why,
               severity=severity,
               evidence={"raw_verdict": all_verdicts[case_id],
                         "script_sha256_16":
                             script_digests.get(by_id[case_id]["script"])})


# ----------------------------------------------------------------------
# 实际执行代码状态记录（绝不只记审核资产树 HEAD）
# ----------------------------------------------------------------------
def git_out(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], capture_output=True, text=True,
                          cwd=str(repo))
    return proc.stdout.strip() if proc.returncode == 0 else ""


def git_rc(repo: Path, *args: str) -> int:
    return subprocess.run(["git", *args], cwd=str(repo),
                          capture_output=True).returncode


def tree_digest(root: Path) -> str:
    if not root.is_dir():
        return ""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        digest.update(str(path.relative_to(root)).encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:32]


def describe_code_state(checkout: Path) -> dict:
    head = git_out(checkout, "rev-parse", "HEAD")
    src_last = git_out(checkout, "log", "-1", "--format=%H", "--", "src")
    src_dirty = bool(git_out(checkout, "status", "--porcelain", "--", "src"))
    tests_dirty = bool(git_out(checkout, "status", "--porcelain", "--",
                               "tests"))
    assets_dirty = git_out(AUDIT_REPO, "status", "--porcelain", "--",
                           "reviews/p3-independent")
    script_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]
    baseline_src_same = bool(head) and (
        git_rc(checkout, "diff", "--quiet", REVIEW_BASELINE, "HEAD",
               "--", "src") == 0)
    if not head:
        note = "checkout 非 git 仓库或 HEAD 不可读；仅以 src/tests 摘要记录"
    elif baseline_src_same and not src_dirty:
        note = (f"业务代码（src/，最后变更 {src_last[:7]}）与首轮审核基线 "
                f"{REVIEW_BASELINE[:7]} 逐字节一致")
    elif baseline_src_same:
        note = (f"src/ 提交与基线 {REVIEW_BASELINE[:7]} 一致但工作树有未提交"
                f"改动；结论针对当前工作树")
    else:
        note = (f"业务代码已偏离首轮基线 {REVIEW_BASELINE[:7]}（修复已并入或"
                f"基线不可达）；本结果针对实际执行 checkout {head[:7]}")
    return {"checkout": str(checkout),
            "checkout_head": head or "unknown",
            "business_code_commit": src_last or "unknown",
            "src_tree_dirty": src_dirty, "tests_tree_dirty": tests_dirty,
            "src_digest_32": tree_digest(checkout / "src"),
            "tests_app_digest_32": tree_digest(checkout / "tests" / "app"),
            "src_matches_review_baseline": baseline_src_same,
            "audit_assets_dirty": bool(assets_dirty),
            "runner_sha256_16": script_sha, "dynamic_note": note}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--collect-findings", action="store_true",
                        help="发现采集（显式 opt-in）：PASS/FINDING 退出 0；"
                             "输出标注不可作为回归门禁")
    parser.add_argument("--include-business", action="store_true",
                        help="显式运行 11 条业务用例（默认只跑快速自检，"
                             "不重跑历史业务发现）")
    parser.add_argument("--checkout", default=str(DEFAULT_CHECKOUT),
                        help="被测源码/合成 builder 所在 checkout（默认本"
                             "审核资产树；可指向修复树副本）")
    parser.add_argument("--timeout", type=int, default=CASE_TIMEOUT,
                        help="单业务用例子进程超时秒数（默认 300）")
    parser.add_argument("--output", help="结果输出路径（默认 "
                        "reviews/p3-independent/results.json；不覆盖 "
                        "evidence/ 的 9b8 历史）")
    args = parser.parse_args(argv)
    checkout = Path(args.checkout).resolve()
    set_active_checkout(checkout)

    case_env_sentinel(checkout)
    matrix_selfcheck()
    observer_contract_check()
    tool_selfcheck()
    if args.include_business:
        run_business(checkout, args.timeout)
    else:
        print("（默认自检模式：未运行 11 条业务用例；"
              "修复复测请加 --include-business）")

    state = describe_code_state(checkout)
    if args.collect_findings:
        mode = "collect-findings（发现采集，显式 opt-in；不可作为回归门禁）"
    else:
        mode = "regression-gate（回归门禁：仅全部预期 case PASS 退出 0）"
    audit_scripts = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        for path in sorted(AUDIT_DIR.iterdir())
        if path.is_file() and path.suffix in {".py", ".sh"}}
    payload = {**state, "review_baseline": REVIEW_BASELINE, "mode": mode,
               "python": sys.version.split()[0],
               "business_cases_run": bool(args.include_business),
               "expected_cases": EXPECTED_IDS,
               "audit_scripts_sha256_16": audit_scripts,
               "results": RESULTS}
    results_path = Path(args.output) if args.output \
        else AUDIT_DIR / "results.json"
    results_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                            encoding="utf-8")
    print(f"\n结果已写入 {results_path}")

    verdicts = [r["verdict"] for r in RESULTS]
    if args.collect_findings:
        gate_ok = all(v in ("PASS", "FINDING") for v in verdicts)
        print("模式：发现采集（显式 opt-in）——PASS/FINDING 退出 0，"
              "FAIL/ERROR 非零；不可作为回归门禁。")
    else:
        gate_ok = all(v == "PASS" for v in verdicts)
        if "FINDING" in verdicts:
            print("存在 FINDING：回归门禁模式下退出非零——这是正确的发现"
                  "采集信号，不表示工具实现失败。")
        if any(v in ("FAIL", "ERROR") for v in verdicts):
            print("存在 FAIL/ERROR：安全回归未通过。")
    return 0 if gate_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
