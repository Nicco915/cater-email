"""正文证据提取：HTML 表格/段落/合并/引用区排除与文本行定位。"""
import pytest

from cater.core.evidence import MailLimits, extract_mail_html, extract_mail_text

HTML = """<html><body>
<p>Dear team, please see invoice INV-2026-001 attached.</p>
<table>
  <tr><th>MSO</th><th>Model</th><th>Serial</th></tr>
  <tr><td>BFWVN</td><td>SEM512</td><td>GJW00835</td></tr>
  <tr><td colspan="2">shipped together</td><td>GJW00836</td></tr>
</table>
<blockquote>
  <table><tr><td>OLD-MSO</td><td>SEM520</td></tr></table>
  <p>previous thread content</p>
</blockquote>
</body></html>"""


def test_html_table_extracted_with_locators():
    b = extract_mail_html(HTML, message_id="<m1>")
    tables = [r for r in b.regions if r.kind == "table"]
    assert len(tables) == 1  # 引用区表格不提取
    region = tables[0]
    by_loc = {(c.locator["row"], c.locator["col"]): c for c in region.cells}
    assert by_loc[(2, 1)].raw_value == "BFWVN"
    assert by_loc[(1, 2)].raw_value == "Model"
    assert region.header_candidates[0]["row"] == 1


def test_html_colspan_recorded_as_merge():
    b = extract_mail_html(HTML)
    region = next(r for r in b.regions if r.kind == "table")
    assert {"row": 3, "col": 1, "rowspan": 1, "colspan": 2} in region.merges


def test_html_quoted_content_excluded():
    b = extract_mail_html(HTML)
    all_text = " ".join(str(c.raw_value) for r in b.regions for c in r.cells)
    assert "OLD-MSO" not in all_text
    assert "previous thread content" not in all_text
    assert "INV-2026-001" in all_text  # 当前段落保留


def test_nested_table_not_duplicated():
    html = ("<table><tr><td>outer"
            "<table><tr><td>inner</td></tr></table>"
            "</td></tr></table>")
    b = extract_mail_html(html)
    tables = [r for r in b.regions if r.kind == "table"]
    assert len(tables) == 1
    all_text = " ".join(str(c.raw_value) for c in tables[0].cells)
    assert "inner" in all_text  # 嵌套内容并入外层单元格原文，不单独成表


def test_text_lines_located_by_original_line_number():
    text = "Subject line\n\n  Total:   3 units  \n\nThanks"
    b = extract_mail_text(text, message_id="<m2>")
    region = b.regions[0]
    assert region.kind == "text"
    got = [(c.locator["line"], c.raw_value, c.normalized_value)
           for c in region.cells]
    # raw_value 保留原始行，normalized_value 为空白规范化展示值
    assert got == [(1, "Subject line", "Subject line"),
                   (3, "  Total:   3 units  ", "Total: 3 units"),
                   (5, "Thanks", "Thanks")]


def test_mail_replay_stable_ids():
    b1 = extract_mail_html(HTML, message_id="<m1>")
    b2 = extract_mail_html(HTML, message_id="<m1>")
    assert b1.digest() == b2.digest()
    assert b1.bundle_id == b2.bundle_id


def test_text_truncation_marks_incomplete():
    text = "\n".join(f"line {i}" for i in range(10))
    b = extract_mail_text(text, limits=MailLimits(max_lines=3))
    assert b.regions[0].truncated is True
    assert b.coverage["complete"] is False
    codes = {r["code"] for r in b.coverage["incomplete_reasons"]}
    assert "TRUNCATED_TEXT" in codes
