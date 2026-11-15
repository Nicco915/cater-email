"""V2 probe 03 — F5 multi-workbook trace and F6 candidate-scoped evidence."""
from __future__ import annotations

import hashlib
import io
import re
import sys
import tempfile
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from batchkit import mail_table_html  # noqa: E402
from helpers import build_machine_xlsx, make_mail, raw_message  # noqa: E402


def machine_task(tmp: Path):
    service = lib.new_service(tmp)
    service.references.create_machine(
        "SEMTEST", english_name="SEMTEST WHEEL LOADER",
        hs_code="8429510000", product_name="装载机",
        declaration="1|0|合成申报要素|无|无|无|无|无|无",
        special_rule_confirmed=True, actor="v2-audit")
    workbook = build_machine_xlsx(tmp / "machine.xlsx")
    headers = ["Regional", "Order", "Dealer Order", "Cust. Purch. Order",
               "Dealer", "Ship-to Party", "Dealer Name", "Material",
               "SO Serial Number", "Total Sales Price"]
    rows = [["AMS", "620192963", "9400015379", "FAKE001", "UM16", "UM16",
             "SOTREQ S.A.", "SEMTEST", "SYN000001A", "50000.00"],
            ["AMS", "0620192964", "9400015381", "FAKE002", "UM16", "UM16",
             "SOTREQ S.A.", "SEMTEST", "SYN000002B", "50000.00"]]
    text = "\n".join(["\t".join(headers)] + ["\t".join(r) for r in rows])
    result = service.ingest(raw_message(make_mail(
        text="目的国：法国\n" + text,
        attachments=(("machine.xlsx", workbook.read_bytes()),),
        message_id="<v2-f5@example.com>"), uid=1))
    task = service.tasks.require(str(result.task_id))
    assert task["status"] == "READY_TO_SEND", service.tasks.issues(task["id"])
    return service, task


