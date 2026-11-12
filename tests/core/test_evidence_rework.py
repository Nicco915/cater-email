"""正文证据对抗反例：裸文本、非法跨度、累计格数上限、截断 fail-closed。"""
import pytest

from cater.core.evidence import (MailLimits, extract_mail_html,
                                 extract_mail_text)


def test_bare_body_text_not_silently_dropped():
    """不在任何块级元素内的正文裸文本必须可见（不丢证据）。"""
    html = ("<html><body>Invoice INV-9 attached."
            "<p>Please confirm receipt.</p></body></html>")
    b = extract_mail_html(html)
    region = next(r for r in b.regions if r.kind == "text")
    all_raw = " ".join(str(c.raw_value) for c in region.cells)
    assert "Invoice INV-9 attached." in all_raw
    assert "Please confirm receipt." in all_raw
    # 原文定位可重放
    assert all(c.locator["line"] >= 1 for c in region.cells)


def test_invalid_span_marked_not_crashing():
    """非法 rowspan/colspan 不崩溃：按 1 处理并标记 MALFORMED_SPAN。"""
    html = ('<table><tr><td rowspan="abc">A</td><td>B</td></tr>'
            '<tr><td colspan="-3">C</td></tr></table>')
    b = extract_mail_html(html)
    region = next(r for r in b.regions if r.kind == "table")
    assert region.truncated is True
    codes = {r["code"] for r in b.coverage["incomplete_reasons"]}
    assert "MALFORMED_SPAN" in codes
    assert b.coverage["complete"] is False


def test_table_cell_limit_cumulative_across_rows():
    """格数上限跨行累计：两行各 2 格、上限 3 → 截断标记。"""
    html = ("<table><tr><td>a1</td><td>a2</td></tr>"
            "<tr><td>b1</td><td>b2</td></tr></table>")
    b = extract_mail_html(html, limits=MailLimits(max_cells_per_table=3))
    region = next(r for r in b.regions if r.kind == "table")
    assert len(region.cells) <= 3
    assert region.truncated is True
    assert b.coverage["complete"] is False


def test_nested_inline_formatting_kept_in_cell_text():
    """单元格内嵌套格式（b/i/font）归并入该格原文，不错误定位。"""
    html = ("<table><tr><th>MSO</th></tr>"
            "<tr><td><b>BFWVN</b> <i>(urgent)</i></td></tr></table>")
    b = extract_mail_html(html)
    region = next(r for r in b.regions if r.kind == "table")
    by_loc = {(c.locator["row"], c.locator["col"]): c for c in region.cells}
    assert "BFWVN" in str(by_loc[(2, 1)].raw_value)
    assert "urgent" in str(by_loc[(2, 1)].raw_value)


def test_mail_text_truncation_marks_incomplete():
    """正文行文本被长度上限截断 → incomplete，截断串不当完整值。"""
    b = extract_mail_text("Long field value truncated",
                          limits=MailLimits(max_cell_text=4))
    assert b.coverage["complete"] is False
    cell = b.regions[0].cells[0]
    assert cell.truncated is True
    assert cell.raw_value == "Long"
    codes = {r["code"] for r in b.coverage["incomplete_reasons"]}
    assert "TRUNCATED_VALUE" in codes


def test_raw_vs_normalized_text_line():
    """raw_value 保留原值，normalized_value 是派生展示值。"""
    b = extract_mail_text("  Item:  3  units  ")
    cell = b.regions[0].cells[0]
    assert cell.raw_value == "  Item:  3  units  "
    assert cell.normalized_value == "Item: 3 units"


def test_quoted_history_and_nested_tables_unchanged_guards():
    """历史引用区仍排除；嵌套表内容归并不重复定位。"""
    html = ("<body><table><tr><td>outer"
            "<table><tr><td>inner</td></tr></table></td></tr></table>"
            "<blockquote><p>old discussion</p></blockquote></body>")
    b = extract_mail_html(html)
    tables = [r for r in b.regions if r.kind == "table"]
    assert len(tables) == 1
    assert "inner" in " ".join(str(c.raw_value) for c in tables[0].cells)
    all_text = " ".join(str(c.raw_value) for r in b.regions
                        for c in r.cells)
    assert "old discussion" not in all_text
