"""工作簿证据提取（xlsx 与真正 xls，plan/ai-integration 阶段 P1.2）。

- 复用 parsing.workbook 的只读统一加载器（含 zip 炸弹/容量防护），
  不执行宏/公式代码：公式仅记录文本与缓存值状态；
- 提取每个工作表的原值/原值类型、公式与缓存、合并区域、表头候选行与
  已用区域；表头候选只是定位候选（启发式），不是业务事实；
- 行/单元格超限时截断并标记 incomplete：截断的证据束可以查看，
  但任何完整性依赖的交付必须被验证层阻断。
"""
from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..parsing.workbook import has_formula_info, load_workbook_pair
from .bundle import (EXTRACTOR_VERSION, EvidenceBundle, EvidenceCell, Region,
                     SourceManifest, TRUNCATED_CELLS, TRUNCATED_ROWS,
                     TRUNCATED_SHEETS, TRUNCATED_VALUE, new_cell_id,
                     new_region_id, new_source_id, sha256_bytes)

MEDIA_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MEDIA_XLS = "application/vnd.ms-excel"

_CELL_REF_RE = re.compile(r"^([A-Z]{1,3})([0-9]+)$")


@dataclass(frozen=True)
class WorkbookLimits:
    """证据提取容量上限（与业务解析上限独立的只读保护）。"""

    max_sheets: int = 64
    max_rows_per_sheet: int = 20_000
    max_cells_per_sheet: int = 50_000
    max_cell_text: int = 2_000
    header_scan_rows: int = 50
    header_min_cells: int = 3


def _classify(value: Any) -> str:
    if value is None:
        return "blank"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return "date"
    if isinstance(value, str):
        return "error" if value.startswith("#") else "string"
    return "string"


def _json_value(value: Any, max_text: int) -> tuple[Any, bool]:
    """原值的 JSON 安全表示；不做数值猜测转换，标识符按原字符串保留。

    返回 (值, 是否被长度上限截断)。截断值不是完整证据：
    调用方必须标记 incomplete，验证层据此阻断依赖。
    """
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat(), False
    if isinstance(value, str):
        if len(value) > max_text:
            return value[:max_text], True
        return value, False
    if value is None or isinstance(value, (bool, int, float)):
        return value, False
    return str(value), False


def _sheet_merges(ws) -> list:
    """统一读取合并区域（xlsx 经 openpyxl，xls 经 xlrd 格式信息）。"""
    merged = getattr(ws, "merged_ranges", None)
    if callable(merged):
        return list(merged())
    ranges = getattr(ws, "merged_cells", None)
    if ranges is None:
        return []
    return [str(r) for r in ranges.ranges]


def _formula_of(fcell_value: Any) -> Optional[str]:
    """公式文本（不执行）。openpyxl 数组公式为 ArrayFormula 对象。"""
    if isinstance(fcell_value, str) and fcell_value.startswith("="):
        return fcell_value
    if fcell_value is not None and type(fcell_value).__name__ == "ArrayFormula":
        text = getattr(fcell_value, "text", None)
        if isinstance(text, str) and text.startswith("="):
            return text
    return None


def _header_candidates(cells_by_row: dict, scan_rows: int,
                       min_cells: int) -> list:
    """表头候选：前 scan_rows 行内非空单元格数达到阈值的首批行。

    只是定位候选（供映射选择/人工核对），不构成“这就是表头”的事实。
    """
    out = []
    for row in sorted(cells_by_row):
        if row > scan_rows:
            break
        row_cells = cells_by_row[row]
        if len(row_cells) < min_cells:
            continue
        texts = [str(c.raw_value) for c in row_cells
                 if c.raw_value not in (None, "")]
        out.append({
            "row": row,
            "cells": [c.locator.get("cell") for c in row_cells],
            "text": " | ".join(texts)[:200],
        })
    return out


