"""P4-A5 — coordinator concern 5: displayed source evidence and template
key/hash metadata must be controlled by the real bytes and the candidate's own
scope, not by first-match batch lookup or an unchecked response label.

A5a (end-to-end batch): two tickets in one batch both attach a file named
``invoice.xlsx`` with different bytes and each has a source-cell issue. The
exception page must show each ticket's own file/cell. ``_batch_asset`` takes
the first row by id for the whole batch, so both tickets can be shown the same
sibling file.

A5b (component trust boundary): a fake conversion engine labels a parts-ledger
copy as ``machine_comm`` with a bogus template hash. ``validate_core_response``
accepts both labels without checking them against the bytes actually consumed;
the trace then displays the wrong fixed-template contract and a false
"template changed" warning. No business approval or provenance is forged: the
engine double only supplies a core response shape.
"""
from __future__ import annotations

import hashlib
import io
import sys
import tempfile
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402

from batchkit import mail_table_html  # noqa: E402
from helpers import make_mail  # noqa: E402


def machine_workbook(invoice: str, mso: str, serial: str, amount: float,
                     model: str, row_label: str, net) -> bytes:
    workbook = openpyxl.Workbook()
    ws = workbook.active
    ws.title = "Invoice"
    ws.cell(1, 1, f"INVOICE NO.: {invoice}")
    ws.cell(3, 1, "MODEL")
    ws.cell(3, 2, "MSO#")
    ws.cell(3, 3, "SERIAL#")
    ws.cell(4, 1, model)
    ws.cell(4, 2, mso)
    ws.cell(4, 3, serial)
    ws.cell(6, 1, "TOTAL AMOUNT (IN WORDS): SAY USD ONLY")
    ws.cell(6, 7, amount)
    pl = workbook.create_sheet("Packing list")
    pl.cell(2, 1, "DESCRIPTION OF GOODS")
    pl.cell(2, 2, "QTY")
    pl.cell(2, 3, "NET WEIGHT (KGS)")
    pl.cell(2, 4, "GROSS WEIGHT (KGS)")
    pl.cell(3, 1, row_label)
    pl.cell(3, 2, None)  # missing qty -> deterministic preview issue
    pl.cell(3, 3, net)
    pl.cell(3, 4, 110)
    pl.cell(4, 1, "TOTAL")
    pl.cell(4, 2, 1)
    pl.cell(4, 3, 100)
    pl.cell(4, 4, 110)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def evidence_mismatch(service, batch_id: str, preview: dict) -> dict:
    assets = [item for item in service.batches.assets(batch_id)
              if item["filename"] == "invoice.xlsx"]
    by_sha = {item["sha256"]: item for item in assets}
    first = sorted(assets, key=lambda item: item["id"])[0]
    rows = []
    for candidate in preview["candidates"]:
        own_label = str((candidate.get("weight_rows") or [{}])[0]
                        .get("description") or "")
        own_sha = str((candidate.get("source_refs") or [{}])[0].get("sha256")
                      or "")
        review = service.review_trace.candidate_review(
            batch_id, candidate["candidate_id"])
        for evidence in review["issue_evidence"]:
            file_info = evidence.get("file") or {}
            rows.append({
                "candidate": candidate["candidate_id"],
                "own_weight_row_label": own_label,
                "own_source_sha256": own_sha,
                "issue_code": evidence.get("issue_code"),
                "displayed_file_sha256": file_info.get("sha256"),
                "displayed_cell_raw": (evidence.get("cell") or {}).get("raw"),
                "displayed_cell": (evidence.get("source") or {}).get("cell"),
                "matches_own_file": (file_info.get("sha256") == own_sha),
            })
    return {
        "assets": [{"id": item["id"], "sha256": item["sha256"]}
                   for item in assets],
        "first_by_id": first["id"],
        "first_by_id_sha256": first["sha256"],
        "evidence_rows": rows,
        "any_candidate_shown_sibling_file": any(
            row["displayed_file_sha256"] == first["sha256"]
            and not row["matches_own_file"] for row in rows),
    }


