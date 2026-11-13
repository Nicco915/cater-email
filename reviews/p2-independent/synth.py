"""纯合成 kit 工作簿 / .eml 构造器（E.4 独立复审专用）。

所有料号、票号、金额、重量、品名均为 SYN/FAKE 前缀的合成值，不含任何
真实商业/联系信息。版式（发票页 + 箱单页、表头行 10/11、明细自第 12 行、
allocated 公式链 M/N/O/P）按本仓库已验收的 kit 业务版式复刻，使既有
kit 确认解析器与 parts_invoice_kit_v1 profile 都能识别。

反例变体（由参数控制，各自独立）：
- fee_extra_col:      费用行在 label+金额之外夹带未知内容（伪费用）
- fee_relation_bad:   费用行 qty×price ≠ amount（数值关系不成立）
- fake_total_last:    末行明细品名以 "TOTAL" 开头且无真实 TOTAL 行
                      （验证器 TOTAL 分类吞行保真度反例）
- duplicate_sheet:    工作簿内两张完全同构发票表（多匹配歧义反例）
- no_allocated_chain: 不带 M/N/O/P 公式链（普通 kit 版式）
"""
from __future__ import annotations

import io
import re
import zipfile
from decimal import Decimal, ROUND_HALF_UP
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

import openpyxl

KIT_NO = "SYN-KIT-0001"
KIT_INVOICE_NO = "SYN-INV-E4-0001"
ORDER_CODE = "SYN-QM-E4-0001"
MSO = "SYNKMSE40001"
SERIAL = "SYNKSNSE40001"
MODEL = "922F"

# (part_code, hs, coo, qty_per_set, unit_price, unit_weight, name, spec)
SYNTH_PARTS = (
    ("SYN-A101", "8503009090", "US", 2, "3.26", "1.125", "合成品名甲", "1|0|合成"),
    ("SYN-A102", "8503009090", "US", 2, "2.75", "1.5", "合成品名乙", "1|0|合成"),
)
SYNTH_PARTS_B = (
    ("SYN-B201", "8503009090", "US", 1, "9.10", "0.75", "合成品名丙", "1|0|合成"),
)
SYNTH_SETS = 4
SYNTH_PACKAGES = 2
SYNTH_FEE = Decimal("21")
BASE_GROSS = Decimal("100")
TARE = Decimal("10")


