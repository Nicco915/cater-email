"""V2 probe 04 — F7 template trust: verified/unverified, no false contract,
and the historical verified-at-execution vs today's template distinction."""
from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_lib as lib  # noqa: E402


class MislabelEngine:
    def __init__(self, *, template_key: str, template_sha: str,
                 mutate_header: bool = False):
        self.template_key = template_key
        self.template_sha = template_sha
        self.mutate_header = mutate_header

    def process_job(self, request):  # noqa: ANN001
        output_dir = Path(request["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        template = (lib.CHECKOUT / "templates" / "parts_ledger.xlsx")
        workbook = openpyxl.load_workbook(template)
        sheet = workbook["导入模板"]
        if self.mutate_header:
            sheet["A1"] = "TAMPERED HEADER"
        sheet["B6"] = "SYN-LABEL-001"
        sheet["D6"] = 2
        target = output_dir / "出口台账表体.xlsx"
        workbook.save(target)
        workbook.close()
        data = target.read_bytes()
        return {
            "status": "ready", "kind": "parts",
            "records": [{"record_key": "SYN-LABEL-001"}],
            "issues": [],
            "artifacts": [{
                "path": str(target), "filename": target.name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data), "kind": "parts_ledger",
                "template": self.template_key,
                "template_sha256": self.template_sha,
            }],
            "provenance": [{
                "record_key": "SYN-LABEL-001", "field": "part_code",
                "value": "SYN-LABEL-001", "row_index": 0,
                "source": {"type": "fixed", "detail": "synthetic"},
            }],
            "business_identity": "SYN-LABEL-001",
            "content_hash": "synthetic-label",
            "layout": {},
        }


def template_sha(name: str) -> str:
    return hashlib.sha256(
        (lib.CHECKOUT / "templates" / name).read_bytes()).hexdigest()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="p4v2-f7-"))
    obs: dict = {}
    checks: dict = {}
    parts_sha = template_sha("parts_ledger.xlsx")
    comm_sha = template_sha("machine_comm.xlsx")

    # ---- real core output: template is verified against current contract
    service = lib.new_service(tmp / "real")
    try:
        task = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[lib.parts_workbook(tmp / "real.xlsx", [
                ("SYN-LABEL-001", 2, 10.5, "US", 1.5, 3.0, "8414809090")])])
        artifact = service.tasks.artifacts(task["id"])[0]
        info = service.review_trace._template_info(artifact)
        trace = service.review_trace.trace_cell(
            task["id"], artifact["id"], "B6")
        obs["real"] = {
            "template_key": artifact.get("template_key"),
            "template_sha256": artifact.get("template_sha256"),
            "template_verified": artifact.get("template_verified"),
            "template_error": artifact.get("template_error"),
            "info": {k: info.get(k) for k in
                     ("available", "verified", "key", "hash_match",
                      "recorded_sha256", "current_sha256")},
            "completeness": trace["completeness"]["status"],
            "recorded_sha_matches_current": (
                artifact.get("template_sha256") == parts_sha),
        }
        checks["real_output_template_verified"] = (
            artifact.get("template_verified") == 1
            and artifact.get("template_sha256") == parts_sha
            and info.get("verified") is True
            and info.get("hash_match") is True
            and trace["completeness"]["status"] == "legacy_complete")
    finally:
        service.close()

    # ---- adversarial labels: never a trusted contract / false change
    variants = {
        "bogus_hash": ("parts_ledger", "0" * 64, False),
        "wrong_key": ("machine_comm", comm_sha, False),
        "unknown_key": ("not_a_template", parts_sha, False),
        "mutated_header": ("parts_ledger", parts_sha, True),
    }
    obs["variants"] = {}
    variants_ok = True
    for name, (key, digest, mutate) in variants.items():
        service = lib.new_service(tmp / name,
                                  engine=MislabelEngine(
                                      template_key=key, template_sha=digest,
                                      mutate_header=mutate))
        try:
            source = tmp / f"{name}.xlsx"
            source.write_bytes(b"synthetic")
            task = service.submit_offline_sources(
                sender="tester@example.com", kind="parts",
                destination="多哥", source_paths=[source])
            artifact = service.tasks.artifacts(task["id"])[0]
            info = service.review_trace._template_info(artifact)
            with lib.client_for(service) as client:
                overview = client.get(f"/tasks/{task['id']}/trace")
                cell = client.get(
                    f"/tasks/{task['id']}/trace"
                    f"?artifact_id={artifact['id']}&cell=B6")
            entry = {
                "template_verified": artifact.get("template_verified"),
                "template_error": artifact.get("template_error"),
                "info": {k: info.get(k) for k in
                         ("available", "verified", "reason", "recorded_key")},
                "overview_status": overview.status_code,
                "false_template_changed": "当前模板字节已变化" in overview.text,
                "contract_shown": "固定模板契约" in overview.text,
                "cell_status": cell.status_code,
                "cell_refused": ("模板标签未通过服务端校验" in cell.text
                                 or "无法识别该产物的固定模板契约" in cell.text
                                 or "追溯链" not in cell.text),
            }
            obs["variants"][name] = entry
            variants_ok = variants_ok and (
                entry["template_verified"] == 0
                and entry["info"]["available"] is False
                and entry["info"]["verified"] is False
                and not entry["false_template_changed"]
                and entry["cell_status"] == 200
                and entry["cell_refused"])
        finally:
            service.close()
    checks["adversarial_labels_unverified_no_false_claim"] = variants_ok

    # ---- current template changes after a verified execution
    service = lib.new_service(tmp / "history")
    try:
        task = service.submit_offline_sources(
            sender="tester@example.com", kind="parts", destination="多哥",
            source_paths=[lib.parts_workbook(tmp / "history.xlsx", [
                ("SYN-LABEL-001", 2, 10.5, "US", 1.5, 3.0, "8414809090")])])
        artifact = service.tasks.artifacts(task["id"])[0]
        old_bytes = Path(artifact["path"]).read_bytes()
        # Replace the template directory used by the trace with an edited copy.
        fake_templates = tmp / "templates-changed"
        fake_templates.mkdir()
        for name in ("parts_ledger.xlsx", "machine_materials.xlsx",
                     "machine_comm.xlsx"):
            shutil.copyfile(lib.CHECKOUT / "templates" / name,
                            fake_templates / name)
        wb = openpyxl.load_workbook(fake_templates / "parts_ledger.xlsx")
        wb["导入模板"]["A1"] = "CURRENT TEMPLATE EDITED"
        wb.save(fake_templates / "parts_ledger.xlsx")
        wb.close()
        import cater.app.engine as engine_mod
        original = engine_mod.ensure_core_templates
        engine_mod.ensure_core_templates = lambda: str(fake_templates)
        try:
            changed = service.review_trace.trace_cell(
                task["id"], artifact["id"], "B6")
        finally:
            engine_mod.ensure_core_templates = original
        obs["history"] = {
            "template": {k: changed["template"].get(k) for k in
                         ("available", "verified", "hash_match",
                          "recorded_sha256", "current_sha256")},
            "completeness": changed["completeness"]["status"],
            "warnings": changed["warnings"],
            "business_output_unchanged": Path(
                artifact["path"]).read_bytes() == old_bytes,
        }
        # Requirement: distinguish verified-at-execution from today's template
        # bytes; do not call the historical provenance/business value corrupt
        # merely because the current template file changed.
        checks["history_current_template_change_not_false_corruption"] = (
            changed["template"].get("verified") is True
            and changed["template"].get("current_drift") is True
            and changed["template"].get("hash_match") is False
            and changed["completeness"]["status"] in {"partial", "legacy_complete"}
            and changed["completeness"]["status"] != "untrusted"
            and obs["history"]["business_output_unchanged"] is True)
        # A real artifact-byte/value tamper remains untrusted even while the
        # current template copy is drifted; drift must not mask corruption.
        artifact_path = Path(artifact["path"])
        tampered_path = tmp / "artifact-tampered.xlsx"
        shutil.copyfile(artifact_path, tampered_path)
        wb2 = openpyxl.load_workbook(tampered_path)
        wb2["导入模板"]["B6"] = "TAMPERED-VALUE"
        wb2.save(tampered_path)
        wb2.close()
        # Point the artifact registration at the tampered copy by using a
        # short-lived copy of the artifact row in memory (no SQL mutation).
        art_tampered = dict(artifact)
        art_tampered["path"] = str(tampered_path)
        art_tampered["sha256"] = hashlib.sha256(
            tampered_path.read_bytes()).hexdigest()
        # The trace cell rejects a different path? Pass a task artifact through
        # a temporary repository row would be SQL. Instead tamper the actual
        # artifact file and restore it in a finally block.
        actual_bytes = artifact_path.read_bytes()
        wb3 = openpyxl.load_workbook(artifact_path)
        wb3["导入模板"]["B6"] = "TAMPERED-VALUE"
        wb3.save(artifact_path)
        wb3.close()
        try:
            corrupt = service.review_trace.trace_cell(
                task["id"], artifact["id"], "B6")
        finally:
            artifact_path.write_bytes(actual_bytes)
        obs["artifact_tamper"] = {
            "status": corrupt["completeness"]["status"],
            "warnings": corrupt["warnings"],
            "artifact_bytes_restored": artifact_path.read_bytes() == actual_bytes,
        }
        checks["artifact_tamper_still_untrusted"] = (
            corrupt["completeness"]["status"] == "untrusted"
            and obs["artifact_tamper"]["artifact_bytes_restored"] is True)
    finally:
        service.close()

    payload = lib.result(
        "V4-04", "F7 template verification and historical/current distinction",
        "F7",
        expected=(
            "Real outputs are template_verified=1 and display the fixed "
            "contract; bogus hash/unknown key/wrong key/mutated header are "
            "unverified with no trusted contract and no false 'template "
            "changed'; a later current-template change is distinguished from "
            "the verified-at-execution artifact instead of calling it corrupt."),
        observations=obs, checks=checks, required=list(checks))
    lib.emit(payload)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
