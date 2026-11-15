"""V2 probe 02 — F4/F9 structured inputs, mail evidence, merged sources,
reference selection (F10), and input-tamper honesty."""
from __future__ import annotations

import copy
import hashlib
import json
import sys
import tempfile
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402
from helpers import build_machine_xlsx, make_mail, raw_message  # noqa: E402

HEADERS = ["Regional", "Order", "Dealer Order", "Cust. Purch. Order",
           "Dealer", "Ship-to Party", "Dealer Name", "Material",
           "SO Serial Number", "Total Sales Price"]
ROWS = [
    ["AMS", "620192963", "9400015379", "FAKE001", "UM16", "UM16",
     "SOTREQ S.A.", "SEMTEST", "SYN000001A", "50000.00"],
    ["AMS", "0620192964", "9400015381", "FAKE002", "UM16", "UM16",
     "SOTREQ S.A.", "SEMTEST", "SYN000002B", "50000.00"],
]


def text_table() -> str:
    lines = ["\t".join(HEADERS)]
    lines.extend("\t".join(row) for row in ROWS)
    return "\n".join(lines)


def machine_service(tmp: Path):
    service = lib.new_service(tmp)
    service.references.create_machine(
        "SEMTEST", english_name="SEMTEST WHEEL LOADER",
        hs_code="8429510000", product_name="装载机",
        declaration="1|0|合成申报要素|无|无|无|无|无|无",
        special_rule_confirmed=True, actor="v2-audit")
    workbook = build_machine_xlsx(tmp / "machine.xlsx")
    result = service.ingest(raw_message(make_mail(
        text="目的国：法国\n" + text_table(),
        attachments=(("machine.xlsx", workbook.read_bytes()),),
        message_id="<v2-f4-machine@example.com>"), uid=1))
    task = service.tasks.require(str(result.task_id))
    assert task["status"] == "READY_TO_SEND", service.tasks.issues(task["id"])
    return service, task