def allocated_chain(parts, sets, fee):
    """按已批准 kit_allocated_final_v1 口径独立重算 M/N/O/P（Decimal）。

    M = fee×L_r/L_total；N = J+M；O = ROUND(N/数量, 2)（ROUND_HALF_UP）；
    P = 数量×O。返回 {row_index: {...}}（row_index 从 0 起，对应明细顺序）。
    """
    nets = [Decimal(p[5]) * (Decimal(p[3]) * sets) for p in parts]
    total_net = sum(nets)
    rows = {}
    for i, p in enumerate(parts):
        qty = Decimal(p[3]) * sets
        j = Decimal(p[4]) * qty
        m = fee * nets[i] / total_net
        n = j + m
        o = (n / qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        pl = qty * o
        rows[i] = {"qty": qty, "j": j, "net": nets[i], "m": m, "n": n,
                   "o": o, "p": pl}
    return rows


def _write_invoice(ws, *, parts=SYNTH_PARTS, sets=SYNTH_SETS,
                   fee=SYNTH_FEE, allocated=False,
                   fee_extra_col=None, fee_relation_bad=False,
                   fake_total_last=False,
                   invoice_no=KIT_INVOICE_NO, kit_no=KIT_NO) -> dict:
    """写发票页，返回需注入的公式缓存值 {A1ref: 文本}。"""
    ws["G6"] = f"INVOICE NO.: {invoice_no}\n\nPRICE EFF DATE: NOV 03, 2026"
    headers = ["Health Care Kit No", "CHN HS Code", "COO", "Part Code",
               None, "Qty/SET", "SET QTY", "Qty", "Unit Price", "T'Price"]
    for col, value in enumerate(headers, 1):
        ws.cell(10, col, value)
    ws["I11"] = "IN USD"
    ws["K11"] = "单件净重"
    ws["L11"] = "总净重"
    ws["Q11"] = "HS"
    ws["R11"] = "中文品名"
    ws["S11"] = "申报要素"

    chain = allocated_chain(parts, sets, fee) if allocated else {}
    cached: dict[str, str] = {}
    amount_total = Decimal("0")
    net_total = Decimal("0")
    row = 12
    last_detail_row = row + len(parts) - 1
    for index, (part_code, hs, coo, qty_per_set, unit_price, unit_weight,
                name, spec) in enumerate(parts):
        qty = Decimal(qty_per_set) * sets
        price = Decimal(unit_price)
        amount = price * qty
        net = Decimal(unit_weight) * qty
        ws.cell(row, 1, kit_no)
        ws.cell(row, 2, hs)
        ws.cell(row, 3, coo)
        ws.cell(row, 4, part_code)
        description = (f"TOTAL SYNTHETIC SEAL KIT {part_code}"
                       if fake_total_last and index == len(parts) - 1
                       else f"SYNTHETIC DESCRIPTION {part_code}")
        ws.cell(row, 5, description)
        ws.cell(row, 6, qty_per_set)
        ws.cell(row, 7, sets)
        if fake_total_last and index == len(parts) - 1:
            # 数量列写非数值文本：TOTAL_CONSISTENCY 的 qty 锚点核对被跳过，
            # 验证器 TOTAL 分类成为吞掉该明细行的唯一防线。
            ws.cell(row, 8, "ON REQUEST")
        else:
            ws.cell(row, 8, int(qty))
        ws.cell(row, 9, float(price))
        ws.cell(row, 10, float(amount))
        ws.cell(row, 11, float(Decimal(unit_weight)))
        ws.cell(row, 12, float(net))
        ws.cell(row, 17, hs)
        ws.cell(row, 18, name)
        ws.cell(row, 19, spec)
        amount_total += amount
        net_total += net
        if allocated:
            c = chain[index]
            ws.cell(row, 13, f"=L{row}/L${last_detail_row + 2}*$J${last_detail_row + 1}")
            ws.cell(row, 14, f"=J{row}+M{row}")
            ws.cell(row, 15, f"=ROUND(N{row}/H{row},2)")
            ws.cell(row, 16, f"=H{row}*O{row}")
            cached[f"M{row}"] = format(c["m"], "f")
            cached[f"N{row}"] = format(c["n"], "f")
            cached[f"O{row}"] = format(c["o"], "f")
            cached[f"P{row}"] = format(c["p"], "f")
        row += 1

    if fee is not None:
        # 费用行：A 列受控 label，H/I/J 为原始数量/单价/金额结构列。
        ws.cell(row, 1, "APPLY TO CUTOMS CHARGE")
        if fee_relation_bad:
            ws.cell(row, 8, 2)
            ws.cell(row, 9, 3.0)
            ws.cell(row, 10, float(fee))          # 2×3 ≠ fee
        else:
            ws.cell(row, 8, 1)
            ws.cell(row, 9, float(fee))
            ws.cell(row, 10, float(fee))
        if fee_extra_col is not None:
            col, text = fee_extra_col
            ws.cell(row, col, text)               # label/金额之外的未知内容
        amount_total += fee
        row += 1
    if not fake_total_last:
        ws.cell(row, 1, "TOTAL AMOUNT (IN WORDS): SAY SYNTHETIC US DOLLARS")
        ws.cell(row, 10, float(amount_total))
        ws.cell(row, 12, float(net_total))
    return cached


def _write_packing(ws, *, parts=SYNTH_PARTS, sets=SYNTH_SETS,
                   kit_no=KIT_NO, order_code=ORDER_CODE, mso=MSO,
                   serial=SERIAL) -> None:
    headers = ["KIT", "PO", "Order Code", "MSO", "Machine Model",
               "Machine Serial No", "QTY", "Packages", None,
               "Dimension", "Weight"]
    for col, value in enumerate(headers, 1):
        ws.cell(8, col, value)
    ws.cell(9, 1, kit_no)
    ws.cell(9, 2, "SYN-PO-E4-0001")
    ws.cell(9, 3, order_code)
    ws.cell(9, 4, mso)
    ws.cell(9, 5, MODEL)
    ws.cell(9, 6, serial)
    ws.cell(9, 7, sets)
    ws.cell(9, 8, SYNTH_PACKAGES)
    ws.cell(9, 11, float(BASE_GROSS))
    ws.cell(10, 1, "TARE WEIGHT")
    ws.cell(10, 11, float(TARE))
    gross = BASE_GROSS + TARE
    ws.cell(11, 1, "TOTAL")
    ws.cell(11, 7, sets)
    ws.cell(11, 8, SYNTH_PACKAGES)
    ws.cell(11, 11, float(gross))

    row = 13
    ws.cell(row, 1, "Every kit list is as below:")
    row += 1
    lower = ["Kit No", "Machine Model", "Event/ part description",
             "CHN HS Code", "COO", "Part Code", None, "QTY/SET", "SET QTY",
             "TOTAL QTY", "NET WEIGHT"]
    for col, value in enumerate(lower, 1):
        ws.cell(row, col, value)
    row += 1
    qty_total = Decimal("0")
    net_total = Decimal("0")
    for part_code, hs, coo, qty_per_set, _p, unit_weight, _n, _s in parts:
        qty = Decimal(qty_per_set) * sets
        net = Decimal(unit_weight) * qty
        ws.cell(row, 1, kit_no)
        ws.cell(row, 2, MODEL)
        ws.cell(row, 3, "Maintenance 500H")
        ws.cell(row, 4, hs)
        ws.cell(row, 5, coo)
        ws.cell(row, 6, part_code)
        ws.cell(row, 8, qty_per_set)
        ws.cell(row, 9, sets)
        ws.cell(row, 10, int(qty))
        ws.cell(row, 11, float(net))
        qty_total += qty
        net_total += net
        row += 1
    ws.cell(row, 1, "TOTAL")
    ws.cell(row, 10, float(qty_total))
    ws.cell(row, 11, float(net_total))


def _inject_cached_values(path: Path, sheet_title: str,
                          cached: dict[str, str]) -> None:
    """把公式缓存值写入 xlsx（与真实 Excel 的 <c><f/><v/></c> 结构一致）。"""
    ns_rel = ("http://schemas.openxmlformats.org/officeDocument/2006/"
              "relationships")
    with zipfile.ZipFile(path) as zf:
        payload = {name: zf.read(name) for name in zf.namelist()}
    import xml.etree.ElementTree as ET
    rel_targets = {rel.get("Id"): rel.get("Target")
                   for rel in ET.fromstring(
                       payload["xl/_rels/workbook.xml.rels"])}
    sheets = ET.fromstring(payload["xl/workbook.xml"]).find(
        "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}sheets")
    sheet_target = None
    for sheet in sheets:
        if sheet.get("name") == sheet_title:
            target = rel_targets[sheet.get(f"{{{ns_rel}}}id")].lstrip("/")
            sheet_target = target if target.startswith("xl/") \
                else "xl/" + target
            break
    assert sheet_target, f"sheet {sheet_title!r} not found"
    xml_text = payload[sheet_target].decode("utf-8")
    for ref, value in cached.items():
        pattern = re.compile(
            r'(<c r="' + ref + r'"[^>]*>)(<f[^>]*>.*?</f>)'
            r'(?:<v\s*/>|<v></v>)?(</c>)')
        xml_text, count = pattern.subn(
            lambda m: m.group(1) + m.group(2) + f"<v>{value}</v>"
            + m.group(3), xml_text)
        assert count == 1, f"缓存注入失败：{ref}"
    payload[sheet_target] = xml_text.encode("utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in payload.items():
            zf.writestr(name, data)
    path.write_bytes(buffer.getvalue())


def kit_workbook_bytes(*, parts=SYNTH_PARTS, allocated=False,
                       fee_extra_col=None, fee_relation_bad=False,
                       fake_total_last=False, duplicate_sheet=False,
                       fee=SYNTH_FEE, invoice_no=KIT_INVOICE_NO,
                       kit_no=KIT_NO, order_code=ORDER_CODE, mso=MSO,
                       serial=SERIAL) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Invoice"
    cached = _write_invoice(
        ws, parts=parts, allocated=allocated, fee_extra_col=fee_extra_col,
        fee_relation_bad=fee_relation_bad, fake_total_last=fake_total_last,
        fee=fee, invoice_no=invoice_no, kit_no=kit_no)
    _write_packing(wb.create_sheet("Packing list"), parts=parts, kit_no=kit_no,
                   order_code=order_code, mso=mso, serial=serial)
    cached2: dict = {}
    if duplicate_sheet:
        ws2 = wb.create_sheet("Invoice copy")
        cached2 = _write_invoice(ws2, parts=parts, allocated=allocated,
                                 fee=fee, invoice_no=invoice_no, kit_no=kit_no)
    buffer = io.BytesIO()
    wb.save(buffer)
    if not cached:
        return buffer.getvalue()
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as fh:
        fh.write(buffer.getvalue())
        tmp_path = Path(fh.name)
    try:
        _inject_cached_values(tmp_path, "Invoice", cached)
        if cached2:
            _inject_cached_values(tmp_path, "Invoice copy", cached2)
        return tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)


def kit_mail(*, attachments) -> bytes:
    """attachments: ((filename, bytes), ...)"""
    message = EmailMessage()
    message["From"] = "E4 Tester <tester@example.com>"
    message["To"] = "bot@example.com"
    message["Subject"] = "E4 独立复审合成配件票"
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain="example.com")
    message.set_content("目的国：法国\n\n见附件合成配件发票与箱单。")
    message.add_alternative(
        "<html><body><p>合成配件票，请见附件。</p></body></html>",
        subtype="html")
    for filename, data in attachments:
        maintype, subtype = (
            "application",
            "vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        message.add_attachment(
            data, maintype=maintype, subtype=subtype, filename=filename)
    return message.as_bytes()