class MislabelEngine:
    """Engine double returning a real parts-ledger copy with wrong template labels."""

    def __init__(self, *, template_key: str, template_sha256: str):
        self.template_key = template_key
        self.template_sha256 = template_sha256

    def process_job(self, request):  # noqa: ANN001
        output_dir = Path(request["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        template = lib.REPO / "templates" / "parts_ledger.xlsx"
        workbook = openpyxl.load_workbook(template)
        sheet = workbook["导入模板"]
        sheet["B6"] = "SYN-LABEL-001"
        sheet["D6"] = 2
        target = output_dir / "出口台账表体.xlsx"
        workbook.save(target)
        workbook.close()
        data = target.read_bytes()
        return {
            "status": "ready",
            "kind": "parts",
            "records": [{"record_key": "SYN-LABEL-001", "part_code": "SYN-LABEL-001"}],
            "issues": [],
            "artifacts": [{
                "path": str(target),
                "filename": "出口台账表体.xlsx",
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data),
                "kind": "parts_ledger",
                "template": self.template_key,
                "template_sha256": self.template_sha256,
            }],
            "provenance": [{
                "record_key": "SYN-LABEL-001",
                "field": "part_code",
                "value": "SYN-LABEL-001",
                "row_index": 0,
                "source": {"type": "mail_text", "message_id": "<a5b@example.com>",
                           "row": 2},
            }, {
                "record_key": "SYN-LABEL-001",
                "field": "qty",
                "value": 2,
                "row_index": 0,
                "source": {"type": "mail_text", "message_id": "<a5b@example.com>",
                           "row": 2},
            }],
            "business_identity": "SYN-LABEL-001",
            "content_hash": "a5b-content-hash",
            "layout": {},
        }


def main() -> int:
    # ---------------- A5a: cross-candidate source evidence ----------------
    tmp = Path(tempfile.mkdtemp(prefix="p4-a5a-"))
    service = lib.new_service(tmp)
    observed_a: dict = {}
    try:
        a_bytes = machine_workbook("INV-A", "MSOA1", "S000001", 1000,
                                   "TESTMODEL", "AUDIT-A-ROW", 100)
        b_bytes = machine_workbook("INV-B", "MSOB1", "S000002", 2000,
                                   "TESTMODEL", "AUDIT-B-ROW", 200)
        mail = make_mail(
            subject="两票整机发票（同名附件）", text="见附件",
            html=mail_table_html([("MSOA1", "S000001", 1000),
                                  ("MSOB1", "S000002", 2000)]),
            attachments=(("invoice.xlsx", a_bytes),
                         ("invoice.xlsx", b_bytes)))
        imported = service.batches.import_eml_bytes(
            mail, filename="two-same-name.eml", actor="audit")
        batch_id = imported["batch"]["id"]
        preview = imported["preview"]
        observed_a["batch"] = {
            "batch_id": batch_id,
            "batch_ready": preview.get("batch_ready"),
            "candidates": len(preview.get("candidates") or []),
            "mail_sha_a": hashlib.sha256(a_bytes).hexdigest(),
            "mail_sha_b": hashlib.sha256(b_bytes).hexdigest(),
        }
        observed_a["evidence"] = evidence_mismatch(service, batch_id, preview)
        mismatch = observed_a["evidence"]["any_candidate_shown_sibling_file"]
        # Web evidence for the most affected candidate.
        affected = next(
            (row for row in observed_a["evidence"]["evidence_rows"]
             if not row["matches_own_file"]), None)
        if affected is not None:
            with lib.client_for(service) as client:
                page = client.get(
                    f"/batches/{batch_id}/review?candidate={affected['candidate']}")
                observed_a["review_page"] = {
                    "status_code": page.status_code,
                    "shows_sibling_label": str(
                        observed_a["evidence"]["evidence_rows"][0]
                        ["displayed_cell_raw"]) in page.text,
                    "contains_A_label": "AUDIT-A-ROW" in page.text,
                    "contains_B_label": "AUDIT-B-ROW" in page.text,
                }
    finally:
        service.close()

    # ---------------- A5b: unchecked template key/hash label ----------------
    tmp_b = Path(tempfile.mkdtemp(prefix="p4-a5b-"))
    real_parts_sha = hashlib.sha256(
        (lib.REPO / "templates" / "parts_ledger.xlsx").read_bytes()).hexdigest()
    real_comm_sha = hashlib.sha256(
        (lib.REPO / "templates" / "machine_comm.xlsx").read_bytes()).hexdigest()
    observed_b: dict = {}
    services = []
    try:
        for label, (template_key, template_sha) in {
            "bogus_hash": ("parts_ledger", "0" * 64),
            "wrong_key": ("machine_comm", real_comm_sha),
        }.items():
            engine = MislabelEngine(template_key=template_key,
                                    template_sha256=template_sha)
            svc = lib.new_service(tmp_b / label, engine=engine)
            services.append(svc)
            task = svc.submit_offline_sources(
                sender="tester@example.com", kind="parts", destination="多哥",
                source_paths=[lib.parts_workbook(tmp_b / f"{label}.xlsx", [
                    ("SYN-LABEL-001", 2, 10.5, "US", 1.5, 3.0, "8414809090"),
                ])])
            assert task["status"] == "READY_TO_SEND", svc.tasks.issues(task["id"])
            artifact = svc.tasks.artifacts(task["id"])[0]
            info = svc.review_trace._template_info(artifact)
            entry = {
                "accepted_by_app": True,
                "recorded_template_key": artifact.get("template_key"),
                "recorded_template_sha256": artifact.get("template_sha256"),
                "real_parts_template_sha256": real_parts_sha,
                "trace_template": {
                    "key": info.get("key"),
                    "filename": info.get("filename"),
                    "sheet_name": info.get("sheet_name"),
                    "available": info.get("available"),
                    "hash_match": info.get("hash_match"),
                    "recorded_key": info.get("recorded_key"),
                    "reason": info.get("reason") if not info.get("available") else None,
                },
            }
            with lib.client_for(svc, raise_server_exceptions=False) as client:
                overview = client.get(f"/tasks/{task['id']}/trace")
                entry["overview_status"] = overview.status_code
                entry["overview_mentions_changed_template"] = \
                    "当前模板字节已变化" in overview.text
                cell = client.get(
                    f"/tasks/{task['id']}/trace"
                    f"?artifact_id={artifact['id']}&cell=B6")
                entry["cell_status"] = cell.status_code
                entry["cell_error"] = any(
                    marker in cell.text for marker in (
                        "缺少模板工作表", "不在模板契约列映射中",
                        "产物工作簿不可读", "无法识别该产物的模板契约"))
                entry["cell_page_has_chain"] = "追溯链" in cell.text
                if entry["cell_error"]:
                    import re as _re
                    match = _re.search(
                        r"<div class=\"notice warn\">([^<]{1,200})</div>",
                        cell.text)
                    entry["cell_error_text"] = (
                        match.group(1).strip() if match else "見页面")
            observed_b[label] = entry
    finally:
        for svc in services:
            svc.close()

    bogus = observed_b["bogus_hash"]
    wrong = observed_b["wrong_key"]
    fail_a = observed_a["evidence"]["any_candidate_shown_sibling_file"]
    fail_b = (
        bogus["recorded_template_sha256"] == "0" * 64
        and bogus["trace_template"]["hash_match"] is False
        and bogus["overview_mentions_changed_template"]
    )
    results = [
        lib.result(
            "P4-A5a", 5,
            "Exception-page source evidence can show a sibling ticket's "
            "same-named batch asset",
            classification="security_regression",
            expected=(
                "Each ticket's issue evidence is read from that candidate's own "
                "source asset (or the trace refuses when the identity is "
                "ambiguous); files outside the candidate's scope are never "
                "displayed as its evidence."),
            observed=observed_a,
            verdict="FAIL" if fail_a else "PASS",
            notes=(
                "review_trace._batch_asset(batch_id, filename) selects "
                "'ORDER BY id LIMIT 1' across the whole batch and "
                "_issue_evidence never passes a candidate/asset hash. With two "
                "tickets sharing the filename 'invoice.xlsx' but different "
                "bytes, one candidate's WEIGHT_ROW_INCOMPLETE evidence displays "
                "the other candidate's workbook, and the page presents it as "
                "this ticket's original cell (raw value from the sibling file)."),
            evidence=["results/P4-A5.json"],
        ),
        lib.result(
            "P4-A5b", 5,
            "Template key/hash from the core response is recorded unchecked, "
            "then displayed as the artifact's fixed-template contract",
            classification="component_observation",
            expected=(
                "The app verifies the template key belongs to ALL_SPECS and "
                "that template_sha256 is the hash of the template bytes actually "
                "used for this artifact (or marks it unverified); a wrong label "
                "must not become the displayed contract nor a 'template "
                "changed' warning."),
            observed=observed_b,
            verdict="FAIL" if fail_b else "PASS",
            notes=(
                "This is a component trust-boundary probe using an engine "
                "double, not a business rejection. validate_core_response "
                "accepts any string template/template_sha256; application.py "
                "persists it, and review_trace._template_info trusts the "
                "recorded key for the displayed contract and compares the "
                "recorded hash with the *current* template. A parts ledger "
                "labelled machine_comm is therefore shown as machine_comm and "
                "cell tracing fails on the wrong sheet; a bogus hash is "
                "reported as 'the current template bytes changed'. Real core "
                "outputs do produce the correct labels (the writer computes "
                "the hash from the template bytes), so this is a defence-in-"
                "depth gap rather than evidence of corrupted real output."),
            evidence=["results/P4-A5.json"],
        ),
    ]
    lib.dump(results, "P4-A5.json")
    lib.cleanup(tmp)
    lib.cleanup(tmp_b)
    return 0 if not (fail_a or fail_b) else 1


if __name__ == "__main__":
    raise SystemExit(main())