def _num(value) -> Decimal:
    return Decimal(str(value))


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4v2-f4-"))
    obs: dict = {}
    checks: dict = {}
    service, task = machine_service(tmp)
    try:
        task_id = task["id"]
        unit = service.review_trace.trace_record(
            task_id, "FAKE001", "unit_net_weight")
        chain = unit["chains"][0]
        inputs = chain["source"]["inputs"]
        obs["unit_net_weight"] = {
            "output": chain["output_value"],
            "matches": chain["matches_output"],
            "completeness": unit["completeness"]["status"],
            "operation": chain["source"]["operation"],
            "inputs": [
                {"name": item.get("name"), "value": item.get("value"),
                 "available": item.get("available"),
                 "raw": (item.get("cell") or {}).get("raw"),
                 "cell": (item.get("source") or {}).get("cell"),
                 "sheet": (item.get("source") or {}).get("sheet"),
                 "unit": item.get("unit"),
                 "expected_unit": item.get("expected_unit"),
                 "unit_matches": item.get("unit_matches"),
                 "hash_verified": (item.get("file") or {}).get("hash_verified")}
                for item in inputs],
        }
        net_inputs = {
            item["name"]: item for item in obs["unit_net_weight"]["inputs"]}
        checks["net_inputs_structured_values_and_cells"] = (
            set(net_inputs) == {"net_weight_total", "qty"}
            and str(net_inputs["net_weight_total"]["value"]) == "24000"
            and str(net_inputs["qty"]["value"]) == "2"
            and net_inputs["net_weight_total"]["available"] is True
            and net_inputs["qty"]["available"] is True
            and _num(net_inputs["net_weight_total"]["raw"]) == Decimal("24000")
            and _num(net_inputs["qty"]["raw"]) == Decimal("2")
            and net_inputs["net_weight_total"]["cell"]
            != net_inputs["qty"]["cell"]
            and net_inputs["qty"]["hash_verified"] is True
            and chain["source"]["operation"]["rule"] == "per_unit_net_weight"
            and Decimal(str(chain["output_value"])) == Decimal("12000")
            and unit["completeness"]["status"] == "legacy_complete")
        units = {item["name"]: item.get("unit")
                 for item in obs["unit_net_weight"]["inputs"]}
        checks["net_inputs_units_authoritative"] = (
            str(units.get("net_weight_total", "")).casefold()
            in {"kg", "kgs", "kilogram", "kilograms", "千克", "公斤"}
            and str(units.get("qty", "")).casefold()
            in {"unit", "units", "pc", "pcs", "piece", "pieces", "set",
                "sets", "件", "套"}
            and all(item.get("unit_matches") is True
                    for item in obs["unit_net_weight"]["inputs"]))

        so = service.review_trace.trace_record(task_id, "FAKE001", "so")
        so_chain = next(c for c in so["chains"] if c["output_cell"] is not None)
        so_src = so_chain["source"]
        obs["so"] = {
            "output": so_chain["output_value"],
            "operation": so_src.get("operation"),
            "inputs": so_src.get("inputs"),
            "mail": so_src.get("mail"),
            "completeness": so["completeness"]["status"],
        }
        mail = so_src.get("mail") or {}
        raw_mail = service.db.fetchone(
            "SELECT raw_path, raw_hash FROM mail_messages WHERE task_id = ?",
            (task_id,))
        actual_mail_sha = hashlib.sha256(
            Path(raw_mail["raw_path"]).read_bytes()).hexdigest()
        checks["so_normalization_and_mail_raw"] = (
            so_src["operation"]["before"] == "620192963"
            and so_src["operation"]["after"] == "0620192963"
            and str(so_chain["output_value"]) == "0620192963"
            and (so_src["inputs"][0]["value"] == "620192963")
            and mail.get("fields", {}).get("order") == "620192963"
            and mail.get("hash_verified") is True
            and mail.get("raw_sha256") == actual_mail_sha
            and so["completeness"]["status"] == "legacy_complete")
        checks["so_structured_input_resolved"] = all(
            item.get("available") for item in so_src.get("inputs") or [])

        hs = service.review_trace.trace_record(task_id, "FAKE001", "hs_code")
        hs_chain = next(c for c in hs["chains"] if c["output_cell"] is not None)
        ref = hs_chain["source"].get("reference") or {}
        ref_path = Path(service.config.tasks_dir) / task_id / "v1" / "references.json"
        ref_sha = hashlib.sha256(ref_path.read_bytes()).hexdigest()
        obs["reference"] = {
            "available": ref.get("available"),
            "value": ref.get("value"),
            "value_matches": ref.get("value_matches"),
            "model": ref.get("model"),
            "scope": ref.get("destination_scope"),
            "row_index": ref.get("row_index"),
            "sha256": ref.get("sha256"),
            "path_exists": ref_path.is_file(),
            "path_sha": ref_sha,
            "completeness": hs["completeness"]["status"],
        }
        checks["reference_exact_row_value_and_v_prefix_snapshot"] = (
            ref.get("available") is True
            and ref.get("value") == "8429510000"
            and ref.get("value_matches") is True
            and ref.get("model") == "SEMTEST"
            and ref.get("row_index") == 0
            and ref.get("sha256") == ref_sha
            and hs["completeness"]["status"] == "legacy_complete")

        # Tamper the per-version reference value: must degrade honestly, never
        # load the current DB reference as history.
        original_ref = ref_path.read_bytes()
        payload = json.loads(original_ref.decode("utf-8"))
        for row in payload.get("machines") or []:
            if str(row.get("model")) == "SEMTEST":
                row["hs_code"] = "9999999999"
        ref_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tampered = service.review_trace.trace_record(
            task_id, "FAKE001", "hs_code")
        tampered_chain = next(c for c in tampered["chains"]
                              if c["output_cell"] is not None)
        tampered_ref = tampered_chain["source"].get("reference") or {}
        obs["reference_tamper"] = {
            "available": tampered_chain["source"]["available"],
            "reference": {k: tampered_ref.get(k) for k in
                          ("available", "value", "value_matches", "reason")},
            "completeness": tampered["completeness"]["status"],
        }
        checks["tampered_reference_not_complete_or_current_fallback"] = (
            tampered["completeness"]["status"] != "legacy_complete"
            and tampered_chain["source"]["available"] is False
            and tampered_ref.get("value_matches") is False
            # It shows the per-version snapshot value (tampered), never the
            # current DB value 8429510000 silently loaded as history.
            and tampered_ref.get("value") == "9999999999")
        ref_path.write_bytes(original_ref)

        merged = service.review_trace.trace_record(
            task_id, "FAKE001", "material")
        merged_chain = next(
            (c for c in merged["chains"]
             if (c.get("source") or {}).get("kind") == "merged"),
            merged["chains"][0])
        merged_src = merged_chain["source"]
        obs["merged"] = {
            "kind": merged_src.get("kind"),
            "available": merged_src.get("available"),
            "subchains": [
                {"kind": sub.get("kind"), "available": sub.get("available"),
                 "file": (sub.get("file") or {}).get("filename"),
                 "hash_verified": (sub.get("file") or {}).get("hash_verified"),
                 "mail": bool(sub.get("mail"))}
                for sub in (merged_src.get("merged") or [])],
        }
        checks["merged_sources_structured"] = (
            merged_src.get("kind") == "merged"
            and merged_src.get("available") is True
            and len(merged_src.get("merged") or []) >= 2
            and any(sub.get("mail") for sub in merged_src["merged"])
            and any((sub.get("file") or {}).get("filename")
                    for sub in merged_src["merged"]))

        # The record/field page must actually expand the structured inputs
        # (cell view already does via _trace_chain).
        with lib.client_for(service) as client:
            record_page = client.get(
                f"/tasks/{task_id}/trace"
                "?record_key=FAKE001&field=unit_net_weight")
            cell_page = client.get(
                f"/tasks/{task_id}/trace"
                f"?artifact_id={service.tasks.artifacts(task_id)[0]['id']}"
                "&cell=N6")
        obs["record_view"] = {
            "record_status": record_page.status_code,
            "record_expands_inputs": "net_weight_total" in record_page.text,
            "record_shows_operation": "计算/规范化操作" in record_page.text,
            "cell_expands_inputs": "net_weight_total" in cell_page.text,
        }
        checks["record_view_expands_structured_inputs"] = (
            obs["record_view"]["record_status"] == 200
            and obs["record_view"]["record_expands_inputs"]
            and obs["record_view"]["record_shows_operation"]
            and obs["record_view"]["cell_expands_inputs"])

        # A wrong structured input value must not be treated as complete.
        rows = service.tasks.provenance(task_id, 1)
        modified = copy.deepcopy(rows)
        for row in modified:
            if row.get("field") in {"unit_net_weight", "second_ratio"}:
                source_ref = row.get("source_ref") or {}
                for item in source_ref.get("inputs") or []:
                    if item.get("name") == "qty":
                        item["value"] = "3"
                row["source_ref"] = source_ref
        service.tasks.replace_provenance(task_id, 1, modified)
        bad = service.review_trace.trace_record(
            task_id, "FAKE001", "unit_net_weight")
        bad_chain = bad["chains"][0]
        obs["wrong_input_value"] = {
            "input_values": [
                item.get("value") for item in
                (bad_chain["source"].get("inputs") or [])],
            "input_raw": [
                (item.get("cell") or {}).get("raw")
                for item in (bad_chain["source"].get("inputs") or [])],
            "source_available": bad_chain["source"]["available"],
            "completeness": bad["completeness"]["status"],
            "warnings": bad["warnings"],
        }
        checks["wrong_input_value_not_complete"] = (
            bad["completeness"]["status"] != "legacy_complete"
            and bad_chain["source"]["available"] is False)
        service.tasks.replace_provenance(task_id, 1, rows)

        # Additional declared-input mismatches: unit, blank/wrong cell, wrong
        # mail field, missing/tampered retained mail, wrong type.
        base_rows = rows

        def trace_modified(mutator, field, chain_filter=None):
            modified = copy.deepcopy(base_rows)
            mutator(modified)
            service.tasks.replace_provenance(task_id, 1, modified)
            try:
                result = service.review_trace.trace_record(
                    task_id, "FAKE001", field)
            finally:
                service.tasks.replace_provenance(task_id, 1, base_rows)
            chains = result["chains"]
            if chain_filter:
                chains = [c for c in chains if chain_filter(c)]
            return result, (chains[0] if chains else None)

        def set_net_input(rows_, name, **changes):
            for row in rows_:
                if row.get("field") in {"unit_net_weight", "second_ratio"}:
                    sr = row.get("source_ref") or {}
                    for item in sr.get("inputs") or []:
                        if item.get("name") == name:
                            item.update(changes)
                    row["source_ref"] = sr

        wrong_unit, unit_chain = trace_modified(
            lambda rows_: set_net_input(rows_, "net_weight_total",
                                       unit="WRONG_UNIT"),
            "unit_net_weight")
        obs["wrong_unit"] = {
            "declared_unit": (unit_chain["source"]["inputs"][0].get("unit")
                              if unit_chain else None),
            "available": unit_chain["source"]["available"] if unit_chain else None,
            "completeness": wrong_unit["completeness"]["status"],
        }
        checks["wrong_unit_not_complete"] = bool(
            unit_chain and wrong_unit["completeness"]["status"]
            != "legacy_complete" and unit_chain["source"]["available"] is False)

        # Genuine permitted aliases stay complete; wrong dimension/missing
        # unit cannot be complete and must render in both trace views.
        alias, alias_chain = trace_modified(
            lambda rows_: set_net_input(rows_, "net_weight_total", unit="kgs"),
            "unit_net_weight")
        obs["unit_alias"] = {
            "unit": (alias_chain["source"]["inputs"][0].get("unit")
                     if alias_chain else None),
            "unit_matches": (alias_chain["source"]["inputs"][0].get("unit_matches")
                             if alias_chain else None),
            "completeness": alias["completeness"]["status"],
        }
        checks["unit_alias_valid_complete"] = bool(
            alias_chain and alias["completeness"]["status"] == "legacy_complete"
            and alias_chain["source"]["inputs"][0].get("unit_matches") is True)

        missing_unit, missing_chain = trace_modified(
            lambda rows_: set_net_input(rows_, "net_weight_total", unit=None),
            "unit_net_weight")
        obs["unit_missing"] = {
            "available": missing_chain["source"]["available"] if missing_chain else None,
            "reason": (missing_chain["source"]["inputs"][0].get("reason")
                       if missing_chain else None),
            "completeness": missing_unit["completeness"]["status"],
        }
        checks["unit_missing_not_complete"] = bool(
            missing_chain and missing_chain["source"]["available"] is False
            and missing_unit["completeness"]["status"] != "legacy_complete"
            and "单位" in str(missing_chain["source"]["inputs"][0].get("reason") or ""))

        bad_dim, bad_dim_chain = trace_modified(
            lambda rows_: set_net_input(rows_, "net_weight_total", unit="USD"),
            "unit_net_weight")
        obs["unit_wrong_dimension"] = {
            "available": bad_dim_chain["source"]["available"] if bad_dim_chain else None,
            "reason": (bad_dim_chain["source"]["inputs"][0].get("reason")
                       if bad_dim_chain else None),
            "completeness": bad_dim["completeness"]["status"],
        }
        checks["unit_wrong_dimension_not_complete"] = bool(
            bad_dim_chain and bad_dim_chain["source"]["available"] is False
            and bad_dim["completeness"]["status"] != "legacy_complete"
            and "维度" in str(bad_dim_chain["source"]["inputs"][0].get("reason") or ""))

        # The wrong-unit reason must appear in BOTH record and cell HTML, not
        # only in the API dictionary.
        wrong_page_rows = copy.deepcopy(base_rows)
        set_net_input(wrong_page_rows, "net_weight_total", unit="WRONG_UNIT")
        service.tasks.replace_provenance(task_id, 1, wrong_page_rows)
        try:
            with lib.client_for(service) as client:
                rec_page = client.get(
                    f"/tasks/{task_id}/trace"
                    "?record_key=FAKE001&field=unit_net_weight")
                cell_page = client.get(
                    f"/tasks/{task_id}/trace"
                    f"?artifact_id={service.tasks.artifacts(task_id)[0]['id']}"
                    "&cell=N6")
        finally:
            service.tasks.replace_provenance(task_id, 1, base_rows)
        obs["wrong_unit_pages"] = {
            "record_status": rec_page.status_code,
            "cell_status": cell_page.status_code,
            "record_wrong_unit": "WRONG_UNIT" in rec_page.text,
            "cell_wrong_unit": "WRONG_UNIT" in cell_page.text,
            "record_not_complete": (
                "部分（存在未记录的环节）" in rec_page.text
                or "不可信（哈希/值一致性复核失败）" in rec_page.text),
            "cell_not_complete": (
                "部分（存在未记录的环节）" in cell_page.text
                or "不可信（哈希/值一致性复核失败）" in cell_page.text),
            "record_unit_reason": ("权威维度" in rec_page.text
                                   or "单位" in rec_page.text),
            "cell_unit_reason": ("权威维度" in cell_page.text
                                 or "单位" in cell_page.text),
        }
        checks["wrong_unit_rendered_both_views_not_complete"] = (
            obs["wrong_unit_pages"]["record_status"] == 200
            and obs["wrong_unit_pages"]["cell_status"] == 200
            and obs["wrong_unit_pages"]["record_wrong_unit"]
            and obs["wrong_unit_pages"]["cell_wrong_unit"]
            and obs["wrong_unit_pages"]["record_not_complete"]
            and obs["wrong_unit_pages"]["cell_not_complete"]
            and obs["wrong_unit_pages"]["record_unit_reason"]
            and obs["wrong_unit_pages"]["cell_unit_reason"])

        blank, blank_chain = trace_modified(
            lambda rows_: set_net_input(
                rows_, "net_weight_total", source={
                    "type": "workbook", "filename": "machine.xlsx",
                    "sheet": "PL", "cell": "A1", "row": 1}),
            "unit_net_weight")
        obs["blank_input"] = {
            "source": blank_chain["source"]["locator"] if blank_chain else None,
            "available": blank_chain["source"]["available"] if blank_chain else None,
            "completeness": blank["completeness"]["status"],
        }
        checks["blank_input_not_complete"] = bool(
            blank_chain and blank["completeness"]["status"]
            != "legacy_complete" and blank_chain["source"]["available"] is False)

        wrong_ref, ref_chain = trace_modified(
            lambda rows_: set_net_input(
                rows_, "net_weight_total", source={
                    "type": "workbook", "filename": "machine.xlsx",
                    "sheet": "PL", "cell": "ZZ999", "row": 999}),
            "unit_net_weight")
        obs["wrong_ref"] = {
            "available": ref_chain["source"]["available"] if ref_chain else None,
            "completeness": wrong_ref["completeness"]["status"],
        }
        checks["wrong_ref_not_complete"] = bool(
            ref_chain and wrong_ref["completeness"]["status"]
            != "legacy_complete" and ref_chain["source"]["available"] is False)

        def set_so_field(rows_, field):
            for row in rows_:
                if row.get("field") == "so":
                    sr = row.get("source_ref") or {}
                    for item in sr.get("inputs") or []:
                        if item.get("name") == "order_raw":
                            item.setdefault("source", {})["field"] = field
                    row["source_ref"] = sr

        wrong_mail, mail_chain = trace_modified(
            lambda rows_: set_so_field(rows_, "no_such_field"), "so")
        obs["wrong_mail_field"] = {
            "available": mail_chain["source"]["available"] if mail_chain else None,
            "completeness": wrong_mail["completeness"]["status"],
        }
        checks["wrong_mail_field_not_complete"] = bool(
            mail_chain and wrong_mail["completeness"]["status"]
            != "legacy_complete" and mail_chain["source"]["available"] is False)

        raw_mail = service.db.fetchone(
            "SELECT raw_path FROM mail_messages WHERE task_id = ?",
            (task_id,))
        mail_path = Path(raw_mail["raw_path"])
        mail_original = mail_path.read_bytes()
        mail_path.write_bytes(mail_original + b"tampered")
        try:
            tampered_mail = service.review_trace.trace_record(
                task_id, "FAKE001", "so")
        finally:
            mail_path.write_bytes(mail_original)
        tm_chain = next(c for c in tampered_mail["chains"]
                        if c["output_cell"] is not None)
        obs["tampered_mail"] = {
            "mail": tm_chain["source"].get("mail"),
            "inputs": [
                {"name": item.get("name"),
                 "available": item.get("available"),
                 "reason": item.get("reason")}
                for item in (tm_chain["source"].get("inputs") or [])],
            "completeness": tampered_mail["completeness"]["status"],
            "warnings": tampered_mail["warnings"],
        }
        checks["tampered_mail_not_complete"] = (
            tampered_mail["completeness"]["status"] != "legacy_complete"
            and any("哈希" in str(item.get("reason") or "")
                    or "邮件" in str(item.get("reason") or "")
                    for item in obs["tampered_mail"]["inputs"]))

        # Missing retained mail row is visible and cannot complete.
        mail_path.unlink()
        try:
            missing_mail = service.review_trace.trace_record(
                task_id, "FAKE001", "so")
        finally:
            mail_path.write_bytes(mail_original)
        mm_chain = next(c for c in missing_mail["chains"]
                        if c["output_cell"] is not None)
        obs["missing_mail"] = {
            "inputs": [
                {"name": item.get("name"),
                 "available": item.get("available"),
                 "reason": item.get("reason")}
                for item in (mm_chain["source"].get("inputs") or [])],
            "completeness": missing_mail["completeness"]["status"],
        }
        checks["missing_mail_not_complete"] = (
            missing_mail["completeness"]["status"] != "legacy_complete"
            and any(item.get("available") is False
                    for item in obs["missing_mail"]["inputs"]))

        # Formula cells without a cached result are not evidence of the value.
        formula_ok, formula_reason, _formula_actual = (
            service.review_trace._declared_value_match(
                24000, None, {"formula": True, "cache_present": False}))
        obs["formula_no_cache"] = {
            "matched": formula_ok, "reason": formula_reason,
        }
        checks["formula_without_cache_not_proof"] = (
            formula_ok is False and "缓存" in (formula_reason or ""))

        # Allocated-final metadata must be arithmetically accurate and complete.
        from test_mapping_freeze import (DESTINATION, _run_confirmed,
                                         _stage_alt_rule, kit_mail)
        kit_service = lib.new_service(tmp / "kit")
        try:
            batch_id, plan, key, staged = _stage_alt_rule(
                kit_service, None, None, None, rule_key="v2_allocated_v1",
                unit_price_index=15, mail=kit_mail(allocated=True),
                profile="parts_invoice_kit_v1",
                index_mappings={"amount": 10})
            response, _out = _run_confirmed(
                kit_service, tmp / "kit", staged=staged, batch_id=batch_id,
                plan=plan, key=key)
            assert response["status"] == "ready", response["issues"]
            prov = [row for row in response["provenance"]
                    if row.get("record_key") == "SYN-P001"]
            by_field = {row["field"]: row for row in prov}
            src = by_field["unit_price"]["source"]
            names = [item.get("name") for item in src.get("inputs") or []]
            values = {item.get("name"): item.get("value")
                      for item in src.get("inputs") or []}
            fee_total = sum(
                Decimal(str(item.get("value") or "0"))
                for item in src.get("inputs") or []
                if str(item.get("name")).startswith("fee_line_"))
            net = Decimal(str(values.get("net_weight")))
            total_net = Decimal(str(values.get("total_net")))
            original_total = Decimal(str(values.get("original_line_total")))
            qty = Decimal(str(values.get("qty")))
            expected_fee = (fee_total * net / total_net)
            expected_amended = original_total + expected_fee
            expected_final = expected_amended / qty
            expected_final = expected_final.quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP)
            expected_line = qty * expected_final
            unit_map = {item.get("name"): item.get("unit")
                        for item in src.get("inputs") or []}
            expected_units = {
                "original_unit_price": "CURRENCY",
                "original_line_total": "CURRENCY",
                "qty": "UNITS",
                "net_weight": "KG",
                "total_net": "KG",
                "fee_allocated": "CURRENCY",
                "amended_line_total": "CURRENCY",
                "fee_line_1": "CURRENCY",
            }
            obs["allocated"] = {
                "names": names,
                "values": values,
                "units": unit_map,
                "operation": src.get("operation"),
                "output_fee": by_field["fee_allocated"]["value"],
                "output_amended": by_field["amended_line_total"]["value"],
                "output_final_unit": by_field["final_unit_price"]["value"],
                "output_final_line": by_field["final_line_total"]["value"],
                "expected_fee": str(expected_fee),
                "expected_amended": str(expected_amended),
                "expected_final_unit": str(expected_final),
                "expected_final_line": str(expected_line),
                "original_unit": by_field["original_unit_price"]["value"],
            }
            checks["allocated_final_inputs_arithmetic"] = (
                all(name in names for name in (
                    "original_unit_price", "original_line_total", "qty",
                    "net_weight", "total_net", "fee_allocated",
                    "amended_line_total", "fee_line_1"))
                and src["operation"]["rule"] == "kit_allocated_final_v1"
                and src["operation"]["version"] == 1
                and src["operation"].get("fee_once") is True
                and _num(by_field["fee_allocated"]["value"]) == expected_fee
                and _num(by_field["amended_line_total"]["value"])
                == expected_amended
                and _num(by_field["final_unit_price"]["value"]) == expected_final
                and _num(by_field["final_line_total"]["value"]) == expected_line
                and by_field["original_unit_price"]["value"]
                != by_field["final_unit_price"]["value"]
                and all(item.get("source") for item in src["inputs"]))
            checks["allocated_units_authoritative"] = all(
                str(unit_map.get(name) or "").casefold()
                == expected.casefold()
                for name, expected in expected_units.items())
        finally:
            kit_service.close()
    finally:
        service.close()

    payload = lib.result(
        "V5-02", "F4/F9/F10 structured calculation, mail, merged and "
        "reference provenance", "F4/F9/F10",
        expected=(
            "New machine/parts/allocated results expose every actual input "
            "with correct value/cell/hash and operation; mail evidence is the "
            "retained raw row/hash; reference lookup uses the v-prefixed "
            "immutable snapshot and exact row/value; merged sources are "
            "structured; a wrong input value or tampered reference cannot be "
            "reported complete and never falls back to current references."),
        observations=obs, checks=checks, required=list(checks))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