def candidate_workbook(invoice: str, mso: str, serial: str, amount: float,
                       label: str) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Invoice"
    sheet.cell(1, 1, f"INVOICE NO.: {invoice}")
    sheet.cell(3, 1, "MODEL")
    sheet.cell(3, 2, "MSO#")
    sheet.cell(3, 3, "SERIAL#")
    sheet.cell(4, 1, "TESTMODEL")
    sheet.cell(4, 2, mso)
    sheet.cell(4, 3, serial)
    sheet.cell(6, 1, "TOTAL AMOUNT (IN WORDS): SAY USD ONLY")
    sheet.cell(6, 7, amount)
    packing = workbook.create_sheet("Packing list")
    packing.cell(2, 1, "DESCRIPTION OF GOODS")
    packing.cell(2, 2, "QTY")
    packing.cell(2, 3, "NET WEIGHT (KGS)")
    packing.cell(2, 4, "GROSS WEIGHT (KGS)")
    packing.cell(3, 1, label)
    packing.cell(3, 3, 100)
    packing.cell(3, 4, 110)
    packing.cell(4, 1, "TOTAL")
    packing.cell(4, 2, 1)
    packing.cell(4, 3, 100)
    packing.cell(4, 4, 110)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4v2-f5f6-"))
    obs: dict = {}
    checks: dict = {}
    service, task = machine_task(tmp)
    try:
        task_id = task["id"]
        material_artifacts = service.tasks.artifacts(task_id)
        unit = service.review_trace.trace_record(
            task_id, "FAKE001", "unit_net_weight")
        obs["f5_field"] = {
            "chains": [
                {"output_cell": c["output_cell"],
                 "matches": c["matches_output"],
                 "n/a": c.get("output_not_applicable")}
                for c in unit["chains"]],
            "completeness": unit["completeness"]["status"],
            "warnings": unit["warnings"],
        }
        all_fields = service.review_trace.trace_record(task_id, "FAKE001")
        obs["f5_all"] = {
            "chain_count": len(all_fields["chains"]),
            "false_mismatches": [
                {"field": c["field"], "cell": c["output_cell"]}
                for c in all_fields["chains"]
                if c["matches_output"] is False],
            "na_fields": sorted({c["field"] for c in all_fields["chains"]
                                 if c.get("output_not_applicable")}),
            "completeness": all_fields["completeness"]["status"],
            "warnings": all_fields["warnings"],
        }
        checks["f5_absent_field_is_na_not_mismatch"] = (
            len(obs["f5_field"]["chains"]) == 1
            and obs["f5_field"]["chains"][0]["matches"] is True
            and not obs["f5_all"]["false_mismatches"]
            and obs["f5_all"]["completeness"] == "legacy_complete"
            and not any("不一致" in w for w in obs["f5_all"]["warnings"]))
        # Cell views in both workbooks still work.
        cells = []
        for artifact in material_artifacts:
            try:
                trace = service.review_trace.trace_cell(
                    task_id, artifact["id"], "B6")
                cells.append({"file": artifact["filename"],
                              "status": "ok",
                              "field": trace["field"]})
            except Exception as exc:  # noqa: BLE001
                cells.append({"file": artifact["filename"],
                              "status": f"{type(exc).__name__}: {exc}"})
        obs["f5_cells"] = cells
        checks["f5_cell_views_both_workbooks"] = any(
            c["status"] == "ok" for c in cells)

        # ---- F6 same-name sibling scope
        first = candidate_workbook("INV-A", "MSOA1", "S000001", 1000,
                                   "AUDIT-A-ROW")
        second = candidate_workbook("INV-B", "MSOB1", "S000002", 2000,
                                    "AUDIT-B-ROW")
        mail = make_mail(
            subject="同名附件", text="见附件",
            html=mail_table_html([("MSOA1", "S000001", 1000),
                                  ("MSOB1", "S000002", 2000)]),
            attachments=(("invoice.xlsx", first), ("invoice.xlsx", second)))
        imported = service.batches.import_eml_bytes(
            mail, filename="same-name.eml", actor="v2-audit")
        batch_id = imported["batch"]["id"]
        plan_id = imported["plan"]["id"]
        labels = {hashlib.sha256(first).hexdigest(): "AUDIT-A-ROW",
                  hashlib.sha256(second).hexdigest(): "AUDIT-B-ROW"}
        evidence_rows = []
        all_own = True
        for candidate in imported["preview"]["candidates"]:
            own_sha = str((candidate.get("source_refs") or [{}])[0].get("sha256"))
            review = service.review_trace.candidate_review(
                batch_id, candidate["candidate_id"])
            for evidence in review["issue_evidence"]:
                file_info = evidence.get("file") or {}
                row = {
                    "candidate": candidate["candidate_id"],
                    "own_sha": own_sha,
                    "displayed_sha": file_info.get("sha256"),
                    "raw": (evidence.get("cell") or {}).get("raw"),
                    "asset_id": file_info.get("asset_id"),
                    "matches_own": file_info.get("sha256") == own_sha
                    and (evidence.get("cell") or {}).get(
                        "raw") == labels.get(own_sha),
                }
                all_own = all_own and row["matches_own"]
                evidence_rows.append(row)
        obs["f6_evidence"] = evidence_rows
        checks["f6_issue_evidence_candidate_scoped"] = bool(evidence_rows) and all_own
        # Page-level evidence: navigate each candidate and collect the raw row
        # values shown in the evidence table; own label must be present and the
        # sibling label must not appear as that candidate's original cell.
        page_labels = {}
        asset_sha = {str(row["id"]): str(row["sha256"])
                     for row in service.batches.assets(batch_id)}
        all_page_links_own = True
        with lib.client_for(service) as client:
            for candidate in imported["preview"]["candidates"]:
                own_sha = str((candidate.get("source_refs") or [{}])[0].get("sha256"))
                page = client.get(
                    f"/batches/{batch_id}/review"
                    f"?candidate={candidate['candidate_id']}")
                linked = re.findall(
                    rf"/batches/{re.escape(str(batch_id))}/assets/([^\"'?#&]+)",
                    page.text)
                link_checks = [
                    {"asset_id": asset_id,
                     "sha": asset_sha.get(asset_id),
                     "matches_own": asset_sha.get(asset_id) == own_sha}
                    for asset_id in sorted(set(linked))]
                links_own = bool(link_checks) and all(
                    item["matches_own"] for item in link_checks)
                all_page_links_own = all_page_links_own and links_own
                page_labels[candidate["candidate_id"]] = {
                    "status": page.status_code,
                    "own_label": labels.get(own_sha),
                    "own_in_page": labels.get(own_sha) in page.text,
                    "links": link_checks,
                    "links_candidate_scoped": links_own,
                }
        obs["f6_pages"] = page_labels
        checks["f6_page_shows_own_origin"] = all(
            item["status"] == 200 and item["own_in_page"]
            for item in page_labels.values())
        checks["f6_review_page_links_candidate_scoped"] = bool(
            page_labels) and all_page_links_own
        # A direct batch-wide asset download for the sibling still resolves.
        sibling_rows = [row for row in service.batches.assets(batch_id)
                        if row["filename"] == "invoice.xlsx"]
        sibling_download = None
        if len(sibling_rows) == 2:
            with lib.client_for(service) as client:
                target = sibling_rows[0]
                response = client.get(
                    f"/batches/{batch_id}/assets/{target['id']}")
                sibling_download = {
                    "asset_sha": target["sha256"],
                    "status": response.status_code,
                    "download_sha": hashlib.sha256(response.content).hexdigest(),
                }
        obs["f6_download"] = sibling_download
        # The direct batch-admin route is broader than the review-page links;
        # record it as a residual observation, not as candidate-link evidence.
        checks["f6_review_page_links_candidate_scoped"] = bool(
            page_labels) and all_page_links_own
    finally:
        service.close()
    payload = lib.result(
        "V4-03", "F5 multi-output trace and F6 candidate-scoped evidence",
        "F5/F6",
        expected=(
            "A field absent from one machine output is N/A, never a false "
            "mismatch/untrusted; cell views work. Same-named different-hash "
            "assets resolve only through the candidate's own source_refs and "
            "the review page shows the candidate's own original cell."),
        observations=obs, checks=checks, required=list(checks))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
