"""版本化证据束（EvidenceBundle）公共契约（contracts.md §1）。

设计要点（plan/ai-integration README 阶段 P1.1）：
- 证据束只描述原始材料的只读定位与原值状态：原始值/原值类型、公式文本与
  缓存值状态、合并区域、区域截断与完整性；不把“看起来是数字”的字符串转成
  数值，标识符前导零按原字符串保留；
- 所有 ID（bundle/region/cell）由源内容哈希、定位与提取器版本派生，
  不使用随机 UUID：同一文件、同一提取器版本重放可重获完全相同的证据引用；
- bundle 摘要（digest）绑定全部源哈希与提取器版本，供映射提案引用与
  防伪造复核；模型不能提供任意磁盘路径，sources 由系统分配 ID；
- 截断/缓存缺失等状态保留在 coverage 与单元格字段中，任何依赖这些证据的
  推断必须由验证层阻断，完整性不能由模型或截断上下文宣称。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Optional

SCHEMA_VERSION = 1
EXTRACTOR_NAME = "cater.core.evidence"
EXTRACTOR_VERSION = 1

# 完整性状态代码（coverage.incomplete_reasons；验证层据此阻断）
TRUNCATED_SHEETS = "TRUNCATED_SHEETS"
TRUNCATED_ROWS = "TRUNCATED_ROWS"
TRUNCATED_CELLS = "TRUNCATED_CELLS"
TRUNCATED_TEXT = "TRUNCATED_TEXT"


class BundleSchemaError(ValueError):
    """证据束 JSON 结构非法（反序列化时拒绝未知版本/字段/类型）。"""


def _canonical(obj: Any) -> str:
    """确定性 JSON 序列化（ID/摘要的规范形式）。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stable_id(prefix: str, parts: list) -> str:
    """内容寻址稳定 ID：同输入同版本重放必得同一引用。"""
    return f"{prefix}_{_sha256_text(_canonical(parts))[:24]}"


# ----------------------------------------------------------------------
# 数据模型
# ----------------------------------------------------------------------

@dataclass
class SourceManifest:
    """单个原始材料的登记（系统分配 source_id，不含可执行路径）。"""

    source_id: str
    role: str                      # workbook | mail_html | mail_text
    sha256: str
    media_type: str = ""
    filename: Optional[str] = None # 展示用原始文件名；不是可执行路径

    def to_dict(self) -> dict:
        d = {"source_id": self.source_id, "role": self.role,
             "sha256": self.sha256, "media_type": self.media_type}
        if self.filename is not None:
            d["filename"] = self.filename
        return d


@dataclass
class EvidenceCell:
    """一个单元格/正文行/表格格子的原值证据。

    locator：
    - 工作簿：{"sheet": <名>, "cell": "B13"}；
    - 正文表格：{"table": <序号>, "row": <1基>, "col": <1基>}；
    - 正文文本/段落：{"line": <1基行号>}。
    """

    evidence_id: str
    region_id: str
    locator: dict
    raw_type: str                  # string|number|date|bool|error|blank
    raw_value: Any = None
    formula: Optional[str] = None  # xlsx 公式文本（不执行）
    cached_value: Any = None       # 公式缓存值（xlsx 数据视图原样）
    cache_present: Optional[bool] = None  # None=该格式无公式信息（xls/正文）

    def to_dict(self) -> dict:
        d = {"evidence_id": self.evidence_id, "region_id": self.region_id,
             "locator": self.locator, "raw_type": self.raw_type,
             "raw_value": self.raw_value,
             "cache_present": self.cache_present}
        if self.formula is not None:
            d["formula"] = self.formula
            d["cached_value"] = self.cached_value
        return d


@dataclass
class Region:
    """一个工作表/正文表格/正文文本区。"""

    region_id: str
    source_id: str
    kind: str                      # sheet | table | text
    locator: dict
    cells: list = field(default_factory=list)   # list[EvidenceCell]
    header_candidates: list = field(default_factory=list)
    merges: list = field(default_factory=list)
    truncated: bool = False
    formula_info: bool = True      # xls/正文为 False（无公式信息可提取）
    used_range: Optional[dict] = None

    def to_dict(self) -> dict:
        return {
            "region_id": self.region_id, "source_id": self.source_id,
            "kind": self.kind, "locator": self.locator,
            "header_candidates": self.header_candidates,
            "merges": self.merges, "truncated": self.truncated,
            "formula_info": self.formula_info,
            "used_range": self.used_range,
            "cells": [c.to_dict() for c in self.cells],
        }


@dataclass
class EvidenceBundle:
    sources: list = field(default_factory=list)   # list[SourceManifest]
    regions: list = field(default_factory=list)   # list[Region]
    coverage: dict = field(default_factory=lambda: {
        "complete": True, "incomplete_reasons": []})
    schema_version: int = SCHEMA_VERSION
    extractor: dict = field(default_factory=lambda: {
        "name": EXTRACTOR_NAME, "version": EXTRACTOR_VERSION})

    @property
    def bundle_id(self) -> str:
        return stable_id("eb", [
            "bundle", EXTRACTOR_VERSION,
            [s.source_id for s in self.sources],
        ])

    def _digest_payload(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "bundle_id": self.bundle_id,
            "extractor": self.extractor,
            "sources": [s.to_dict() for s in self.sources],
            "regions": [r.to_dict() for r in self.regions],
            "coverage": self.coverage,
        }

    def digest(self) -> str:
        """规范摘要：绑定源哈希、定位与提取器版本，供提案引用复核。"""
        return _sha256_text(_canonical(self._digest_payload()))

    def to_dict(self) -> dict:
        d = self._digest_payload()
        d["digest"] = self.digest()
        return d

    # ------------------------------------------------------------------
    # 构造辅助
    # ------------------------------------------------------------------

    def add_source(self, manifest: SourceManifest) -> None:
        self.sources.append(manifest)

    def add_region(self, region: Region) -> None:
        self.regions.append(region)

    def mark_incomplete(self, code: str, detail: str = "") -> None:
        reasons = self.coverage.setdefault("incomplete_reasons", [])
        entry = {"code": code, "region_id": detail} if detail else {"code": code}
        if entry not in reasons:
            reasons.append(entry)
        self.coverage["complete"] = False


