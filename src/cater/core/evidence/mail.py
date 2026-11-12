"""正文证据提取（HTML 表格与文本段落，plan/ai-integration 阶段 P1.2）。

- 只读解析（BeautifulSoup/lxml），复用 mail_html 的引用区识别与单元格
  文本规范化；不执行正文中的任何内容，正文里的指令一律当数据处理；
- 表格证据保留 table/row/col（1 基）定位、原文本与合并跨度；引用区
  （历史回复）表格不提取，避免把历史内容当作当前证据；
- 原值与规范值分离：`raw_value` 保留原文（不空白归一化），
  `normalized_value` 存规范化派生展示值；任何长度/数量上限导致的
  截断都标记 region.truncated 与 coverage incomplete，截断字符串
  不能被当作完整值；
- 非法 rowspan/colspan 不崩溃、不猜测跨度：按 1 处理并标记
  MALFORMED_SPAN；解析工作量有界（表格数/行数/总格数/段落元素数）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from bs4 import BeautifulSoup

from ..parsing.mail_html import _cell_text, _is_quoted, _own_rows
from .bundle import (EvidenceBundle, EvidenceCell, Region, SourceManifest,
                     MALFORMED_SPAN, QUOTED_OMITTED, TRUNCATED_CELLS,
                     TRUNCATED_TEXT, TRUNCATED_VALUE, new_cell_id,
                     new_region_id, new_source_id, sha256_bytes)


@dataclass(frozen=True)
class MailLimits:
    max_tables: int = 32
    max_rows_per_table: int = 2_000
    max_cells_per_table: int = 20_000        # 全表累计（跨行生效）
    max_lines: int = 5_000
    max_cell_text: int = 2_000
    max_segment_elements: int = 20_000       # 段落块级元素遍历上限


def _manifest(role: str, media_type: str, payload: str,
              message_id: Optional[str]) -> SourceManifest:
    sha = sha256_bytes(payload.encode("utf-8", errors="replace"))
    return SourceManifest(
        source_id=new_source_id(role, sha), role=role, sha256=sha,
        media_type=media_type, filename=message_id)


def _normalize_ws(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


# 块级元素：嵌套块单独成行；其内的内联元素（b/i/em/strong/a 等）
# 文本归并入所属块的原文，不得静默丢失。
_BLOCK_TAGS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6",
               "table", "td", "th", "tr", "body", "html", "blockquote",
               "section", "article", "header", "footer", "ul", "ol"}


def _own_text(element) -> str:
    """元素“自身”文本：全部后代文本中，扣除属于嵌套块级元素的部分。

    内联格式（b/i/em/strong/a/span/font 等）的文本保留在原文中，
    保证“目的国：<b>哈萨克斯坦</b>”不丢加粗部分且只出现一次。
    """
    from bs4 import NavigableString
    parts: list = []

    def _walk(node, inside_block):
        for child in node.children:
            if isinstance(child, NavigableString):
                if not inside_block:
                    parts.append(str(child))
                continue
            name = getattr(child, "name", None)
            if name is None:
                continue
            _walk(child, inside_block or name.lower() in _BLOCK_TAGS)

    _walk(element, False)
    return "".join(parts)


def _line_cell(manifest_sha: str, region_id: str, line_no: int,
               raw: str, limits: "MailLimits",
               normalize: bool = True) -> EvidenceCell:
    raw_value = raw
    truncated = len(raw) > limits.max_cell_text
    if truncated:
        raw_value = raw[:limits.max_cell_text]
    cell = EvidenceCell(
        evidence_id=new_cell_id(manifest_sha, {"line": line_no}),
        region_id=region_id, locator={"line": line_no},
        raw_type="string", raw_value=raw_value,
        truncated=truncated)
    if normalize:
        cell.normalized_value = _normalize_ws(raw_value)
    return cell


def extract_mail_text(text: str, *, message_id: Optional[str] = None,
                      limits: MailLimits = MailLimits()) -> EvidenceBundle:
    """纯文本正文 → 单一 text 区域（非空行，1 基原始行号定位）。

    raw_value 保留原始行（仅截断时截断并标记），normalized_value 为
    空白规范化后的展示值。
    """
    manifest = _manifest("mail_text", "text/plain", text or "", message_id)
    bundle = EvidenceBundle(sources=[manifest])
    region = Region(
        region_id=new_region_id(manifest.source_id, "text", {}),
        source_id=manifest.source_id, kind="text", locator={},
        formula_info=False)
    count = 0
    for line_no, raw in enumerate((text or "").splitlines(), start=1):
        if not raw.strip():
            continue
        if count >= limits.max_lines:
            region.truncated = True
            bundle.mark_incomplete(TRUNCATED_TEXT, region.region_id)
            break
        cell = _line_cell(manifest.sha256, region.region_id, line_no,
                          raw, limits)
        if cell.truncated:
            region.truncated = True
            bundle.mark_incomplete(
                TRUNCATED_VALUE, f"line {line_no}")
        region.cells.append(cell)
        count += 1
    if region.cells:
        region.used_range = {"first_row": region.cells[0].locator["line"],
                             "last_row": region.cells[-1].locator["line"],
                             "cell_count": len(region.cells)}
    bundle.add_region(region)
    return bundle


def _parse_span(value) -> tuple[int, bool]:
    """rowspan/colspan：非法值按 1 处理并标记（不崩溃、不猜测）。"""
    if value in (None, ""):
        return 1, True
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return 1, False
    if n < 1 or n > 1000:
        return 1, False
    return n, True


def _table_region(manifest: SourceManifest, table, table_index: int,
                  limits: MailLimits) -> tuple[Region, bool, bool, bool]:
    """单个非引用表格 → table 区域；返回 (region, truncated, malformed,
    value_truncated)。

    格数上限跨行累计：超限即截断并停止，不能用每行列号代替总数。
    """
    region = Region(
        region_id=new_region_id(manifest.source_id, "table",
                                {"table": table_index}),
        source_id=manifest.source_id, kind="table",
        locator={"table": table_index}, formula_info=False)
    truncated = False
    malformed = False
    value_truncated = False
    count = 0
    # 逻辑网格：colspan/rowspan 占位的坐标与后续单元格对齐
    # （<th colspan=2>Name</th><th>Qty</th> 的 Qty 必须在逻辑第 3 列），
    # 证据坐标必须反映真实逻辑位置，不能静默错位。
    occupied: set = set()

    def _place(row_idx: int, colspan: int, rowspan: int) -> int:
        col = 1
        while (row_idx, col) in occupied:
            col += 1
        for dr in range(rowspan):
            for dc in range(colspan):
                occupied.add((row_idx + dr, col + dc))
        return col

    for row_idx, tr in enumerate(
            _own_rows(table, limit=limits.max_rows_per_table), start=1):
        for cell in tr.find_all(["td", "th"], recursive=False):
            if count >= limits.max_cells_per_table:
                truncated = True
                break
            count += 1
            text = _cell_text(cell)
            rowspan, ok_r = _parse_span(cell.get("rowspan"))
            colspan, ok_c = _parse_span(cell.get("colspan"))
            if not (ok_r and ok_c):
                malformed = True
            col_idx = _place(row_idx, colspan, rowspan)
            if rowspan > 1 or colspan > 1:
                region.merges.append({"row": row_idx, "col": col_idx,
                                      "rowspan": rowspan, "colspan": colspan})
            if not text and rowspan == 1 and colspan == 1:
                continue
            raw_value = text
            was_truncated = len(raw_value) > limits.max_cell_text
            if was_truncated:
                raw_value = raw_value[:limits.max_cell_text]
            locator = {"table": table_index, "row": row_idx, "col": col_idx}
            region.cells.append(EvidenceCell(
                evidence_id=new_cell_id(manifest.sha256, locator),
                region_id=region.region_id, locator=locator,
                raw_type="string", raw_value=raw_value,
                normalized_value=text, truncated=was_truncated))
            if was_truncated:
                value_truncated = True
                region.truncated = True
        if truncated:
            break
    own_rows = _own_rows(table)
    if len(own_rows) > limits.max_rows_per_table:
        truncated = True
    if malformed:
        region.truncated = True
    if region.cells:
        rows = [c.locator["row"] for c in region.cells]
        region.used_range = {"first_row": min(rows), "last_row": max(rows),
                             "cell_count": len(region.cells)}
    header = [c for c in region.cells if c.locator["row"] == 1]
    if len(header) >= 2:
        region.header_candidates.append({
            "row": 1, "cells": [c.locator["col"] for c in header],
            "text": " | ".join(str(c.normalized_value or c.raw_value)
                               for c in header)[:200]})
    return region, truncated, malformed, value_truncated


def extract_mail_html(html: str, *, message_id: Optional[str] = None,
                      limits: MailLimits = MailLimits()) -> EvidenceBundle:
    """HTML 正文 → table 区域（非引用、非嵌套）+ 段落/裸文本 text 区域。"""
    manifest = _manifest("mail_html", "text/html", html or "", message_id)
    bundle = EvidenceBundle(sources=[manifest])
    soup = BeautifulSoup(html or "", "lxml")

    tables = [t for t in soup.find_all("table")
              if not _is_quoted(t) and t.find_parent("table") is None]
    if any(_is_quoted(t) for t in soup.find_all("table")):
        # 引用区（历史回复）内容被显式排除：可追查、不算提取失败，
        # 但完整性声明必须如实反映——不得暗示整封邮件全覆盖。
        bundle.mark_incomplete(QUOTED_OMITTED)
    if len(tables) > limits.max_tables:
        tables = tables[:limits.max_tables]
        bundle.mark_incomplete(TRUNCATED_CELLS)
    for table_index, table in enumerate(tables):
        region, truncated, malformed, value_truncated = _table_region(
            manifest, table, table_index, limits)
        if truncated:
            region.truncated = True
            bundle.mark_incomplete(TRUNCATED_CELLS, region.region_id)
        if malformed:
            bundle.mark_incomplete(MALFORMED_SPAN, region.region_id)
        if value_truncated:
            bundle.mark_incomplete(TRUNCATED_VALUE, region.region_id)
        if region.cells or region.merges:
            bundle.add_region(region)

    # 非表格文本：块级元素的“自身直接文本”+ body 层裸文本。
    # 裸文本（不在任何 p/div 等块级元素内的正文文本）不丢证据：
    # 首版按行提取并规范化，原文保留在 raw_value。
    seg = Region(
        region_id=new_region_id(manifest.source_id, "text", {}),
        source_id=manifest.source_id, kind="text", locator={},
        formula_info=False)
    line_no = 0
    elements = soup.find_all(
        ["p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6",
         "body", "html"])
    for element in elements[:limits.max_segment_elements]:
        if _is_quoted(element):
            bundle.mark_incomplete(QUOTED_OMITTED)
            continue
        if element.find_parent("table") is not None:
            continue
        direct = _own_text(element)
        if not direct.strip():
            continue
        for raw_line in direct.splitlines():
            if not raw_line.strip():
                continue
            line_no += 1
            if line_no > limits.max_lines:
                seg.truncated = True
                bundle.mark_incomplete(TRUNCATED_TEXT, seg.region_id)
                break
            cell = _line_cell(manifest.sha256, seg.region_id, line_no,
                              raw_line, limits)
            if cell.truncated:
                seg.truncated = True
                bundle.mark_incomplete(
                    TRUNCATED_VALUE, f"line {line_no}")
            seg.cells.append(cell)
        if seg.truncated and line_no >= limits.max_lines:
            break
    if len(elements) > limits.max_segment_elements:
        seg.truncated = True
        bundle.mark_incomplete(TRUNCATED_TEXT, seg.region_id)
    if seg.cells:
        seg.used_range = {"first_row": 1,
                          "last_row": seg.cells[-1].locator["line"],
                          "cell_count": len(seg.cells)}
        bundle.add_region(seg)
    if not bundle.regions:
        # 空正文也保留一个空 text 区域，保持 bundle 结构非空可复核。
        bundle.add_region(seg)
    return bundle
