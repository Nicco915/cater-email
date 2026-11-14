"""P4-A2 — coordinator concern 3: computed/derived output values must expose
*all* calculation inputs, not one anchor cell plus an explanatory string.

Only the synthetic legacy machine path can currently produce a machine output
(the confirmed-batch mapping profile for machine candidates is not implemented;
see P4-A4). That is enough to observe what the trace does with the core's
``computed`` provenance for the single-unit net weight and with the normalized
SO value.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402

from helpers import build_machine_xlsx, make_mail, raw_message  # noqa: E402

HEADERS = ["Regional", "Order", "Dealer Order", "Cust. Purch. Order",
           "Dealer", "Ship-to Party", "Dealer Name", "Material",
           "SO Serial Number", "Total Sales Price"]
# Row 1 order deliberately has no leading zero: core normalizes SO to add one.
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


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4-a2-"))
    service = lib.new_service(tmp)
    observed: dict = {}
    try:
        service.references.create_machine(
            "SEMTEST", english_name="SEMTEST WHEEL LOADER",
            hs_code="8429510000", product_name="装载机",
            declaration="1|0|合成申报要素|无|无|无|无|无|无",
            special_rule_confirmed=True, actor="audit")
        workbook = build_machine_xlsx(tmp / "machine.xlsx")
        result = service.ingest(raw_message(make_mail(
            text="目的国：法国\n" + text_table(),
            attachments=(("machine.xlsx", workbook.read_bytes()),),
            message_id="<audit-a2@example.com>"), uid=1))
        task_id = str(result.task_id)
        task = service.tasks.require(task_id)
        observed["task"] = {"id": task_id, "status": task["status"],
                           "version": int(task["version"])}
        assert task["status"] == "READY_TO_SEND", service.tasks.issues(task_id)
        artifacts = {item["filename"]: item for item in
                     service.tasks.artifacts(task_id)}
        observed["artifacts"] = sorted(artifacts)

        provenance = service.tasks.provenance(task_id, 1)
        observed["computed_provenance"] = [
            {"field": row["field"], "value": row["value"],
             "source_kind": row["source_kind"], "source_ref": row["source_ref"]}
            for row in provenance
            if row["field"] in {"unit_net_weight", "second_ratio", "so",
                                "machine_price"}
        ]

        # 1. Single-unit net weight: computed as 箱单组净重 ÷ 数量.
        net = service.review_trace.trace_record(
            task_id, "FAKE001", "unit_net_weight")
        net_chain = net["chains"][0]
        observed["record_query"] = {
            "artifacts": [item["artifact"]["filename"]
                          for item in net["artifacts"]],
            "chains": [
                {"output_cell": chain["output_cell"],
                 "output_value": chain["output_value"],
                 "standard_value": chain["standard_value"],
                 "matches_output": chain["matches_output"],
                 "match_note": chain["match_note"]}
                for chain in net["chains"]
            ],
            "warnings": net["warnings"],
            "completeness": net["completeness"],
        }
        observed["unit_net_weight"] = {
            "output_value": net_chain["output_value"],
            "standard_value": net_chain["standard_value"],
            "expected_value": net_chain["expected_value"],
            "matches_output": net_chain["matches_output"],
            "source_kind": net_chain["source"]["kind"],
            "source_available": net_chain["source"]["available"],
            "source_locator": net_chain["source"]["locator"],
            "one_anchor_cell_value": (net_chain["source"].get("cell") or {}).get(
                "raw"),
            "source_file_verified": (net_chain["source"].get("file") or {}).get(
                "hash_verified"),
            "completeness": net["completeness"],
            "structured_input_refs": sorted(
                key for key, value in (net_chain["provenance"].get(
                    "source_ref") or {}).items() if value not in (None, "")),
        }

        # The divisor (packing-list qty) is a real input; is any cell for it
        # listed as a source anywhere in this chain?
        observed["divisor_qty_input_listed"] = any(
            str(cell.get("cell") or "").startswith("M")
            for cell in [net_chain["source"].get("cell") or {}])

        # 2. SO normalization: source cell says "620192963" but output must be
        #    "0620192963". Is the transformation recorded anywhere structured?
        so = service.review_trace.trace_record(task_id, "FAKE001", "so")
        so_chain = next(chain for chain in so["chains"]
                        if chain["output_cell"] is not None)
        observed["so"] = {
            "output_value": so_chain["output_value"],
            "standard_value": so_chain["standard_value"],
            "matches_output": so_chain["matches_output"],
            "normalization": so_chain["normalization"],
            "source_kind": so_chain["source"]["kind"],
            "source_cell_raw": (so_chain["source"].get("cell") or {}).get("raw"),
            "provenance_source_ref": so_chain["provenance"].get("source_ref"),
            "all_chains": [
                {"output_cell": chain["output_cell"],
                 "output_value": chain["output_value"],
                 "matches_output": chain["matches_output"]}
                for chain in so["chains"]
            ],
        }

        # 2b. Reference-sourced fields (machine library): is the exact row
        #     traceable, or only a dataset-level description?
        hs = service.review_trace.trace_record(task_id, "FAKE001", "hs_code")
        hs_chain = next(chain for chain in hs["chains"]
                        if chain["output_cell"] is not None)
        observed["hs_code_reference"] = {
            "output_value": hs_chain["output_value"],
            "source_kind": hs_chain["source"]["kind"],
            "source_available": hs_chain["source"]["available"],
            "source_locator": hs_chain["source"]["locator"],
            "reference": hs_chain["source"].get("reference"),
            "completeness": hs["completeness"]["status"],
        }
        ref_path = (Path(service.config.tasks_dir) / task_id / "v1"
                    / "references.json")
        observed["reference_snapshot_file"] = {
            "actual_path": str(ref_path),
            "exists": ref_path.is_file(),
            "trace_dir_bug": ("review_trace._reference_context builds "
                              "tasks/<id>/<version> without the 'v' prefix"),
        }

        # 3. Completeness logic: it only asks whether the source is "available".
        #    Evaluate with batch-level prerequisites as *labelled placeholders*
        #    to show what the function would return for this same chain. This
        #    is a pure logic evaluation, not a claim that an approval exists.
        template = net["template"]
        artifact = service.tasks.artifacts(task_id)[0]
        logic = service.review_trace._completeness(
            {"applicable": True, "ok": True}, {"origin_kind": "rule"},
            [net_chain], template, artifact, True,
            grid=service.review_trace._output_grid(artifact))
        observed["completeness_with_batch_prereqs_placeholder"] = {
            "status": logic["status"],
            "missing": logic["missing"],
            "disclaimer": ("snapshot/mapping inputs are labelled placeholders "
                           "for a pure function evaluation; no approval was "
                           "created or claimed"),
        }
        observed["output_cells"] = {
            "materials": "N6", "comm": "F3",
        }
        with lib.client_for(service) as client:
            page = client.get(
                f"/tasks/{task_id}/trace?record_key=FAKE001&field=unit_net_weight")
            observed["web_record_status"] = page.status_code
            observed["web_page_mentions"] = {
                "divisor_text": "÷数量" in page.text,
                "qty_cell_M30": "M30" in page.text,
                "normalization_text": "规范化" in page.text,
            }
            cell_page = client.get(
                f"/tasks/{task_id}/trace?artifact_id={artifact['id']}&cell=N6")
            observed["web_cell_status"] = cell_page.status_code
    finally:
        service.close()

    # Finding A2: the calculated value is labelled traceable while the divisor
    # input cell is not listed and the batch completeness function would say
    # "complete" for the same chain.
    computed_gap = (
        not observed["divisor_qty_input_listed"]
        and observed["unit_net_weight"]["source_kind"] == "computed"
        and observed["completeness_with_batch_prereqs_placeholder"]["status"]
        == "complete"
    )
    # Finding A2b: a record query spanning the machine task's two output
    # workbooks compares the field against the workbook where it does not
    # exist, then reports a value mismatch and "untrusted".
    false_mismatch = any(
        chain["output_cell"] is None and chain["matches_output"] is False
        for chain in observed["record_query"]["chains"]
    )
    results = [
        lib.result(
            "P4-A2", 3,
            "Computed machine value exposes one anchor cell + prose; the "
            "quantity input is untraceable yet completeness says complete",
            classification="contract_violation",
            expected=(
                "P4.3: a calculated output value lists every calculation input "
                "as a real source (or explicitly marks the chain partial); one "
                "row-anchor cell plus a Chinese detail string is not full input "
                "provenance."),
            observed=observed,
            verdict="FAIL" if computed_gap else "INCONCLUSIVE",
            notes=(
                "core.reconcile records unit_net_weight as Source(type="
                "'computed', filename/sheet/cell = the packing-list group row "
                "anchor B30, detail='箱单组净重24000÷数量2'). The divisor "
                "quantity is not stored as a source ref; the anchor cell is "
                "blank in this synthetic workbook while the value 12000 comes "
                "from the NET column. review_trace._source_chain marks a "
                "computed source available as long as the anchor is readable, "
                "and _completeness only checks 'available'. SO normalization "
                "('620192963' -> '0620192963') has no normalization record; "
                "its mail_text source also shows only message_id+row, no raw "
                "text."),
            evidence=["results/P4-A2.json"],
        ),
        lib.result(
            "P4-A2c", 3,
            "Reference-machine trace looks up the wrong version directory, so "
            "a saved references.json is reported as missing",
            classification="contract_violation",
            expected=(
                "The reference-source chain shows the per-version reference "
                "snapshot (hash/version) at the path the application actually "
                "writes (tasks/<task>/v<version>/references.json)."),
            observed={
                "reference_snapshot_file": observed["reference_snapshot_file"],
                "trace_reference": observed["hs_code_reference"]["reference"],
                "hs_code_source_locator": observed["hs_code_reference"][
                    "source_locator"],
            },
            verdict="FAIL",
            notes=(
                "review_trace._reference_context builds "
                "Path(config.tasks_dir)/task_id/str(version), while "
                "AppService._version_dir writes tasks/<task>/v<version>. The "
                "real file exists (observed) yet the page says '该版本未保存"
                "参考快照（历史/旧格式）'. The reference-source locator itself "
                "is only '机型库 Sheet1' with no row/cell, so even with the "
                "snapshot the exact reference row is not traceable."),
            evidence=["results/P4-A2.json"],
        ),
        lib.result(
            "P4-A2b", 3,
            "Record trace over a two-workbook machine task invents a value "
            "mismatch and marks a valid task 'untrusted'",
            classification="contract_violation",
            expected=(
                "Field trace compares only the output workbook(s) that contain "
                "the field, or reports 'not present in this artifact'; a "
                "legitimate machine task must not be labelled untrusted."),
            observed={
                "record_key": "FAKE001",
                "field": "unit_net_weight",
                "chains": observed["record_query"]["chains"],
                "warnings": observed["record_query"]["warnings"],
                "completeness": observed["record_query"]["completeness"],
                "so_chains": observed["so"]["all_chains"],
            },
            verdict="FAIL" if false_mismatch else "PASS",
            notes=(
                "trace_record builds targets for every artifact whose key "
                "column matches, then emits a chain for every requested field "
                "against every target. In the 'SEM发运沟通表 上传.xlsx' target "
                "the field has no column, so _field_chain compares output=None "
                "with standard_value='12000' and reports a mismatch; "
                "_completeness turns that into 'untrusted'. Machine tasks "
                "always have two output workbooks, so this affects the normal "
                "machine record trace."),
            evidence=["results/P4-A2.json"],
        ),
    ]
    lib.dump(results, "P4-A2.json")
    lib.cleanup(tmp)
    return 0 if all(item["verdict"] != "FAIL" for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