def extract_workbook(path: str, *, filename: Optional[str] = None,
                     limits: WorkbookLimits = WorkbookLimits()) -> EvidenceBundle:
    """只读提取工作簿证据束。格式/安全问题沿用加载器的明确异常。"""
    p = Path(path)
    sha = sha256_bytes(p.read_bytes())
    media = MEDIA_XLS if p.suffix.lower() == ".xls" else MEDIA_XLSX
    manifest = SourceManifest(
        source_id=new_source_id("workbook", sha), role="workbook",
        sha256=sha, media_type=media, filename=filename or p.name)
    bundle = EvidenceBundle(sources=[manifest])

    wb_values, wb_formula = load_workbook_pair(str(p))
    formula_available = has_formula_info(wb_formula)
    try:
        sheetnames = list(wb_values.sheetnames)
        if len(sheetnames) > limits.max_sheets:
            sheetnames = sheetnames[:limits.max_sheets]
            bundle.mark_incomplete(TRUNCATED_SHEETS)
        for title in sheetnames:
            ws = wb_values[title]
            ws_f = wb_formula[title]
            region = Region(
                region_id=new_region_id(manifest.source_id, "sheet",
                                        {"sheet": title}),
                source_id=manifest.source_id, kind="sheet",
                locator={"sheet": title},
                merges=_sheet_merges(ws),
                formula_info=formula_available)
            max_row = min(ws.max_row or 0, limits.max_rows_per_sheet)
            if (ws.max_row or 0) > limits.max_rows_per_sheet:
                region.truncated = True
                bundle.mark_incomplete(TRUNCATED_ROWS, region.region_id)
            cells_by_row: dict[int, list[EvidenceCell]] = {}
            count = 0
            truncated = region.truncated
            if hasattr(ws, "iter_rows"):
                rows_iter = ws.iter_rows(min_row=1, max_row=max_row,
                                         max_col=ws.max_column or 0)
            else:
                rows_iter = ([ws.cell(r, c) for c in range(1, ws.max_column + 1)]
                             for r in range(1, max_row + 1))
            for row in rows_iter:
                for vcell in row:
                    coordinate = vcell.coordinate
                    m = _CELL_REF_RE.match(coordinate)
                    col = 0
                    for ch in m.group(1):
                        col = col * 26 + ord(ch) - 64
                    cell_row, cell_col = int(m.group(2)), col
                    formula = None
                    if formula_available:
                        fvalue = ws_f.cell(cell_row, cell_col).value
                        formula = _formula_of(fvalue)
                    value = vcell.value
                    if value is None and formula is None:
                        continue
                    if count >= limits.max_cells_per_sheet:
                        truncated = True
                        break
                    locator = {"sheet": title, "cell": coordinate}
                    raw_value, was_truncated = _json_value(
                        value, limits.max_cell_text)
                    if was_truncated:
                        # 截断字符串不是完整值：标记 incomplete，
                        # 验证层拒绝依赖该证据的交付。
                        region.truncated = True
                        bundle.mark_incomplete(
                            TRUNCATED_VALUE,
                            f"{title}!{coordinate}")
                    cell = EvidenceCell(
                        evidence_id=new_cell_id(sha, locator),
                        region_id=region.region_id,
                        locator=locator,
                        raw_type=_classify(value),
                        raw_value=raw_value,
                        formula=formula,
                        cached_value=_json_value(
                            value, limits.max_cell_text)[0]
                        if formula is not None else None,
                        # 仅公式单元格有缓存状态；xls/正文无公式信息保持 None
                        cache_present=(value is not None)
                        if formula is not None else None,
                        truncated=was_truncated)
                    cells_by_row.setdefault(cell_row, []).append(cell)
                    region.cells.append(cell)
                    count += 1
                if truncated and count >= limits.max_cells_per_sheet:
                    break
            if truncated and not region.truncated:
                region.truncated = True
                bundle.mark_incomplete(TRUNCATED_CELLS, region.region_id)
            region.header_candidates = _header_candidates(
                cells_by_row, limits.header_scan_rows, limits.header_min_cells)
            if region.cells:
                rows = [c.locator["cell"] for c in region.cells]
                row_nums = [int("".join(ch for ch in ref if ch.isdigit()))
                            for ref in rows]
                region.used_range = {"first_row": min(row_nums),
                                     "last_row": max(row_nums),
                                     "cell_count": len(region.cells)}
            bundle.add_region(region)
    finally:
        close = getattr(wb_values, "close", None)
        if callable(close):
            close()
    return bundle