def new_source_id(role: str, sha256: str) -> str:
    return stable_id("src", ["source", EXTRACTOR_VERSION, role, sha256])


def new_region_id(source_id: str, kind: str, locator: dict) -> str:
    return stable_id("reg", ["region", EXTRACTOR_VERSION, source_id, kind, locator])


def new_cell_id(source_sha256: str, locator: dict) -> str:
    return stable_id("ev", ["cell", EXTRACTOR_VERSION, source_sha256, locator])


# ----------------------------------------------------------------------
# 反序列化（严格：未知版本/字段/类型拒绝）
# ----------------------------------------------------------------------

_BUNDLE_KEYS = {"schema_version", "bundle_id", "extractor", "sources",
                "regions", "coverage", "digest"}
_SOURCE_KEYS = {"source_id", "role", "sha256", "media_type", "filename"}
_REGION_KEYS = {"region_id", "source_id", "kind", "locator",
                "header_candidates", "merges", "truncated", "formula_info",
                "used_range", "cells"}
_CELL_KEYS = {"evidence_id", "region_id", "locator", "raw_type", "raw_value",
              "formula", "cached_value", "cache_present"}


def _fail(message: str) -> None:
    raise BundleSchemaError(f"证据束拒绝：{message}")


def _check_keys(obj: Any, allowed: set, what: str) -> None:
    if not isinstance(obj, dict):
        _fail(f"{what} 必须是对象")
    extra = set(obj) - allowed
    if extra:
        _fail(f"{what} 含未知字段 {sorted(extra)}")


def load_bundle(data: Any) -> EvidenceBundle:
    """严格反序列化；任何结构/版本不符抛 :class:`BundleSchemaError`。"""
    _check_keys(data, _BUNDLE_KEYS, "bundle")
    if data.get("schema_version") != SCHEMA_VERSION:
        _fail(f"不支持的 schema_version={data.get('schema_version')!r}"
              f"（仅支持 {SCHEMA_VERSION}）")
    extractor = data.get("extractor")
    _check_keys(extractor, {"name", "version"}, "extractor")
    if extractor.get("name") != EXTRACTOR_NAME or \
            extractor.get("version") != EXTRACTOR_VERSION:
        _fail("提取器标识/版本不符，不能按本版本重放定位")
    bundle = EvidenceBundle()
    sources = data.get("sources")
    if not isinstance(sources, list) or not sources:
        _fail("sources 缺失或为空")
    for i, s in enumerate(sources):
        _check_keys(s, _SOURCE_KEYS, f"sources[{i}]")
        if not isinstance(s.get("source_id"), str) or \
                not isinstance(s.get("sha256"), str) or \
                len(s["sha256"]) != 64:
            _fail(f"sources[{i}] 缺少合法 source_id/sha256")
        bundle.sources.append(SourceManifest(
            source_id=s["source_id"], role=str(s.get("role")),
            sha256=s["sha256"], media_type=str(s.get("media_type", "")),
            filename=s.get("filename")))
    source_ids = {s.source_id for s in bundle.sources}
    regions = data.get("regions")
    if not isinstance(regions, list) or not regions:
        _fail("regions 缺失或为空")
    for i, r in enumerate(regions):
        _check_keys(r, _REGION_KEYS, f"regions[{i}]")
        if r.get("source_id") not in source_ids:
            _fail(f"regions[{i}] 引用未知 source_id")
        cells = r.get("cells")
        if not isinstance(cells, list):
            _fail(f"regions[{i}].cells 结构非法")
        region = Region(
            region_id=str(r.get("region_id")), source_id=r["source_id"],
            kind=str(r.get("kind")), locator=r.get("locator") or {},
            header_candidates=r.get("header_candidates") or [],
            merges=r.get("merges") or [],
            truncated=bool(r.get("truncated")),
            formula_info=bool(r.get("formula_info", True)),
            used_range=r.get("used_range"))
        for j, c in enumerate(cells):
            _check_keys(c, _CELL_KEYS, f"regions[{i}].cells[{j}]")
            if not isinstance(c.get("evidence_id"), str) or \
                    not isinstance(c.get("locator"), dict):
                _fail(f"regions[{i}].cells[{j}] 缺少 evidence_id/locator")
            region.cells.append(EvidenceCell(
                evidence_id=c["evidence_id"],
                region_id=region.region_id,
                locator=c["locator"],
                raw_type=str(c.get("raw_type")),
                raw_value=c.get("raw_value"),
                formula=c.get("formula"),
                cached_value=c.get("cached_value"),
                cache_present=c.get("cache_present")))
        bundle.regions.append(region)
    coverage = data.get("coverage")
    if not isinstance(coverage, dict) or "complete" not in coverage:
        _fail("coverage 缺失或结构非法")
    bundle.coverage = {"complete": bool(coverage["complete"]),
                       "incomplete_reasons": coverage.get("incomplete_reasons") or []}
    if data.get("bundle_id") != bundle.bundle_id:
        _fail("bundle_id 与内容派生值不符（疑似伪造引用）")
    if data.get("digest") != bundle.digest():
        _fail("digest 与内容派生值不符（疑似伪造引用）")
    return bundle
