"""Build supplement reply drafts (业务表补件) for M1/M3/M4.

Rows derive from the approved mail-f7d244ec9968d571 business table with the
stage-3 identities (serial/PIN/engine/MSO/order/invoice). Reply threading
(In-Reply-To/References = group original Message-ID) makes the daemon treat
each as a supplement, not a new task.
"""
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

OUT = Path(__file__).parent / "outbox"
OUT.mkdir(parents=True, exist_ok=True)
P2 = Path(__file__).parents[1] / "phase2-intake"

HEADERS = ["Region", "Order", "Dealer", "Ship-to Party", "Dealer Name",
           "Material", "SO Serial Number", "Total Sales Price", "INVOICE NO.",
           "PIN NO.", "ENGINE NO.", "Cust. Purch. Order", "Dealer Order", "WEIGHT"]

# (group, draft name, subject, new Message-ID suffix, rows: per machine)
GROUPS = [
    ("mail-379cb1577e3ebc6f", "05-M1-补件-业务表.eml", "回复: 转发：CQLMIT261208M 4台SEM655D", "m1-sup", [
        # region, order, dealer, shipto, dealer_name, material, serial, price,
        # invoice, pin, engine, mso, dealer_order, weight
        ["CA", "620191987", "VM37", "VM37", "BORUSAN MAKINA VE GUC SISTEMLERI SA",
         "SEM655D", "S5515211", "38,307.24", "CQLMIT261208M-1", "SEM00655VS5515211",
         "1226S017211", "BHZRA", "SE26171", "17400"],
        ["CA", "620191988", "VM37", "VM37", "BORUSAN MAKINA VE GUC SISTEMLERI SA",
         "SEM655D", "S5515212", "38,307.24", "CQLMIT261208M-2", "SEM00655AS5515212",
         "1226S017212", "BHZRB", "SE26172", "17400"],
        ["CA", "620191989", "VM37", "VM37", "BORUSAN MAKINA VE GUC SISTEMLERI SA",
         "SEM655D", "S5515213", "38,307.24", "CQLMIT261208M-3", "SEM00655LS5515213",
         "1226S017213", "BHZRC", "SE26173", "17400"],
        ["CA", "620191990", "VM37", "VM37", "BORUSAN MAKINA VE GUC SISTEMLERI SA",
         "SEM655D", "S5515214", "38,307.24", "CQLMIT261208M-4", "SEM00655CS5515214",
         "1226S017214", "BHZRD", "SE26174", "17400"],
    ]),
    ("mail-213be22f26b8f1d0", "06-M3-补件-业务表.eml", "回复: 转发：CQLMIT261208M-5/6 两台SEM655D 混合目的国", "m3-sup", [
        ["CA", "620191991", "VM37", "VM37", "BORUSAN MAKINA VE GUC SISTEMLERI SA",
         "SEM655D", "S5515215", "38,021.64", "CQLMIT261208M-5", "SEM00655TS5515215",
         "1226S017215", "BHZRE", "SE26175", "17200"],
        ["CA", "620191992", "VM37", "VM37", "BORUSAN MAKINA VE GUC SISTEMLERI SA",
         "SEM655D", "S5515216", "38,021.64", "CQLMIT261208M-6", "SEM00655PS5515216",
         "1226S017216", "BHZRF", "SE26176", "17200"],
    ]),
    ("mail-5fa43f38f9ba3a91", "07-M4-补件-业务表.eml", "回复: 转发：QM37 整机出口", "m4-sup", [
        ["CA", "620191993", "VM37", "VM37", "BORUSAN MAKINA VE GUC SISTEMLERI SA",
         "SEM655D", "S5515217", "38,021.64", "CQLMIT261208M-7", "SEM00655KS5515217",
         "1226S017217", "BHZRG", "SE26177", "17200"],
    ]),
]

INTRO = "各位，补充整机业务表如下，请查收。"


def table_html(rows):
    head = "".join(f"<th>{h}</th>" for h in HEADERS)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return (f'<table border="1" cellpadding="4" cellspacing="0">'
            f"<tr>{head}</tr>{body}</table>")


for group, name, subject, slug, rows in GROUPS:
    gid = __import__("json").loads(
        (P2 / group / "group.json").read_text(encoding="utf-8"))["message_id"]
    msg = MIMEMultipart("alternative")
    msg["From"] = "nikozhong1995@outlook.com"
    msg["To"] = "caterpi_operation@163.com"
    msg["Subject"] = Header(subject, "utf-8")
    msg["Message-ID"] = f"<stage3-{slug}-20261208@cater.local>"
    msg["In-Reply-To"] = f"<{gid}>"
    msg["References"] = f"<{gid}>"
    msg.attach(MIMEText(INTRO, "plain", "utf-8"))
    msg.attach(MIMEText(f"<html><body><p>{INTRO}</p>{table_html(rows)}</body></html>",
                        "html", "utf-8"))
    out = OUT / name
    out.write_bytes(msg.as_bytes())
    print("draft:", out.name, "| In-Reply-To:", gid[:44] + "...")
