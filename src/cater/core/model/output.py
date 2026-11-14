"""模型输出严格校验与秘密扫描（plan/ai-integration 阶段 P3.3/P3.4，
contracts.md §5）。

- ``document_understanding`` 输出必须复用 P1 :func:`parse_proposal` 严格
  schema（审批伪造键/未知操作/任意表达式在此拒绝）；服务端随后**换发
  服务端提案 ID**（模型不能自设最终 ID），再进验证器；
- ``issue_explanation`` / ``semantic_review`` 输出走各自的严格 JSON
  schema；任何层级出现审批键/工具请求（tool_calls/tools/shell/sql/
  路径）即整体拒绝——不清洗未知字段、不补默认引用把坏输出修成通过；
- 证据闭包校验：输出引用的 evidence/region/source ID 必须全部来自
  给定的最小化 packet 闭包（假引用即拒绝）；
- 秘密扫描只是补充防线：输入/输出/异常文本统一过 :func:`redact_secrets`
  合成哨兵模式，命中即替换并计数；脱敏破坏必要证据由调用方标
  incomplete，不谎称闭包完整。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any, Optional

from cater.core.mapping import parse_proposal, ProposalSchemaError

MAX_OUTPUT_DEPTH = 24
MAX_OUTPUT_KEYS = 400
MAX_OUTPUT_ITEMS = 2000
MAX_OUTPUT_CHARS = 200_000
MAX_TEXT = 5_000

# 审批/越权工具键：出现在模型输出任何层级即整体拒绝。
_FORBIDDEN_OUTPUT_KEYS = FORBIDDEN_KEYS = (
    "approved", "ready", "actor", "reviewer", "ignore_blocking",
    "final_output", "value_override", "review", "tool_calls", "tools",
    "shell", "sql", "execute", "file_path", "path", "env", "credentials",
)


class ModelOutputError(ValueError):
    """模型输出非法（严格 schema/闭包/越权）；作业层即拒绝不重试。"""

    def __init__(self, reasons: list):
        self.reasons = list(reasons)
        super().__init__("; ".join(reasons))


# ----------------------------------------------------------------------
# 有界结构遍历（JSON 深度/键数/列表数/字符数上限，防恶意大输出）
# ----------------------------------------------------------------------

def _bounded_walk(node: Any, *, depth: int, stats: dict, errors: list,
                  path: str) -> None:
    stats["nodes"] += 1
    if stats["nodes"] > MAX_OUTPUT_ITEMS:
        errors.append(f"输出节点数超上限 {MAX_OUTPUT_ITEMS}")
        return
    if depth > MAX_OUTPUT_DEPTH:
        errors.append(f"输出 JSON 深度超上限 {MAX_OUTPUT_DEPTH}（{path}）")
        return
    if isinstance(node, dict):
        stats["keys"] += len(node)
        if stats["keys"] > MAX_OUTPUT_KEYS:
            errors.append(f"输出字段总数超上限 {MAX_OUTPUT_KEYS}")
            return
        for key, value in node.items():
            if stats["nodes"] > MAX_OUTPUT_ITEMS:
                errors.append(f"输出节点数超上限 {MAX_OUTPUT_ITEMS}")
                return
            if not isinstance(key, str):
                errors.append(f"输出键必须字符串（{path}）")
                continue
            if key in _FORBIDDEN_OUTPUT_KEYS:
                errors.append(
                    f"输出含禁止字段 {key!r}（{path}：审批/工具/路径键"
                    "绝不接受，也不清洗后放行）")
            _bounded_walk(value, depth=depth + 1, stats=stats,
                          errors=errors, path=f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            if stats["nodes"] > MAX_OUTPUT_ITEMS:
                errors.append(f"输出节点数超上限 {MAX_OUTPUT_ITEMS}")
                return
            _bounded_walk(value, depth=depth + 1, stats=stats,
                          errors=errors, path=f"{path}[{index}]")
    elif isinstance(node, str):
        stats["chars"] += len(node)
        if len(node) > MAX_TEXT:
            errors.append(f"输出字符串超上限 {MAX_TEXT} 字符（{path}）")
        if stats["chars"] > MAX_OUTPUT_CHARS:
            errors.append(f"输出总字符数超上限 {MAX_OUTPUT_CHARS}")
    elif isinstance(node, bool) or node is None:
        return
    elif isinstance(node, int):
        # 超大整数在 JSON 解析/字符串化时可能耗尽预算：结构上拒绝，
        # 绝不展开其十进制表示。
        if node.bit_length() > 4096:
            errors.append(f"输出整数超出有界范围（{path}）")
    elif isinstance(node, float):
        if not math.isfinite(node):
            errors.append(f"输出数值必须是有限数（{path}）")
    else:
        # 未知类型（对象/bytes/自定义类）绝不 str()/repr() 展开：
        # 有界防线必须先于任何序列化/脱敏/摘要。
        errors.append(
            f"输出含不支持的类型 {type(node).__name__}（{path}）")


def check_output_bounds(payload: Any) -> list:
    errors: list = []
    _bounded_walk(payload, depth=1, stats={"nodes": 0, "keys": 0, "chars": 0},
                  errors=errors, path="$")
    return errors


# ----------------------------------------------------------------------
# 有界摘要：越界/未知结构绝不做完整 str/repr/json.dumps 再截断
# ----------------------------------------------------------------------

_PREVIEW_MAX_DEPTH = 8
_PREVIEW_MAX_NODES = 128
_PREVIEW_MAX_CHILDREN = 32
_PREVIEW_MAX_TEXT = 200
_PREVIEW_MAX_KEY = 80


def bounded_payload_summary(payload: Any, *,
                            preview_limit: int = 500) -> dict:
    """生成固定有界的结构摘要（不冒称完整响应哈希）。

    - 只遍历预算内节点/深度/子项；遇到未知类型只记录类型名，
      绝不调用 ``str()``/``repr()``/``json.dumps`` 展开原对象；
    - ``preview`` 至多 ``preview_limit`` 字符，``preview_digest`` 是
      **该预览文本**的 sha256（``digest_scope=bounded_preview_v1``），
      不是完整 payload 的哈希——命名如实，不得被当作完整响应摘要。
    """
    limit = max(64, int(preview_limit))
    parts: list[str] = []
    state = {"size": 0, "truncated": False, "nodes": 0}

    def add(text: str) -> None:
        if state["truncated"]:
            return
        remaining = limit - state["size"]
        if len(text) > remaining:
            parts.append(text[:remaining])
            state["size"] += remaining
            state["truncated"] = True
            return
        parts.append(text)
        state["size"] += len(text)

    def _key_text(key: Any) -> str:
        if not isinstance(key, str):
            state["truncated"] = True
            return '"<non-string-key>"'
        if len(key) > _PREVIEW_MAX_KEY:
            state["truncated"] = True
        return json.dumps(key[:_PREVIEW_MAX_KEY], ensure_ascii=False)

    def visit(node: Any, depth: int) -> None:
        if state["truncated"]:
            return
        state["nodes"] += 1
        if state["nodes"] > _PREVIEW_MAX_NODES \
                or depth > _PREVIEW_MAX_DEPTH:
            state["truncated"] = True
            return
        if isinstance(node, dict):
            add("{")
            for position, (key, value) in enumerate(node.items()):
                if state["truncated"]:
                    break
                if position >= _PREVIEW_MAX_CHILDREN:
                    state["truncated"] = True
                    break
                if position:
                    add(",")
                add(_key_text(key))
                add(":")
                visit(value, depth + 1)
            if not state["truncated"]:
                add("}")
        elif isinstance(node, list):
            add("[")
            for position, value in enumerate(node):
                if state["truncated"]:
                    break
                if position >= _PREVIEW_MAX_CHILDREN:
                    state["truncated"] = True
                    break
                if position:
                    add(",")
                visit(value, depth + 1)
            if not state["truncated"]:
                add("]")
        elif isinstance(node, str):
            snippet = node[:_PREVIEW_MAX_TEXT]
            if len(node) > _PREVIEW_MAX_TEXT:
                state["truncated"] = True
            add(json.dumps(snippet, ensure_ascii=False))
        elif isinstance(node, bool):
            add("true" if node else "false")
        elif node is None:
            add("null")
        elif isinstance(node, int):
            if node.bit_length() > 256:
                state["truncated"] = True
                add('"<large-int>"')
            else:
                add(str(node))
        elif isinstance(node, float):
            if math.isfinite(node):
                add(format(node, ".17g"))
            else:
                state["truncated"] = True
                add('"<non-finite>"')
        else:
            state["truncated"] = True
            add('"<unsupported:' + type(node).__name__ + '>"')

    visit(payload, 1)
    preview = "".join(parts)
    return {
        "bounded": True,
        "kind": type(payload).__name__,
        "preview": preview,
        "preview_truncated": bool(state["truncated"]),
        "preview_digest": hashlib.sha256(
            preview.encode("utf-8")).hexdigest(),
        "digest_scope": "bounded_preview_v1",
        "nodes_visited": min(state["nodes"], _PREVIEW_MAX_NODES),
    }


# ----------------------------------------------------------------------
# 角色严格输出校验
# ----------------------------------------------------------------------

def validate_model_output(role: str, payload: Any, *,
                          server_proposal_id: Optional[str] = None) -> dict:
    """校验 provider 输出并返回规范化 dict；任何不符即 ModelOutputError。

    ``server_proposal_id``：document_understanding 必给（服务端换发 ID，
    模型自设 ID 一律替换）；其余角色忽略。
    """
    if not isinstance(payload, dict):
        raise ModelOutputError(["模型输出必须是 JSON 对象"])
    errors = check_output_bounds(payload)
    if errors:
        raise ModelOutputError(errors[:10])

    if role == "document_understanding":
        if server_proposal_id is None:
            raise ModelOutputError(
                ["服务端必须提供换发的提案 ID 才能完成输出校验"])
        try:
            parsed = parse_proposal(payload)
        except ProposalSchemaError as exc:
            raise ModelOutputError(
                [f"提案 schema 非法：{reason}" for reason in exc.reasons[:8]])
        # 服务端拥有提案 ID：换发后摘要/冻结块/审计全部绑定服务端 ID。
        parsed.proposal_id = server_proposal_id
        return {"kind": "proposal", "proposal": parsed.to_dict()}

    if role == "issue_explanation":
        return _validate_explanations(payload)

    if role == "semantic_review":
        result = _validate_explanations(payload, reviews=True)
        result["bypass"] = True
        return result

    raise ModelOutputError([f"未知模型角色：{role!r}"])


_EXPLANATION_KEYS = {"issue_code", "record_key", "field", "explanation",
                     "evidence_refs", "suggested_action"}
_REVIEW_KEYS = {"region", "observation", "question", "evidence_refs"}


def _validate_explanations(payload: dict, *, reviews: bool = False) -> dict:
    kind = "reviews" if reviews else "explanations"
    allowed = _REVIEW_KEYS if reviews else _EXPLANATION_KEYS
    top_allowed = {"schema_version", kind}
    extra = set(payload) - top_allowed
    if extra:
        raise ModelOutputError(
            [f"{kind} 输出含未知字段 {sorted(extra)}（不清洗、不忽略）"])
    if payload.get("schema_version") != 1:
        raise ModelOutputError(
            [f"{kind} 输出 schema_version 必须是 1"])
    items = payload.get(kind)
    if not isinstance(items, list) or not items or len(items) > 200:
        raise ModelOutputError(
            [f"{kind} 必须是非空数组且不超过 200 条"])
    normalized: list[dict] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ModelOutputError([f"{kind}[{index}] 必须是对象"])
        bad = set(item) - allowed
        if bad:
            raise ModelOutputError(
                [f"{kind}[{index}] 含未知/禁止字段 {sorted(bad)}"])
        entry: dict = {}
        if reviews:
            entry["region"] = _req_str(item, "region", index, kind)
            entry["observation"] = _req_str(item, "observation", index,
                                            kind, max_len=2000)
            if item.get("question") is not None:
                entry["question"] = _req_str(item, "question", index,
                                               kind, max_len=1000)
        else:
            entry["issue_code"] = _req_str(item, "issue_code", index, kind,
                                           max_len=120)
            if item.get("record_key") is not None:
                entry["record_key"] = _req_str(item, "record_key", index,
                                               kind, max_len=200)
            if item.get("field") is not None:
                entry["field"] = _req_str(item, "field", index, kind,
                                          max_len=120)
            entry["explanation"] = _req_str(item, "explanation", index,
                                            kind, max_len=2000)
            if item.get("suggested_action") is not None:
                entry["suggested_action"] = _req_str(item, "suggested_action",
                                                     index, kind,
                                                     max_len=1000)
        refs = item.get("evidence_refs") or []
        if not isinstance(refs, list) or any(not isinstance(r, str)
                                             or not r.startswith(("ev_", "reg_"))
                                             for r in refs):
            raise ModelOutputError(
                [f"{kind}[{index}].evidence_refs 必须是 ev_/reg_ 引用数组"])
        entry["evidence_refs"] = list(refs)
        normalized.append(entry)
    return {"kind": kind, kind: normalized, "bypass": False}


def _req_str(item: dict, key: str, index: int, what: str,
             max_len: int = 500) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        raise ModelOutputError(
            [f"{what}[{index}].{key} 必须是 1..{max_len} 字符的非空字符串"])
    return value


# ----------------------------------------------------------------------
# 证据闭包校验（假引用拒绝）
# ----------------------------------------------------------------------

def check_evidence_closure(payload: dict, *, evidence_ids: set,
                           region_ids: set, source_ids: set) -> list:
    """返回越出闭包的引用列表（空=闭包完整）。"""
    missing: list = []

    def _collect(refs: list, what: str) -> None:
        for ref in refs or []:
            if isinstance(ref, str):
                if ref.startswith("ev_") and ref not in evidence_ids:
                    missing.append(f"{what}: evidence {ref}")
                elif ref.startswith("reg_") and ref not in region_ids:
                    missing.append(f"{what}: region {ref}")
                elif ref.startswith("src_") and ref not in source_ids:
                    missing.append(f"{what}: source {ref}")

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "evidence_refs" and isinstance(value, list):
                    _collect(value, "evidence_refs")
                elif key in ("region_refs",) and isinstance(value, list):
                    _collect(value, "region_refs")
                else:
                    _walk(value)
        elif isinstance(node, list):
            for value in node:
                _walk(value)
        elif isinstance(node, str) and (
                node.startswith("ev_") or node.startswith("reg_")
                or node.startswith("src_")):
            # 统一闭包：link/exclusion/内联结构里任何位置出现的受控 ID
            # 引用都按同一闭包复核（独立审核 COV-2B 不对称消除——
            # record 期之外的 complete 期同样拦截，双防线一致）。
            _collect([node], "inline_ref")

    _walk(payload)
    scope = payload.get("candidate_scope") if isinstance(payload, dict) else None
    if isinstance(scope, dict):
        _collect(list(scope.get("source_ids") or []), "candidate_scope")
    return missing


# ----------------------------------------------------------------------
# 秘密扫描（合成哨兵模式；只是补充，不替代输入 allowlist 与能力隔离）
# ----------------------------------------------------------------------

_SECRET_PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("api_token", re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}\b")),
    ("credential_assignment",
     re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?key)"
                r"\b\s*[=:]\s*[^\s,;]{6,}")),
]


def redact_secrets(text: str) -> tuple[str, int]:
    """替换文本中的哨兵秘密；返回 (脱敏文本, 命中数)。"""
    hits = 0
    out = text
    for _name, pattern in _SECRET_PATTERNS:
        out, n = pattern.subn(lambda _m: "[REDACTED]", out)
        hits += n
    return out, hits


def redact_tree(node: Any) -> tuple[Any, int]:
    """递归脱敏 JSON 树中的字符串值（异常/输出/审计统一入口）。"""
    total = 0
    if isinstance(node, str):
        return redact_secrets(node)
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            new_value, n = redact_tree(value)
            out[key] = new_value
            total += n
        return out, total
    if isinstance(node, list):
        out = []
        for value in node:
            new_value, n = redact_tree(value)
            out.append(new_value)
            total += n
        return out, total
    return node, 0
