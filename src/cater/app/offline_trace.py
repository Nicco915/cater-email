"""P4 rework F2 — immutable, explicitly unreleased offline-run trace catalog.

This module is **read-only trace metadata**, never production output:

- ``run-batch-offline --register-trace`` copies the validated offline artifacts
  and the immutable reference snapshot into a per-run directory under
  ``runtime/offline-runs/<run_id>/`` and writes ``manifest.json``. Publication
  is performed by a local registrar closure inside
  ``BatchOfflineRunner.run_task`` after the real core call/validation; there is
  no registry/runner publish method, session, capability, dataclass or factory
  accepting caller-supplied execution facts.
- SQLite rows (``offline_trace_runs`` / ``..._artifacts`` / ``..._provenance``)
  bind task/version/batch/plan/candidate/snapshot/destination/reference,
  the report hash, artifact hashes and the core response's provenance/checks/
  layout/template metadata.
- Nothing is written to ``task_artifacts``, ``tasks``, ``outbox`` or mail;
  task status/version/execution_hold/outbox are verified unchanged before the
  catalog publication. The trace UI labels these runs
  "批次离线执行（挂起，未发布）" and never claims delivered/adopted-output status.

Publication is all-or-nothing: per-attempt staging is atomically renamed under
a serializing SQLite transaction, and final authority checks compare the full
task/version/hold/plan/candidate/snapshot/destination/reference and content
row digests again at that boundary. The manifest binds the complete displayed
trace truth (provenance/checks/layout/destination/reference/artifacts), not
just file bytes, and query verification re-hashes both. Repeating the same run
re-verifies and returns the existing row; corrupt runs are never reported as
success, and changed reports/files/catalog rows are rejected with zero
publication. The catalog root and every run/artifact path are anchored under
the resolved runtime and reject symlink escapes.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .errors import ValidationError
from .reference import ReferenceService
from .response import validate_core_response
from .util import (is_within, sha256_bytes, sha256_file,
                   sha256_text, stored_filename, utc_now)

OFFLINE_RUN_SCHEMA = 1
OFFLINE_LABEL = "批次离线执行（挂起，未发布）"


class OfflineTraceError(ValidationError):
    """离线 trace 注册/查询被拒绝（零 catalog 发布或不可读）。"""


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      default=str, separators=(",", ":"))


def _json(value: Any, default: Any = None) -> Any:
    try:
        return json.loads(value) if value else default
    except (TypeError, ValueError):
        return default


@dataclass
class _OfflineExecution:
    """Read-only snapshot used by the final authority checker.

    This object has no publication method and is not accepted by any registry
    writer. The runner's local closure constructs it from the actual execution.
    """

    token: str
    task_id: str
    task_version: int
    report: dict
    report_bytes: bytes
    normalized: Optional[dict]
    output_dir: Path
    reference_payload: dict
    reference_version: int
    reference_bytes: bytes
    reference_sha: str
    destination: dict
    boundary_before: dict
    boundary_after: dict
    actor: str
    status: str
    artifact_bindings: list
    provenance: list
    issues: list
    layout: dict
    truth: dict
    truth_sha: str
    run_key: str
    run_id: str


class OfflineTraceRegistry:
    def __init__(self, db, config, batches, tasks, logger=None) -> None:
        self.db = db
        self.config = config
        self.batches = batches
        self.tasks = tasks
        self.logger = logger
        self.references = ReferenceService(
            db, logger, tasks_dir=config.tasks_dir)


    # ------------------------------------------------------------------
    # paths / boundaries
    # ------------------------------------------------------------------
    def _runtime_root(self) -> Path:
        return Path(self.config.paths.runtime_dir).resolve()

    def _catalog_root(self, *, create: bool = False) -> Path:
        """Anchor the catalog at the independently resolved runtime root.

        ``runtime/offline-runs`` itself must not be a symlink: otherwise a
        symlinked catalog outside the runtime would make every child pass a
        naive containment check.
        """
        runtime_root = self._runtime_root()
        raw = Path(self.config.paths.runtime_dir) / "offline-runs"
        if raw.is_symlink():
            raise OfflineTraceError("offline-runs 目录是符号链接：拒绝越界")
        if create:
            raw.mkdir(parents=True, exist_ok=True)
        try:
            resolved = raw.resolve()
        except OSError as exc:
            raise OfflineTraceError(f"offline-runs 目录不可解析：{exc}") from exc
        if resolved == runtime_root or not is_within(resolved, runtime_root):
            raise OfflineTraceError("offline-runs 目录不在 runtime 根内：拒绝")
        if resolved.exists() and resolved.is_symlink():
            raise OfflineTraceError("offline-runs 目录是符号链接：拒绝越界")
        return resolved

    def _run_dir(self, run_id: str) -> Path:
        if not re.fullmatch(r"offrun_[0-9a-f]{24}", str(run_id)):
            raise OfflineTraceError("离线运行 ID 格式非法")
        root = self._catalog_root()
        path = (root / str(run_id))
        if path.is_symlink():
            raise OfflineTraceError("离线运行目录是符号链接：拒绝越界")
        try:
            resolved = path.resolve(strict=False)
        except OSError as exc:
            raise OfflineTraceError(f"离线运行目录不可解析：{exc}") from exc
        if not is_within(resolved, root) or resolved == root:
            raise OfflineTraceError("离线运行目录越界：拒绝")
        return resolved

    def boundary(self, task_id: str) -> dict:
        """Capture no-production-change boundary as canonical content digests.

        Counts alone are insufficient (a row can be replaced while the count
        stays equal), so the digest covers the relevant task/version/hold/plan/
        candidate rows plus task_artifacts, field_provenance, outbox and mail
        *contents* and the current reference bytes/version. Publication
        re-computes this inside its serializing transaction.
        """
        task = self.tasks.require(task_id)
        hold_row = self.db.fetchone(
            "SELECT * FROM batch_tasks WHERE task_id = ?", (task_id,))
        hold = self.tasks.batch_hold(task_id) or {}
        batch_id = str(hold.get("batch_id") or "")
        plan_id = str(hold.get("plan_id") or "")
        candidate_key = str(hold.get("candidate_key") or "")
        batch = (self.db.fetchone(
            "SELECT * FROM mail_batches WHERE id = ?", (batch_id,))
            if batch_id else None)
        plan = (self.db.fetchone(
            "SELECT * FROM batch_plan_versions WHERE id = ?", (plan_id,))
            if plan_id else None)
        candidate = (self.db.fetchone(
            "SELECT * FROM batch_candidates WHERE plan_id = ?"
            " AND candidate_key = ?", (plan_id, candidate_key))
            if plan_id and candidate_key else None)
        artifacts = [dict(row) for row in self.db.fetchall(
            "SELECT * FROM task_artifacts WHERE task_id = ?"
            " ORDER BY id", (task_id,))]
        provenance = [dict(row) for row in self.db.fetchall(
            "SELECT * FROM field_provenance WHERE task_id = ?"
            " ORDER BY id", (task_id,))]
        outbox = [dict(row) for row in self.db.fetchall(
            "SELECT * FROM outbox WHERE task_id = ? ORDER BY id", (task_id,))]
        mails = [dict(row) for row in self.db.fetchall(
            "SELECT * FROM mail_messages WHERE task_id = ? ORDER BY id",
            (task_id,))]
        reference_bytes = json.dumps(
            self.references.core_references(), ensure_ascii=False,
            sort_keys=True, default=str).encode("utf-8")
        destination = self.destination(task_id)
        content = {
            "task": dict(task),
            "hold": dict(hold_row) if hold_row else None,
            "batch": dict(batch) if batch else None,
            "plan": dict(plan) if plan else None,
            "candidate": dict(candidate) if candidate else None,
            "artifacts": artifacts,
            "provenance": provenance,
            "outbox": outbox,
            "mails": mails,
            "destination": destination,
            "reference_version": int(self.references.reference_version()),
            "reference_sha256": sha256_bytes(reference_bytes),
        }
        return {
            "task_id": task_id,
            "status": task.get("status"),
            "version": int(task.get("version") or 0),
            "execution_hold": hold_row is not None,
            "batch_id": batch_id,
            "plan_id": plan_id,
            "candidate_key": candidate_key,
            "artifacts": len(artifacts),
            "provenance": len(provenance),
            "outbox": len(outbox),
            "mail": len(mails),
            "reference_version": content["reference_version"],
            "digest": sha256_text(_canonical(content)),
        }

    def destination(self, task_id: str) -> dict:
        """服务器当前的目的国确认（只读），用于注册时独立复核绑定。"""
        from .batch_destinations import BatchDestinationService

        task = self.tasks.require(task_id)
        hold = self.tasks.batch_hold(task_id) or {}
        batch_id = str(hold.get("batch_id") or "")
        if not batch_id:
            raise OfflineTraceError("任务不属于已确认批次，无法绑定目的国")
        data = BatchDestinationService(
            self.db, self.references, self.tasks, self.logger
        ).get_batch_destinations(batch_id)
        row = next(
            (item for item in data.get("rows") or []
             if str(item.get("task_id")) == str(task_id)), None)
        if row is None:
            raise OfflineTraceError("该票不在批次目的国确认列表中")
        alpha3 = str(row.get("destination_alpha3") or "").strip() or None
        name = str(row.get("destination_name") or "").strip() or None
        return {
            "name": name,
            "alpha3": alpha3,
            "revision": int(row.get("revision") or 0),
            "confirmed_by": row.get("confirmed_by"),
            "confirmed_at": row.get("confirmed_at"),
        }

    # ------------------------------------------------------------------
    # server-owned execution context / publication
    # ------------------------------------------------------------------
    @staticmethod
    def _normalized_provenance(row: dict) -> dict:
        source = row.get("source") if isinstance(
            row.get("source"), dict) else None
        source_ref = row.get("source_ref") or source
        return {
            "record_key": row.get("record_key"),
            "field": row.get("field"),
            "value": row.get("value"),
            "source_kind": row.get("source_kind") or (
                source.get("type") if source else None),
            "source_ref": source_ref,
            "mail_id": row.get("mail_id"),
            "row_index": row.get("row_index"),
        }

    @staticmethod
    def _truth(*, task_id: str, task_version: int, batch_id: str,
               plan_id: str, candidate_key: str, snapshot_hash: str,
               status: str, normalized: Optional[dict],
               artifacts: list[dict], provenance: list[dict], issues: list,
               layout: dict, destination: dict, reference_version: int,
               reference_sha: str, report: dict,
               records_count: Optional[int] = None,
               kind: Optional[Any] = None,
               content_hash: Optional[Any] = None,
               business_identity: Optional[Any] = None) -> dict:
        return {
            "task_id": task_id,
            "task_version": int(task_version),
            "batch_id": batch_id,
            "plan_id": plan_id,
            "candidate_key": candidate_key,
            "snapshot_hash": snapshot_hash,
            "status": status,
            "kind": kind if kind is not None
            else (normalized or {}).get("kind"),
            "content_hash": content_hash if content_hash is not None
            else (normalized or {}).get("content_hash"),
            "business_identity": business_identity if business_identity
            is not None else (normalized or {}).get("business_identity"),
            "records_count": (int(records_count)
                              if records_count is not None
                              else len((normalized or {}).get("records") or [])),
            "artifacts": [
                {key: item.get(key) for key in (
                    "key", "filename", "relative_path", "sha256",
                    "size_bytes", "template_key", "template_sha256",
                    "template_verified", "template_error")}
                for item in artifacts
            ],
            "provenance": provenance,
            "issues": issues,
            "layout": layout,
            "destination": destination,
            "reference": {"version": int(reference_version),
                          "sha256": reference_sha},
            "task_status_before": (
                report.get("task_state_before") or {}).get("status"),
            "task_status_after": (
                report.get("task_state_after") or {}).get("status"),
            "execution_hold_before": bool(
                (report.get("task_state_before") or {}).get(
                    "execution_hold")),
            "execution_hold_after": bool(
                (report.get("task_state_after") or {}).get(
                    "execution_hold")),
            "state_unchanged": bool(report.get("state_unchanged")),
        }

    def _report_bytes_check(self, report: dict, report_bytes: bytes) -> dict:
        try:
            report_file = json.loads(report_bytes.decode("utf-8"))
        except Exception as exc:
            raise OfflineTraceError(f"offline_report 不可解析：{exc}") from exc
        for key in ("task_id", "plan_id", "candidate_key", "status",
                    "snapshot", "task_state_before", "task_state_after",
                    "state_unchanged"):
            if report_file.get(key) != report.get(key):
                raise OfflineTraceError(
                    f"offline_report 的 {key} 与本次运行不一致：拒绝发布")
        return report_file

    def _reference_bytes(self, payload: dict) -> bytes:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                          default=str).encode("utf-8")

    def _assert_publish_authority(self, execution: _OfflineExecution) -> None:
        """Recheck every authority binding at the final transaction boundary."""
        task = self.tasks.require(execution.task_id)
        hold = self.tasks.batch_hold(execution.task_id)
        if hold is None:
            raise OfflineTraceError("发布时任务已不处于 execution_hold")
        if int(task.get("version") or 0) != execution.task_version:
            raise OfflineTraceError("发布时任务版本已变化")
        if str(hold.get("batch_id")) != str(
                execution.boundary_before.get("batch_id")):
            raise OfflineTraceError("发布时批次绑定已变化")
        if str(hold.get("plan_id")) != str(
                execution.boundary_before.get("plan_id")):
            raise OfflineTraceError("发布时方案绑定已变化")
        if str(hold.get("candidate_key")) != str(
                execution.boundary_before.get("candidate_key")):
            raise OfflineTraceError("发布时候选绑定已变化")
        batch = self.batches.require_batch(str(hold["batch_id"]))
        plan = self.batches.require_plan(str(hold["plan_id"]))
        if str(plan.get("batch_id")) != str(batch["id"]):
            raise OfflineTraceError("发布时方案不再属于该批次")
        if self.destination(execution.task_id) != execution.destination:
            raise OfflineTraceError("发布时目的国确认已变化")
        current_reference = self._reference_bytes(
            self.references.core_references())
        if int(self.references.reference_version()) != execution.reference_version:
            raise OfflineTraceError("发布时参考版本已变化")
        if current_reference != execution.reference_bytes:
            raise OfflineTraceError("发布时参考字节已变化")
        output_root = execution.output_dir.resolve()
        for item in execution.artifact_bindings:
            source = Path(str(item["_source_path"])).resolve()
            if not is_within(source, output_root):
                raise OfflineTraceError("发布时 artifact 源路径越界")
            if not source.is_file() or sha256_file(source) != item["sha256"]:
                raise OfflineTraceError(
                    f"发布时 artifact 源文件已变化：{item['filename']}")
        report_source = (execution.output_dir / "offline_report.json").resolve()
        if not is_within(report_source, output_root) \
                or not report_source.is_file() \
                or sha256_file(report_source) != sha256_bytes(
                    execution.report_bytes):
            raise OfflineTraceError("发布时离线报告源文件已变化")
        verification = self.batches.verify_batch_task_snapshot(
            execution.task_id)
        if not verification.get("ok"):
            raise OfflineTraceError("发布时确认快照复核失败")
        if str(verification.get("trusted_hash") or "") != str(
                execution.report.get("snapshot", {}).get(
                    "trusted_hash") or ""):
            raise OfflineTraceError("发布时快照哈希已变化")
        current = self.boundary(execution.task_id)
        if current != execution.boundary_before:
            raise OfflineTraceError(
                "发布时任务内容边界已变化（task/version/hold/plan/candidate/"
                "artifacts/provenance/outbox/mail/参考/目的国）：零发布")
        if not execution.report.get("state_unchanged"):
            raise OfflineTraceError("report 声明运行期间状态发生变化")

    @staticmethod
    def _verify_staging(staging: Path, artifacts: list[dict],
                        reference_sha: str, report_sha: str,
                        manifest_sha: str) -> None:
        for item in artifacts:
            path = staging / str(item["relative_path"])
            if not path.is_file() or path.is_symlink() \
                    or sha256_file(path) != str(item["sha256"]):
                raise OfflineTraceError(
                    f"暂存 artifact {item['filename']} 哈希不一致")
        for name, expected in (
                ("references.json", reference_sha),
                ("offline_report.json", report_sha),
                ("manifest.json", manifest_sha)):
            path = staging / name
            if not path.is_file() or path.is_symlink() \
                    or sha256_file(path) != expected:
                raise OfflineTraceError(f"暂存 {name} 哈希不一致")

    # ------------------------------------------------------------------
    # query / verification
    # ------------------------------------------------------------------
    def list_runs(self, task_id: str, version: Optional[int] = None) -> list[dict]:
        clauses = ["task_id = ?"]
        params: list[Any] = [str(task_id)]
        if version is not None:
            clauses.append("task_version = ?")
            params.append(int(version))
        rows = self.db.fetchall(
            "SELECT * FROM offline_trace_runs WHERE " + " AND ".join(clauses)
            + " ORDER BY created_at DESC", params)
        result = []
        for row in rows:
            item = dict(row)
            item["label"] = OFFLINE_LABEL
            item["artifact_count"] = int(self.db.scalar(
                "SELECT COUNT(*) FROM offline_trace_artifacts WHERE run_id = ?",
                (item["id"],)) or 0)
            result.append(item)
        return result

    def _decode(self, row: dict) -> dict:
        item = dict(row)
        for key in ("destination_json", "issues_json", "layout_json",
                    "boundary_before_json", "boundary_after_json"):
            item[key.removesuffix("_json")] = _json(item.pop(key, None), None)
        item["label"] = OFFLINE_LABEL
        return item

    def artifacts(self, run_id: str) -> list[dict]:
        return [dict(row) for row in self.db.fetchall(
            "SELECT * FROM offline_trace_artifacts WHERE run_id = ?"
            " ORDER BY artifact_key", (str(run_id),))]

    def provenance(self, run_id: str) -> list[dict]:
        rows = self.db.fetchall(
            "SELECT * FROM offline_trace_provenance WHERE run_id = ?"
            " ORDER BY id", (str(run_id),))
        result = []
        for row in rows:
            item = dict(row)
            item["value"] = _json(item.pop("value_json", None), None)
            item["source_ref"] = _json(item.pop("source_ref_json", None), None)
            result.append(item)
        return result

    def verify(self, run: dict) -> dict:
        """Re-read manifest, catalog truth and retained bytes.

        The catalog is not trusted just because it was written earlier: every
        query recomputes the full trace-truth digest from the SQLite rows and
        compares it to the manifest before any displayed value is accepted.
        """
        try:
            run_dir = self._run_dir(str(run["id"]))
        except OfflineTraceError as exc:
            return {"ok": False, "error": str(exc)}
        expected_relative = f"offline-runs/{run['id']}"
        if str(run.get("directory_relative_path") or "") != expected_relative:
            return {"ok": False, "error": "运行目录登记与 run_id 不一致"}
        if run_dir.is_symlink():
            return {"ok": False, "error": "运行目录是符号链接：拒绝"}
        manifest_path = run_dir / "manifest.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            return {"ok": False, "error": "manifest.json 缺失或是符号链接"}
        try:
            manifest_bytes = manifest_path.read_bytes()
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": f"manifest 不可读：{exc}"}
        if sha256_bytes(manifest_bytes) != str(run.get("manifest_sha256") or ""):
            return {"ok": False, "error": "manifest 哈希与数据库登记不符"}
        for key in ("run_id", "run_key", "task_id", "task_version",
                    "batch_id", "plan_id", "candidate_key",
                    "source_fingerprint", "snapshot_hash", "status", "kind",
                    "content_hash", "business_identity", "records_count"):
            actual = run.get("id") if key == "run_id" else run.get(key)
            if manifest.get(key) != actual:
                return {"ok": False,
                        "error": f"manifest 的 {key} 与数据库登记不符"}
        report = manifest.get("report") or {}
        report_path = run_dir / str(report.get("filename") or "")
        if report_path.is_symlink() or not is_within(report_path, run_dir) \
                or not report_path.is_file() \
                or sha256_file(report_path) != str(report.get("sha256") or ""):
            return {"ok": False, "error": "offline_report 缺失或哈希不符"}
        reference = manifest.get("reference") or {}
        reference_path = run_dir / str(reference.get("filename") or "")
        if reference_path.is_symlink() or not is_within(
                reference_path, run_dir) or not reference_path.is_file() \
                or sha256_file(reference_path) != str(
                    reference.get("sha256") or ""):
            return {"ok": False, "error": "reference snapshot 缺失或哈希不符"}
        artifacts = self.artifacts(str(run["id"]))
        for artifact in artifacts:
            relative = str(artifact.get("relative_path") or "")
            if not relative or Path(relative).name != relative:
                return {"ok": False, "error": "artifact 相对路径非法"}
            path = run_dir / relative
            if path.is_symlink() or not is_within(path, run_dir) \
                    or not path.is_file() \
                    or sha256_file(path) != str(artifact["sha256"]):
                return {"ok": False,
                        "error": f"artifact {artifact['filename']} 缺失/hash 不符"}

        # Reconstruct the complete displayed truth from catalog rows and bind
        # it to the manifest digest. Artifact file bytes alone are not enough:
        # provenance/checks/layout/destination/boundaries are also covered.
        provenance = [
            self._normalized_provenance(item)
            for item in self.provenance(str(run["id"]))
        ]
        truth_artifacts = [{
            "key": item.get("artifact_key"),
            "filename": item.get("filename"),
            "relative_path": item.get("relative_path"),
            "sha256": item.get("sha256"),
            "size_bytes": item.get("size_bytes"),
            "template_key": item.get("template_key"),
            "template_sha256": item.get("template_sha256"),
            "template_verified": item.get("template_verified"),
            "template_error": item.get("template_error"),
        } for item in artifacts]
        truth = self._truth(
            task_id=str(run["task_id"]),
            task_version=int(run["task_version"]),
            batch_id=str(run["batch_id"]),
            plan_id=str(run["plan_id"]),
            candidate_key=str(run["candidate_key"]),
            snapshot_hash=str(run["snapshot_hash"]),
            status=str(run["status"]), normalized=None,
            artifacts=truth_artifacts, provenance=provenance,
            issues=run.get("issues") or [], layout=run.get("layout") or {},
            destination=run.get("destination") or {},
            reference_version=int(run["reference_version"]),
            reference_sha=str(run["reference_sha256"]),
            report={
                "task_state_before": {
                    "status": run.get("task_status_before"),
                    "execution_hold": bool(run.get("execution_hold_before")),
                },
                "task_state_after": {
                    "status": run.get("task_status_after"),
                    "execution_hold": bool(run.get("execution_hold_after")),
                },
                "state_unchanged": bool(run.get("state_unchanged")),
            },
            records_count=int(run.get("records_count") or 0),
            kind=run.get("kind"), content_hash=run.get("content_hash"),
            business_identity=run.get("business_identity"),
        )
        truth_sha = sha256_text(_canonical(truth))
        if str(manifest.get("trace_truth_sha256") or "") != truth_sha:
            return {"ok": False,
                    "error": "catalog provenance/checks/layout 与 manifest 摘要不符"}
        if manifest.get("trace_truth") != truth:
            return {"ok": False, "error": "catalog truth 与 manifest 不一致"}
        if manifest.get("destination") != (run.get("destination") or {}):
            return {"ok": False, "error": "catalog destination 与 manifest 不符"}
        if manifest.get("boundary_before") != (
                run.get("boundary_before") or {}):
            return {"ok": False, "error": "catalog boundary_before 与 manifest 不符"}
        if manifest.get("boundary_after") != (
                run.get("boundary_after") or {}):
            return {"ok": False, "error": "catalog boundary_after 与 manifest 不符"}
        if manifest.get("report", {}).get("sha256") != run.get(
                "report_sha256"):
            return {"ok": False, "error": "catalog report 哈希与 manifest 不符"}
        if manifest.get("reference", {}).get("version") != run.get(
                "reference_version") or manifest.get("reference", {}).get(
                    "sha256") != run.get("reference_sha256"):
            return {"ok": False, "error": "catalog reference 与 manifest 不符"}
        return {"ok": True, "manifest": manifest, "artifacts": artifacts,
                "reference_path": reference_path, "run_dir": run_dir,
                "truth_sha256": truth_sha}

    def _verified_existing(self, run_id: str, task_id: str,
                           version: int) -> dict:
        run = self.get_run(run_id, task_id=task_id, version=version)
        if not run.get("integrity_ok"):
            raise OfflineTraceError(
                "既有离线运行复核失败，拒绝把损坏的运行报告为成功："
                + str(run.get("integrity_error") or "不可信"))
        task = self.tasks.require(task_id)
        hold = self.tasks.batch_hold(task_id)
        if int(task.get("version") or 0) != int(version) or hold is None:
            raise OfflineTraceError(
                "离线运行的任务/版本所有权已变化：拒绝复用")
        for key in ("batch_id", "plan_id", "candidate_key"):
            if str(hold.get(key) or "") != str(run.get(key) or ""):
                raise OfflineTraceError(
                    "离线运行的批次/方案/候选所有权已变化：拒绝复用")
        return run

    def get_run(self, run_id: str, *, task_id: str, version: int) -> dict:
        row = self.db.fetchone(
            "SELECT * FROM offline_trace_runs WHERE id = ? AND task_id = ?"
            " AND task_version = ?", (str(run_id), str(task_id), int(version)))
        if row is None:
            raise KeyError(run_id)
        run = self._decode(dict(row))
        run["artifacts"] = self.artifacts(run_id)
        run["provenance"] = self.provenance(run_id)
        check = self.verify(run)
        run["integrity_ok"] = bool(check.get("ok"))
        run["integrity_error"] = check.get("error")
        run["_verified"] = check if check.get("ok") else None
        return run

    def _get_by_id(self, run_id: str) -> dict:
        row = self.db.fetchone(
            "SELECT * FROM offline_trace_runs WHERE id = ?", (str(run_id),))
        if row is None:
            raise KeyError(run_id)
        return self._verified_existing(
            str(row["id"]), str(row["task_id"]),
            int(row["task_version"]))

    def artifact_for_trace(self, run: dict, artifact_key: str) -> dict:
        if not run.get("integrity_ok"):
            raise OfflineTraceError(
                run.get("integrity_error") or "离线运行 manifest/文件未通过复核")
        artifact = next(
            (item for item in run["artifacts"]
             if str(item["artifact_key"]) == str(artifact_key)), None)
        if artifact is None:
            raise KeyError(artifact_key)
        run_dir = Path(run["_verified"]["run_dir"])
        path = run_dir / str(artifact["relative_path"])
        if path.is_symlink() or not is_within(path, run_dir) \
                or not path.is_file():
            raise OfflineTraceError("离线 artifact 路径越界或缺失")
        return {
            **artifact,
            "id": None,
            "version": int(run["task_version"]),
            "path": str(path),
            "kind": "offline_trace",
            "offline_run_id": run["id"],
            "artifact_key": artifact["artifact_key"],
            "scope": "offline_run",
        }

    def reference_path(self, run: dict) -> Path:
        if not run.get("integrity_ok"):
            raise OfflineTraceError(
                run.get("integrity_error") or "离线运行 reference 未通过复核")
        return Path(run["_verified"]["reference_path"])
