"""A5 主线集成测试共享合成构造器（纯合成，零真实业务数据）。

自 A3/A5 已验收的合成手法移植（docs/synth_common.py 同构布局），不依赖
任何沙盒路径：配件双发票页 Health Care Kit 工作簿（价格页 M/N/O/P 真实
公式 + <v> 缓存，ΣP == ΣJ + fee）、桥接请求 spec、期望最终单价，以及
三张纯合成核心输出模板（parts_ledger / machine_materials / machine_comm，
仅供 CATER_TEMPLATE_DIR 指向的离线测试部署使用，绝非冻结生产模板）。
"""
from __future__ import annotations

import hashlib
import os
import re
import zipfile
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import openpyxl

PRICE_SHEET = "Invoice "
DECL_SHEET = "Invoice  (2)"

PARTS_3 = [
    ("PART-1001", 1, 2, Decimal("100"), Decimal("15")),
    ("PART-1002", 1, 2, Decimal("150"), Decimal("15")),
    ("PART-1003", 2, 2, Decimal("50"), Decimal("7.5")),
]
FEE_3 = Decimal("30")
PARTS_4 = PARTS_3 + [("PART-1004", 1, 1, Decimal("200"), Decimal("10"))]
FEE_4 = Decimal("30")


def _money(value: Decimal) -> str:
    return format(value.normalize(), "f")


def kit_sha(wb_path: Path) -> str:
    return hashlib.sha256(Path(wb_path).read_bytes()).hexdigest()


def _inject_formula_cache(path: Path, cache: dict[str, dict[str, str]]) -> None:
    """向 xlsx 公式单元格注入 <v> 缓存值（不改动公式本身）。"""
    if not cache:
        return
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        workbook_xml = zf.read("xl/workbook.xml").decode("utf-8")
        rels_xml = zf.read("xl/_rels/workbook.xml.rels").decode("utf-8")
        data = {name: zf.read(name) for name in names}
    rid_by_sheet = {}
    for match in re.finditer(r"<sheet\b[^>]*/>", workbook_xml):
        tag = match.group(0)
        name = re.search(r'name="([^"]+)"', tag)
        rid = re.search(r'r:id="(rId\d+)"', tag)
        if name and rid:
            rid_by_sheet[name.group(1)] = rid.group(1)
    target_by_rid = {}
    for match in re.finditer(r"<Relationship\b[^>]*/>", rels_xml):
        tag = match.group(0)
        rid = re.search(r'Id="(rId\d+)"', tag)
        target = re.search(r'Target="([^"]+)"', tag)
        if rid and target:
            target_by_rid[rid.group(1)] = target.group(1)
    for sheet_name, cells in cache.items():
        rid = rid_by_sheet.get(sheet_name)
        if rid is None:
            raise RuntimeError(f"sheet 未找到: {sheet_name!r}")
        target = target_by_rid[rid]
        member = target.lstrip("/")
        if not member.startswith("xl/"):
            member = "xl/" + member
        xml = data[member].decode("utf-8")
        for coord, value in cells.items():
            pattern = re.compile(
                r'(<c r="' + re.escape(coord) + r'"[^>]*>)'
                r'(<f>[^<]*</f>)(?:<v></v>)?(</c>)')
            xml, count = pattern.subn(
                lambda m: m.group(1) + m.group(2)
                + f"<v>{value}</v>" + m.group(3), xml)
            if count != 1:
                raise RuntimeError(
                    f"缓存注入失败：{sheet_name}!{coord} 命中 {count} 次")
        data[member] = xml.encode("utf-8")
    tmp = path.with_suffix(".cache.tmp.xlsx")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in names:
            zf.writestr(name, data[name])
    os.replace(tmp, path)


