"""证据最小化 packet（plan/ai-integration 阶段 P3.3，contracts.md §5）。

先按**系统授权范围**（可信调用方给出的 source/region 允许集）裁剪证据，
再交给 provider——绝不把整份含多票文件/正文先给模型再事后查 scope：

- :func:`minimize_bundle` 只保留授权 source/region 内的单元格；闭包/索引
  不足显式 ``complete=False`` + ``incomplete_reasons``，绝不以截断上下文
  宣称全票完整；
- **完整性是"对本票授权范围"而言的**（ADV-2 区分）：授权集**之外**的
  source/region 被排除是可程序证明的授权裁剪，记入带版本的
  ``scope_exclusion`` 审计事实（definition=authorized_scope_completeness），
  不破坏 complete；授权集**之内**的证据丢失（coverage 不全、值裁剪、
  预算超限、授权区域为空）才是 incomplete——采用侧一律 fail-closed；
- 长字符串按上限裁剪并记 redactions；标识符/数值不动；
- 每个单元格保留来源定位（sheet/cell 或 table/row/col + evidence_id），
  模型输出引用必须落回闭包（见 output.check_evidence_closure）；
- packet 带规范化 digest，进作业幂等键与审计；
- 秘密扫描只作补充：packet 内字符串统一过哨兵模式，命中计数入审计。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

from cater.core.evidence import EvidenceBundle

MINIMIZER_VERSION = 2
SCOPE_EXCLUSION_VERSION = 1
# 授权内必要证据集合的版本化定义：只有这些单元格取值参与映射判断；
# 其中任何一个被秘密脱敏替换 = 授权内内容丢失（不可采用），与授权外
# 隐私排除（scope_exclusion）是不同事实。
CONTENT_INTEGRITY_VERSION = 1
CONTENT_INTEGRITY_DEFINITION = "authorized_evidence_cells"
NECESSARY_EVIDENCE_FIELDS = ("raw_value", "normalized_value", "formula",
                             "cached_value")

MAX_CHARS_PER_VALUE = 200
MAX_TOTAL_CHARS = 150_000
MAX_CELLS = 4_000
TRIM_MARKER_PREFIX = "[TRIMMED "


class MinimizerError(ValueError):
    """最小化参数非法（授权范围结构错误等）。"""


def _canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _sha(obj: Any) -> str:
    return hashlib.sha256(_canonical(obj).encode("utf-8")).hexdigest()


def _trim_value(value: Any, max_chars: int, stats: dict,
                incomplete: list, what: str) -> Any:
    if isinstance(value, str) and len(value) > max_chars:
        stats["redactions"] += 1
        incomplete.append(f"value_trimmed:{what}")
        return (TRIM_MARKER_PREFIX + f"{len(value)} chars] "
                + value[:max_chars])
    return value


def minimize_bundle(bundle: EvidenceBundle, *,
                    allowed_source_ids: Optional[set] = None,
                    allowed_region_ids: Optional[set] = None,
                    max_chars_per_value: int = MAX_CHARS_PER_VALUE,
                    max_total_chars: int = MAX_TOTAL_CHARS,
                    max_cells: int = MAX_CELLS,
                    redact=None) -> dict:
    """按授权范围裁剪证据束为最小化 packet（JSON 安全 dict）。

    - ``allowed_source_ids``：None = 全部来源（仅测试/探索）；应用路径必须
      传服务端从当前 plan/candidate/hash 算出的允许集；
    - ``allowed_region_ids``：None = 授权来源内全部区域；提供时只保留
      该集合内的区域（同文件不同票的 region 隔离在此生效）；显式空集合
      = 拒绝全部访问（packet 无授权区域 → complete=False）；
    - 返回 dict 含 ``complete``/``incomplete_reasons``（授权范围内证据
      丢失：coverage 不全、裁剪、超限、授权区域为空）与
      ``scope_exclusion``（授权范围外排除的版本化审计事实，ADV-2：
      授权裁剪与授权内丢失是不同事实，前者不破坏 complete）。
    """
    if allowed_source_ids is not None \
            and (not isinstance(allowed_source_ids, set)
                 or any(not isinstance(s, str) for s in allowed_source_ids)):
        raise MinimizerError("allowed_source_ids 必须是字符串集合或 None")
    if allowed_region_ids is not None \
            and (not isinstance(allowed_region_ids, set)
                 or any(not isinstance(r, str) for r in allowed_region_ids)):
        raise MinimizerError("allowed_region_ids 必须是字符串集合或 None")

    stats = {"cells": 0, "chars": 0, "redactions": 0}
    incomplete: list[str] = []
    excluded_source_ids: list[str] = []
    excluded_region_ids: list[str] = []
    if not bundle.coverage.get("complete"):
        incomplete.append("bundle_coverage_incomplete")

    sources = []
    kept_source_ids: set = set()
    for source in bundle.sources:
        if allowed_source_ids is not None \
                and source.source_id not in allowed_source_ids:
            # 授权集之外的来源排除：可程序证明的授权裁剪（ADV-2），
            # 记入 scope_exclusion 审计事实，不构成 incomplete。
            excluded_source_ids.append(source.source_id)
            continue
        kept_source_ids.add(source.source_id)
        sources.append(source.to_dict())

    regions = []
    evidence_ids: list[str] = []
    region_ids: list[str] = []
    total_chars = 0
    for region in bundle.regions:
        if region.source_id not in kept_source_ids:
            if region.region_id not in excluded_region_ids:
                excluded_region_ids.append(region.region_id)
            continue
        if allowed_region_ids is not None \
                and region.region_id not in allowed_region_ids:
            excluded_region_ids.append(region.region_id)
            continue
        if region.truncated:
            incomplete.append(f"region_truncated:{region.region_id}")
        cells = []
        for cell in region.cells:
            if stats["cells"] >= max_cells:
                incomplete.append("cell_budget_exceeded")
                break
            raw = _trim_value(cell.raw_value, max_chars_per_value, stats,
                              incomplete, cell.evidence_id)
            normalized = _trim_value(cell.normalized_value,
                                     max_chars_per_value, stats,
                                     incomplete, cell.evidence_id) \
                if cell.normalized_value is not None else None
            entry = {
                "evidence_id": cell.evidence_id,
                "raw_type": cell.raw_type,
                "raw_value": raw,
                "locator": cell.locator,
            }
            stats["chars"] += len(str(raw)) if raw is not None else 0
            if cell.formula is not None:
                entry["formula"] = _trim_value(cell.formula,
                                               max_chars_per_value, stats,
                                               incomplete,
                                               cell.evidence_id)
                entry["cached_value"] = cell.cached_value
                entry["cache_present"] = cell.cache_present
            if cell.truncated:
                entry["truncated"] = True
                incomplete.append(f"cell_truncated:{cell.evidence_id}")
            if normalized is not None:
                entry["normalized_value"] = normalized
            cells.append(entry)
            stats["cells"] += 1
        regions.append({
            "region_id": region.region_id,
            "source_id": region.source_id,
            "kind": region.kind,
            "locator": region.locator,
            "formula_info": region.formula_info,
            "cells": cells,
        })
        region_ids.append(region.region_id)
        evidence_ids.extend(c["evidence_id"] for c in cells)
        total_chars = stats["chars"]
        if total_chars > max_total_chars:
            incomplete.append("total_char_budget_exceeded")
            break

    if not regions:
        incomplete.append("no_authorized_regions")

    packet = {
        "minimizer_version": MINIMIZER_VERSION,
        "bundle_id": bundle.bundle_id,
        "bundle_digest": bundle.digest(),
        "extractor": dict(bundle.extractor),
        "sources": sources,
        "regions": regions,
        "complete": not incomplete,
        "incomplete_reasons": sorted(set(incomplete)),
        "scope_exclusion": {
            "version": SCOPE_EXCLUSION_VERSION,
            "definition": "authorized_scope_completeness",
            "excluded_source_ids": sorted(excluded_source_ids),
            "excluded_region_ids": sorted(excluded_region_ids),
        },
        "content_integrity": {
            "version": CONTENT_INTEGRITY_VERSION,
            "definition": CONTENT_INTEGRITY_DEFINITION,
            "redacted_evidence_ids": [],
            "complete": True,
        },
        "stats": {"cells": stats["cells"], "chars": stats["chars"],
                  "redactions": stats["redactions"]},
    }
    packet["digest"] = _packet_digest(packet)
    return packet


def _packet_digest(packet: dict) -> str:
    """最终 packet（含授权裁剪/内容完整性事实）的规范摘要。"""
    return _sha({
        "minimizer_version": MINIMIZER_VERSION,
        "bundle_id": packet["bundle_id"],
        "bundle_digest": packet["bundle_digest"],
        "sources": packet["sources"],
        "regions": packet["regions"],
        "scope_exclusion": packet["scope_exclusion"],
        "content_integrity": packet.get("content_integrity"),
    })


def seal_packet(packet: dict, redact=None) -> tuple[dict, int, list[str]]:
    """对 packet 做受控秘密脱敏并如实登记内容完整性。

    - **必要证据**（授权区域内单元格的 raw/normalized/formula/cached 值）
      命中脱敏 → ``content_integrity.complete=False`` + 版本化原因
      ``authorized_content_redacted:<evidence_id>``，packet 的
      ``complete`` 同步为 False（采用侧 fail-closed）；绝不只加
      redactions 计数却宣称 input_complete；
    - 其它元数据（来源文件名/locator/结构字段等）同样扫描脱敏，但只
      计数、不破坏本票内容完整性；
    - 授权范围外的区域/来源从未进入 packet（``scope_exclusion`` 版本化
      事实），与授权内丢失严格区分；
    - 脱敏后重算 packet digest（幂等键/审计绑定最终外发字节）。
    """
    if redact is None:
        from .output import redact_secrets as redact
    hits_total = 0
    redacted_ids: set[str] = set()

    def _walk(node: Any, necessary_evidence_id: Optional[str]) -> Any:
        nonlocal hits_total
        if isinstance(node, str):
            cleaned, hits = redact(node)
            if hits:
                hits_total += int(hits)
                if necessary_evidence_id:
                    redacted_ids.add(necessary_evidence_id)
            return cleaned
        if isinstance(node, dict):
            is_cell = "evidence_id" in node and "locator" in node
            cell_id = str(node.get("evidence_id") or "") if is_cell else None
            out = {}
            for key, value in node.items():
                if cell_id is not None \
                        and key in NECESSARY_EVIDENCE_FIELDS:
                    out[key] = _walk(value, cell_id or None)
                elif cell_id is not None:
                    out[key] = _walk(value, None)
                else:
                    out[key] = _walk(value, necessary_evidence_id)
            return out
        if isinstance(node, list):
            return [_walk(value, necessary_evidence_id) for value in node]
        return node

    walkable = {key: value for key, value in packet.items() if key != "digest"}
    walkable = _walk(walkable, None)
    packet.clear()
    packet.update(walkable)
    if hits_total:
        stats = dict(packet.get("stats") or {})
        stats["redactions"] = int(stats.get("redactions") or 0) + hits_total
        packet["stats"] = stats
    integrity = dict(packet.get("content_integrity") or {})
    integrity.update({
        "version": CONTENT_INTEGRITY_VERSION,
        "definition": CONTENT_INTEGRITY_DEFINITION,
        "redacted_evidence_ids": sorted(redacted_ids),
        "complete": not redacted_ids,
    })
    packet["content_integrity"] = integrity
    if redacted_ids:
        reasons = set(packet.get("incomplete_reasons") or [])
        reasons.update(
            f"authorized_content_redacted:{evidence_id}"
            for evidence_id in sorted(redacted_ids))
        packet["incomplete_reasons"] = sorted(reasons)
        packet["complete"] = False
    packet["digest"] = _packet_digest(packet)
    return packet, hits_total, sorted(redacted_ids)


def packet_closure(packet: dict) -> dict:
    """packet 的闭包索引（evidence/region/source ID 集合）。"""
    return {
        "evidence_ids": {c["evidence_id"]
                         for r in packet.get("regions", [])
                         for c in r.get("cells", [])},
        "region_ids": {r["region_id"] for r in packet.get("regions", [])},
        "source_ids": {s["source_id"] for s in packet.get("sources", [])},
    }