RULE_TEMPLATE = {
    "schema_version": 1,
    "candidate_scope_kind": "parts",
    "profile_refs": ["parts_invoice_kit_v1"],
    "field_mappings": [
        {"field": "part_code", "role": "detail",
         "op": {"op": "column",
                "column": {"kind": "header", "text": "Part Code"},
                "rows": {"kind": "after_header", "stop_at": "total"}}},
        {"field": "qty", "role": "detail",
         "op": {"op": "column",
                "column": {"kind": "header", "text": "Qty"},
                "rows": {"kind": "after_header", "stop_at": "total"}}},
        {"field": "unit_price", "role": "detail",
         "op": {"op": "column", "column": {"kind": "index", "index": 15},
                "rows": {"kind": "after_header", "stop_at": "total"}}},
        {"field": "amount", "role": "detail",
         "op": {"op": "column", "column": {"kind": "index", "index": 10},
                "rows": {"kind": "after_header", "stop_at": "total"}}},
    ],
}


def rule_template(*, unit_price_index=15, amount_index=10,
                  unit_price_header=None) -> dict:
    import copy
    template = copy.deepcopy(RULE_TEMPLATE)
    for m in template["field_mappings"]:
        if m["field"] == "unit_price":
            if unit_price_header is not None:
                m["op"]["column"] = {"kind": "header",
                                     "text": unit_price_header}
            else:
                m["op"]["column"]["index"] = unit_price_index
        if m["field"] == "amount":
            m["op"]["column"]["index"] = amount_index
    return template
