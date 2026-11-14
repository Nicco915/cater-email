"""P4-A3 — coordinator concern 4: the web trace page accepts ?version= but the
record query chooses the task's *current* version, and the artifact query
chooses the artifact's own version. Both can be shown under a different
version heading.

Setup uses only supported flows: a synthetic parts task v1 (real core), one
technical-failure reprocess to v2 (RETRY_PENDING, no output), then an owner
correction mail (修正：...) that the application auto-applies to v3. v1 keeps
qty=2, v3 output has qty=7. No SQL, no forged approval.
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402

from helpers import make_mail, raw_message  # noqa: E402
from cater.app.engine import CoreProcessEngine, CoreUnavailable  # noqa: E402


class BoomEngine:
    """Deterministic technical failure for the intermediate version only."""

    def process_job(self, request):  # noqa: ANN001
        raise CoreUnavailable("synthetic technical failure for audit A3")


def heading_version(html: str) -> str | None:
    match = re.search(r"任务\s*<span class=\"mono\">[^<]+</span>\s*·\s*v(\d+)",
                      html)
    return match.group(1) if match else None


def displayed_output(html: str) -> list[str]:
    return re.findall(r"<dt>输出值</dt><dd class=\"pre\">([^<]*)</dd>", html)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4-a3-"))
    service = lib.new_service(tmp)
    observed: dict = {}
    try:
        task = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[lib.parts_workbook(tmp / "one.xlsx", [
                ("SYN-AUDIT-001", 2, 10.5, "US", 1.5, 3.0, "8414809090"),
            ])])
        assert task["status"] == "READY_TO_SEND", service.tasks.issues(task["id"])
        task_id = task["id"]
        v1_artifact = service.tasks.artifacts(task_id, 1)[0]

        service.engine = BoomEngine()
        service.reprocess_task(task_id, actor="audit", regenerate_only=True)
        observed["v2"] = {
            "status": service.tasks.require(task_id)["status"],
            "version": service.tasks.require(task_id)["version"],
        }
        service.engine = CoreProcessEngine()
        correction = make_mail(
            sender="tester@example.com",
            subject=f"Re: [CATER {task_id} v2] 配件发票",
            text=f"任务编号：{task_id}\n修正：SYN-AUDIT-001.qty=7",
            message_id="<audit-a3-correction@example.com>")
        ingest = service.ingest(raw_message(correction, uid=2))
        task_now = service.tasks.require(task_id)
        observed["after_correction"] = {
            "ingest_supplement": ingest.supplement,
            "ingest_note": ingest.note,
            "status": task_now["status"],
            "version": task_now["version"],
        }
        assert task_now["status"] == "READY_TO_SEND"
        assert int(task_now["version"]) == 3
        v3_artifact = service.tasks.artifacts(task_id, 3)[0]
        observed["artifacts"] = [
            {"filename": item["filename"], "version": item["version"],
             "id": item["id"]}
            for item in service.tasks.artifacts(task_id)
        ]
        assert v1_artifact["id"] != v3_artifact["id"]

        # 1. Record query with ?version=1: service honours no version at all.
        record = service.review_trace.trace_record(
            task_id, "SYN-AUDIT-001", "qty")
        observed["record_query_direct"] = {
            "trace_version": record["version"],
            "output_values": [chain["output_value"] for chain in record["chains"]],
            "method_signature": "trace_record(task_id, record_key, field) — no version argument",
        }

        with lib.client_for(service) as client:
            v1_page = client.get(
                f"/tasks/{task_id}/trace?version=1"
                f"&record_key=SYN-AUDIT-001&field=qty")
            observed["web_version1_record"] = {
                "status_code": v1_page.status_code,
                "heading_version": heading_version(v1_page.text),
                "displayed_output_values": displayed_output(v1_page.text),
                "note": "v1 output value is 2; v3 output value is 7",
            }

            # 2. Artifact query with a version that does not own the artifact.
            mismatch_a = client.get(
                f"/tasks/{task_id}/trace?version=1"
                f"&artifact_id={v3_artifact['id']}&cell=D6")
            observed["web_version1_with_v3_artifact"] = {
                "status_code": mismatch_a.status_code,
                "heading_version": heading_version(mismatch_a.text),
                "displayed_output_values": displayed_output(mismatch_a.text),
                "artifact_badge": re.search(
                    r"#(\d+)，v(\d+)", mismatch_a.text).groups()
                if re.search(r"#(\d+)，v(\d+)", mismatch_a.text) else None,
            }
            mismatch_b = client.get(
                f"/tasks/{task_id}/trace?version=3"
                f"&artifact_id={v1_artifact['id']}&cell=D6")
            observed["web_version3_with_v1_artifact"] = {
                "status_code": mismatch_b.status_code,
                "heading_version": heading_version(mismatch_b.text),
                "displayed_output_values": displayed_output(mismatch_b.text),
                "artifact_badge": re.search(
                    r"#(\d+)，v(\d+)", mismatch_b.text).groups()
                if re.search(r"#(\d+)，v(\d+)", mismatch_b.text) else None,
            }
            # 3. The correct pairing still works.
            ok = client.get(
                f"/tasks/{task_id}/trace?version=1"
                f"&artifact_id={v1_artifact['id']}&cell=D6")
            observed["web_version1_with_v1_artifact"] = {
                "status_code": ok.status_code,
                "heading_version": heading_version(ok.text),
                "displayed_output_values": displayed_output(ok.text),
            }

            # 4. Overview contract: the version selector does filter artifacts.
            overview_1 = service.review_trace.task_overview(task_id, 1)
            observed["task_overview_version1"] = {
                "version": overview_1["version"],
                "artifact_versions": [item["version"]
                                      for item in overview_1["artifacts"]],
            }
    finally:
        service.close()

    record_wrong = (
        observed["web_version1_record"]["heading_version"] == "1"
        and observed["web_version1_record"]["displayed_output_values"] == ["7"]
    )
    artifact_wrong = (
        observed["web_version1_with_v3_artifact"]["status_code"] == 200
        and observed["web_version1_with_v3_artifact"]["heading_version"] == "1"
        and observed["web_version1_with_v3_artifact"][
            "displayed_output_values"] == ["7"]
    )
    payload = lib.result(
        "P4-A3", 4,
        "?version= is not bound: record queries show the current version's "
        "value and artifact queries accept another version's artifact",
        classification="contract_violation",
        expected=(
            "The trace page binds the requested historical version to the "
            "whole query, or rejects artifact/record requests that do not "
            "belong to it; latest v3 values must never be displayed under the "
            "v1 heading."),
        observed=observed,
        verdict="FAIL" if (record_wrong or artifact_wrong) else "PASS",
        notes=(
            "task_overview(task_id, version) filters artifacts by version, but "
            "trace_record() hard-codes int(task['version']) and trace_cell() "
            "derives the version from the artifact row only. The web route "
            "computes 'version' for the overview and then drops it for both "
            "trace calls (src/cater/app/web/app.py task_trace_page). Observed "
            "on the standard flow: v1 heading, v3 qty=7 displayed."),
        evidence=["results/P4-A3.json"],
    )
    lib.dump(payload, "P4-A3.json")
    lib.cleanup(tmp)
    return 0 if payload["verdict"] != "FAIL" else 1


if __name__ == "__main__":
    raise SystemExit(main())