def build_kit_workbook(
    path: Path,
    *,
    parts=PARTS_4,
    fee=FEE_4,
    first_row: int = 5,
    bl_invoice_no: str = "KIT-2025-OLD9",
    invoice_no: str = "KIT-2026-0001",
) -> None:
    """构造双发票页 Health Care Kit 合成工作簿（与 A3/A5 已验收布局同构）。

    价格页含 M/N/O/P 真实公式 + <v> 缓存（ΣP == ΣJ + fee）；申报页 I/J
    为已分摊最终价；附 Packing list 与含旧票号残留的 BL 页。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    qty = [p[1] * p[2] for p in parts]
    line_total = [p[3] * q for p, q in zip(parts, qty)]
    net = [p[4] * q for p, q in zip(parts, qty)]
    total_net = sum(net)
    fee_alloc = [fee * n / total_net for n in net]
    amended = [j + m for j, m in zip(line_total, fee_alloc)]
    final_price = [(a / q).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                   for a, q in zip(amended, qty)]
    final_total = [fp * q for fp, q in zip(final_price, qty)]
    assert sum(final_total) == sum(line_total) + fee, (
        "合成参数须满足 ΣP == ΣJ + fee")

    n_rows = len(parts)
    header_row = first_row - 2
    label_row = first_row - 1
    fee_row = first_row + n_rows
    total_row = fee_row + 1
    app_header = total_row + 2
    app_rows = (app_header + 1, app_header + 2)
    residue_row = app_header + 3

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = PRICE_SHEET

    def invoice_page(sheet_ws, *, price_page: bool):
        sheet_ws["A1"] = f"INVOICE NO.: {invoice_no}"
        for col, text in (("A", "Health Care Kit No"), ("B", "CHN HS Code"),
                          ("C", "COO"), ("D", "DESCRIPTION OF GOODS"),
                          ("F", "Qty/SET"), ("G", "SET QTY"),
                          ("H", "TOTAL Qty"), ("I", "U'Price"),
                          ("J", "T'Price")):
            sheet_ws[f"{col}{header_row}"] = text
        sheet_ws[f"K{label_row}"] = "单件净重"
        sheet_ws[f"L{label_row}"] = "总净重"
        supp_cols = (("Q", "R", "S") if price_page else ("M", "N", "O"))
        for col, text in zip(supp_cols, ("HS", "中文品名", "申报要素")):
            sheet_ws[f"{col}{header_row}"] = text
        for index, part in enumerate(parts):
            row = first_row + index
            code, qps, sets, unit_price, unit_weight = part
            sheet_ws[f"A{row}"] = "HC-KIT-001"
            sheet_ws[f"B{row}"] = "8413609999"
            sheet_ws[f"C{row}"] = "CN"
            sheet_ws[f"D{row}"] = code
            sheet_ws[f"F{row}"] = qps
            sheet_ws[f"G{row}"] = sets
            sheet_ws[f"H{row}"] = qty[index]
            sheet_ws[f"K{row}"] = unit_weight
            sheet_ws[f"L{row}"] = net[index]
            hs_col, name_col, spec_col = supp_cols
            sheet_ws[f"{hs_col}{row}"] = "8413609999"
            sheet_ws[f"{name_col}{row}"] = f"零件-{code[-4:]}"
            sheet_ws[f"{spec_col}{row}"] = (
                f"SPEC-PRICE-{code}" if price_page else f"SPEC-DECL-{code}")
            if price_page:
                sheet_ws[f"I{row}"] = unit_price
                sheet_ws[f"J{row}"] = line_total[index]
            else:
                sheet_ws[f"I{row}"] = final_price[index]
                sheet_ws[f"J{row}"] = final_total[index]
        if price_page:
            sheet_ws[f"A{fee_row}"] = "APPLY TO CUSTOMS CHARGE"
            sheet_ws[f"J{fee_row}"] = fee
        sheet_ws[f"A{total_row}"] = "TOTAL AMOUNT (IN WORDS)"
        if price_page:
            sheet_ws[f"J{total_row}"] = sum(line_total) + fee
        else:
            sheet_ws[f"J{total_row}"] = sum(final_total)
        sheet_ws[f"L{total_row}"] = total_net
        sheet_ws[f"B{app_header}"] = "Order Code"
        sheet_ws[f"C{app_header}"] = "MSO"
        sheet_ws[f"D{app_header}"] = "Machine Serial No."
        sheet_ws[f"B{app_rows[0]}"] = "PO-001"
        sheet_ws[f"C{app_rows[0]}"] = "MSO-9001"
        sheet_ws[f"D{app_rows[0]}"] = "S5515230"
        sheet_ws[f"B{app_rows[1]}"] = "PO-002"
        sheet_ws[f"C{app_rows[1]}"] = "MSO-9002"
        sheet_ws[f"D{app_rows[1]}"] = "S5515231"
        sheet_ws[f"C{residue_row}"] = "MSO-OLD-RESIDUE"

    invoice_page(ws, price_page=True)
    for index in range(n_rows):
        row = first_row + index
        ws[f"M{row}"] = f"=L{row}/L${total_row}*J${fee_row}"
        ws[f"N{row}"] = f"=J{row}+M{row}"
        ws[f"O{row}"] = f"=ROUND(N{row}/H{row},2)"
        ws[f"P{row}"] = f"=H{row}*O{row}"
    ws[f"P{total_row}"] = sum(final_total)

    ws2 = wb.create_sheet(DECL_SHEET)
    invoice_page(ws2, price_page=False)

    ws3 = wb.create_sheet("Packing list")
    ws3["B2"] = "Kit"
    ws3["G2"] = "QTY"
    ws3["H2"] = "Packages"
    ws3["K2"] = "Weight"
    ws3["B3"] = "HC-KIT-001"
    ws3["G3"] = 2
    ws3["H3"] = 2
    ws3["K3"] = 120
    ws3["B4"] = "HC-KIT-002"
    ws3["G4"] = 2
    ws3["H4"] = 2
    ws3["K4"] = 100
    ws3["A10"] = "TOTAL"
    ws3["G10"] = 4
    ws3["H10"] = 4
    ws3["K10"] = 220
    ws3["B12"] = "Kit No"
    ws3["C12"] = "DESCRIPTION OF GOODS"
    ws3["G12"] = "TOTAL QTY"
    ws3["L12"] = "NET WEIGHT"
    for index, part in enumerate(parts):
        row = 13 + index
        ws3[f"B{row}"] = "HC-KIT-001"
        ws3[f"C{row}"] = part[0]
        ws3[f"G{row}"] = qty[index]
        ws3[f"L{row}"] = net[index]
    parts_total_row = 13 + n_rows
    ws3[f"A{parts_total_row}"] = "TOTAL"
    ws3[f"G{parts_total_row}"] = sum(qty)
    ws3[f"L{parts_total_row}"] = total_net

    ws4 = wb.create_sheet("BL")
    ws4["A1"] = "BILL OF LADING"
    ws4["A3"] = f"INVOICE NO.: {bl_invoice_no}"

    wb.save(path)
    cache = {}
    for index in range(n_rows):
        row = first_row + index
        cache.setdefault(PRICE_SHEET, {}).update({
            f"M{row}": _money(fee_alloc[index]),
            f"N{row}": _money(amended[index]),
            f"O{row}": _money(final_price[index]),
            f"P{row}": _money(final_total[index]),
        })
    _inject_formula_cache(path, cache)


def residue_row_of(n_parts: int, first_row: int = 5) -> int:
    # 与 build_kit_workbook 布局一致：fee=first+n, total=+1,
    # app_header=+2, app_rows=+3 → residue = first_row + n + 6
    return first_row + n_parts + 6


def make_bridge_fields(wb: Path, *, n_parts: int = 4, first_row: int = 5,
                       bl_cell: str = "A3") -> dict:
    """桥接请求的本票审查字段（residues / historical_bl，与合成票布局一致）。"""
    sha = kit_sha(wb)
    residue_row = residue_row_of(n_parts, first_row)
    residues = [{
        "code": "TEMPLATE_RESIDUE_ROWS",
        "decision_mode": "user_confirmed",
        "actor": "op-residue",
        "reason": f"合成验证：确认 {sheet}!C{residue_row} 为模板残留尾行",
        "source_sha256": sha,
        "filename": Path(wb).name,
        "sheet": sheet,
        "cell": f"C{residue_row}",
    } for sheet in (PRICE_SHEET, DECL_SHEET)]
    return {
        "residues": residues,
        "historical_bl": {"fingerprint_verified": True,
                          "filename": Path(wb).name, "sheet": "BL",
                          "cell": bl_cell, "source_sha256": sha},
        "candidate_source": {
            "filename": Path(wb).name,
            "source_sha256": sha,
            "price_sheet": PRICE_SHEET,
            "declaration_sheet": DECL_SHEET,
        },
    }


def expected_final_prices(parts=PARTS_4, fee=FEE_4) -> dict:
    qty = [p[1] * p[2] for p in parts]
    line_total = [p[3] * q for p, q in zip(parts, qty)]
    net = [p[4] * q for p, q in zip(parts, qty)]
    total_net = sum(net)
    fee_alloc = [fee * n / total_net for n in net]
    amended = [j + m for j, m in zip(line_total, fee_alloc)]
    out = {}
    for p, a, q in zip(parts, amended, qty):
        out[p[0]] = (a / q).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return out


def ledger_rows(report: dict, *, n_parts: int = 4) -> list:
    """openpyxl 读回出口台账表体 H/I/V 列并与期望精确比对。"""
    artifact = next(a for a in report.get("artifacts") or []
                    if a.get("filename") == "出口台账表体.xlsx")
    lw = openpyxl.load_workbook(artifact["path"])
    lws = lw.active
    expected = expected_final_prices()
    rows = []
    for r in range(6, 6 + n_parts):
        part_no = lws.cell(r, 2).value
        h_val = lws.cell(r, 8).value
        i_val = lws.cell(r, 9).value
        v_val = lws.cell(r, 22).value
        assert part_no in expected, (r, part_no)
        assert Decimal(str(h_val)) == expected[part_no], (r, h_val)
        assert i_val is None or Decimal(str(i_val)) >= 0
        assert str(v_val) == f"SPEC-DECL-{part_no}", (r, v_val)
        rows.append({"row": r, "part": part_no, "H": h_val, "I": i_val,
                     "V": v_val})
    return rows


# ---------------------------------------------------------------------------
# 纯合成核心输出模板（仅供测试 CATER_TEMPLATE_DIR；绝非冻结生产模板）
# ---------------------------------------------------------------------------

_TEMPLATE_LAYOUT = (
    # (文件名, 工作表名, 受保护表头行数, 数据起始行, 原型行数, 占位表头)
    ("parts_ledger.xlsx", "导入模板", 5, 6, 15,
     ("SYNTHETIC parts ledger template (offline test only)",)),
    ("machine_materials.xlsx", "企业物料", 5, 6, 4,
     ("SYNTHETIC machine materials template (offline test only)",)),
    ("machine_comm.xlsx", "Sheet1", 2, 3, 4,
     ("SYNTHETIC machine comm template (offline test only)",)),
)


def build_synthetic_templates(directory: Path) -> Path:
    """生成三张纯合成核心输出模板并返回目录（CATER_TEMPLATE_DIR 用）。

    布局满足 ``cater.core.ooxml_writer.rewrite_sheet`` 契约：数据区
    [data_start_row, data_start_row + prototype_rows) 每个原型行都作为
    行元素存在（占位单元格写入时剥离、未写到的原型行整行删除），表头区
    受保护逐字节比对。
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for filename, sheet_name, header_rows, data_start, proto_rows, headers \
            in _TEMPLATE_LAYOUT:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = sheet_name
        for r in range(1, header_rows + 1):
            text = headers[r - 1] if r <= len(headers) \
                else f"SYNTHETIC-HEADER-{r}"
            ws.cell(r, 1, text)
        # 原型行：C 列占位（不属于任何写入列 → 写入时剥离、未写到整行删除）
        for r in range(data_start, data_start + proto_rows):
            ws.cell(r, 3, f"PROTO-{r}")
        wb.save(directory / filename)
    return directory
