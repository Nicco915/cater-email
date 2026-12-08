"""Generate stage-3 acceptance variants from approved samples.

Mail (整机, CI&PL .xlsx): new serial/contract/MSO identities; M3-5 changes
destination to Tanzania. Feishu (配件, Care Kit): F1/F2 blank the destination
line so the ticket genuinely needs a Feishu answer; F3 unchanged.
Outputs to stage3-input/ next to this script.
"""
import re
import shutil
import sys
from pathlib import Path

import openpyxl

HERE = Path(__file__).resolve().parent
OUT = HERE / "stage3-input"
P2 = HERE.parent / "phase2-intake"
KIT = HERE.parent / "feishu-intake"

MACHINE = [
    # (src sample, serial, engine, mso, order, contract, dest_to or None, blank_dest)
    ("CI&PL--CQLMIT261026M-1--SEM655D-S5515191.xlsx", "S5515211", "1226S017211", "BHZRA", "SE26171", "CQLMIT261208M-1", None, False),
    ("CI&PL--CQLMIT261026M-2--SEM655D-S5515192.xlsx", "S5515212", "1226S017212", "BHZRB", "SE26172", "CQLMIT261208M-2", None, False),
    ("CI&PL--CQLMIT261026M-3--SEM655D-S5515193.xlsx", "S5515213", "1226S017213", "BHZRC", "SE26173", "CQLMIT261208M-3", None, False),
    ("CI&PL--CQLMIT261026M-4--SEM655D-S5515196.xlsx", "S5515214", "1226S017214", "BHZRD", "SE26174", "CQLMIT261208M-4", None, False),
    ("CI&PL--CQLMIT261026M-5--SEM655D-S5515197.xlsx", "S5515215", "1226S017215", "BHZRE", "SE26175", "CQLMIT261208M-5",
     (("ALMATY,  KAZAKHSTAN", "DAR ES SALAAM, TANZANIA"), ("BY TRUCK.", "BY SEA.")), False),
    ("CI&PL--CQLMIT261026M-6--SEM655D-S5515198.xlsx", "S5515216", "1226S017216", "BHZRF", "SE26176", "CQLMIT261208M-6", None, False),
    # M4 缺件票：附件目的国证据抹除 + 用户正文不写目的国 → 必须提问后补答
    ("CI&PL--CQLMIT261026M-7--SEM655D-S5515199.xlsx", "S5515217", "1226S017217", "BHZRG", "SE26177", "CQLMIT261208M-7", None, True),
]

KITS = [
    # (src dir name, src file glob, out name, blank_destination)
    ("om_x100b7e55019724b0b36e2bf073bd6ed", "*QM30*.xlsx", "F1_QM30_6x922_目的国待确认.xlsx", True),
    ("om_x100b7e5625c508acb05ad471fb68951", "*QM31*.xlsx", "F2_QM31_5x922_目的国待确认.xlsx", True),
    ("om_x100b7e55285b38a4cfcb554b7620f92", "*QM32*.xlsx", "F3_QM32_4x922_目的国明确.xlsx", False),
]

DEST_RE = re.compile(r"SHIPPED FROM .* BY (TRUCK|SEA)\.", re.IGNORECASE)


def transform(path, *, serial, engine, mso, order, contract, dest, blank):
    wb = openpyxl.load_workbook(path)
    snapshot = openpyxl.load_workbook(path, data_only=True)
    contract_base = contract.rsplit("-", 1)[0]
    hits = set()
    for ws in wb.worksheets:
        snap_ws = snapshot[ws.title]
        for row in ws.iter_rows():
            for cell in row:
                v = cell.value
                if isinstance(v, str) and v.startswith("="):
                    # freeze cached result so re-save keeps readable values
                    # (loader # =RIGHT(D19,8) gets the NEW serial below, and
                    # simple refs like gross weight E9='=D9' get the literal)
                    cell.value = snap_ws[cell.coordinate].value
                    hits.add("formula_literal")
                    v = cell.value
                    if v is None:
                        continue
                if not isinstance(v, str):
                    continue
                nv = v
                if serial[1] in nv:  # old serial appears in LOADER # and PIN#
                    nv = nv.replace(serial[1], serial[0])
                    hits.add("serial")
                nv = re.sub(r"(?<!\d)1226S\d+(?!\d)", engine, nv)
                nv = re.sub(r"(?<![A-Z])BHZ[A-Z]{2}(?![A-Z])", mso, nv)
                nv = re.sub(r"(?<!\d)SE2616\d(?!\d)", order, nv)
                nv = nv.replace("CQLMIT261026M", contract_base)
                if blank and DEST_RE.search(nv):
                    nv = DEST_RE.sub("SHIPPED FROM QINGZHOU, CHINA.", nv)
                    hits.add("dest_blank")
                if dest:
                    for old, replacement in dest:
                        if old in nv:
                            nv = nv.replace(old, replacement)
                            hits.add("dest")
                if nv != v:
                    cell.value = nv
    wb.save(path)
    return sorted(hits)


def blank_destination(path):
    wb = openpyxl.load_workbook(path)
    snapshot = openpyxl.load_workbook(path, data_only=True)
    hits = 0
    for ws in wb.worksheets:
        snap_ws = snapshot[ws.title]
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    cell.value = snap_ws[cell.coordinate].value
                if isinstance(cell.value, str) and DEST_RE.search(cell.value):
                    cell.value = DEST_RE.sub("SHIPPED FROM QINGDAO PORT, CHINA.", cell.value)
                    hits += 1
    wb.save(path)
    return hits


def main():
    mail_dir = OUT / "mail"
    feishu_dir = OUT / "feishu"
    mail_dir.mkdir(parents=True, exist_ok=True)
    feishu_dir.mkdir(parents=True, exist_ok=True)

    for src_name, serial, engine, mso, order, contract, dest, blank in MACHINE:
        src = P2 / "mail-f7d244ec9968d571" / "attachments" / src_name
        old_serial = "S" + re.search(r"--SEM655D-(S\d{7})", src_name).group(1)[1:]
        dst = mail_dir / f"CI&PL--{contract}--SEM655D-{serial}.xlsx"
        shutil.copy2(src, dst)
        hits = transform(dst, serial=(serial, old_serial), engine=engine,
                         mso=mso, order=order, contract=contract, dest=dest, blank=blank)
        print(f"mail: {dst.name}  hits={hits}")

    for dir_name, pattern, out_name, blank in KITS:
        src = next((KIT / dir_name / "input").glob(pattern))
        dst = feishu_dir / out_name
        shutil.copy2(src, dst)
        hits = blank_destination(dst) if blank else 0
        print(f"feishu: {dst.name}  dest_blanked_cells={hits}")


if __name__ == "__main__":
    sys.exit(main())
