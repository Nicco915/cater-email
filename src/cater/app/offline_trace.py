"""P4 rework F2 — immutable, explicitly unreleased offline-run trace catalog.

This module is **read-only trace metadata**, never production output:

- ``run-batch-offline --register-trace`` copies the validated offline artifacts
  and the immutable reference snapshot into a per-run directory under
  ``runtime/offline-runs/<run_id>/`` and writes ``manifest.json``.
- SQLite rows (``offline_trace_runs`` / ``..._artifacts`` / ``..._provenance``)
  bind task/version/batch/plan/candidate/snapshot/destination/reference,
  the report hash, artifact hashes and the core response's provenance/checks/
  layout/template metadata.
- Nothing is written to ``task_artifacts``, ``tasks``, ``outbox`` or mail;
  task status/version/execution_hold/outbox are verified unchanged before the
  catalog publication. The trace UI labels these runs
  "批次离线执行（挂起，未发布）" and never claims delivered/adopted-output status.

Publication is all-or-nothing in SQLite and per-run files are verified against
the manifest on query. Repeating the same run (same bindings/report/artifacts)
returns the existing row; changed reports/files are rejected with zero catalog
publication.
"""
from __future__ import annotations

import json
import os
import shutil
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
    def _root(self) -> Path:
        return (Path(self.config.paths.runtime_dir) / "offline-runs").resolve()

    def _run_dir(self, run_id: str) -> Path:
        return (self._root() / str(run_id)).resolve()

    def boundary(self, task_id: str) -> dict:
        """Capture the no-production-change boundary for a batch task."""
        task = self.tasks.require(task_id)
        hold = self.tasks.batch_hold(task_id) or {}
        return {
            "task_id": task_id,
            "status": task.get("status"),
            "version": int(task.get("version") or 0),
            "execution_hold": bool(hold),
            "batch_id": hold.get("batch_id"),
            "plan_id": hold.get("plan_id"),
            "candidate_key": hold.get("candidate_key"),
            "artifacts": int(self.db.scalar(
                "SELECT COUNT(*) FROM task_artifacts WHERE task_id = ?",
                (task_id,)) or 0),
            "provenance": int(self.db.scalar(
                "SELECT COUNT(*) FROM field_provenance WHERE task_id = ?",
                (task_id,)) or 0),
            "outbox": int(self.db.scalar(
                "SELECT COUNT(*) FROM outbox WHERE task_id = ?",
                (task_id,)) or 0),
            "mail": int(self.db.scalar(
                "SELECT COUNT(*) FROM mail_messages WHERE task_id = ?",
                (task_id,)) or 0),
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
    # publication
    # ------------------------------------------------------------------
    def register(self, *, task_id: str, task_version: int, report: dict,
                 report_bytes: bytes, response: Optional[dict],
                 output_dir: Path, reference_payload: dict,
                 reference_version: int, destination: Any,
                 boundary_before: dict, boundary_after: dict,
                 actor: str) -> dict:
        task_id = str(task_id or "").strip()
        actor = str(actor or "").strip() or "cli-offline"
        if not task_id:
            raise OfflineTraceError("离线 trace 注册缺少 task_id")
        task = self.tasks.require(task_id)
        hold = self.tasks.batch_hold(task_id)
        if hold is None:
            raise OfflineTraceError(
                "只有仍处于 execution_hold 的批次子任务可注册离线 trace；"
                "正式任务输出不进入离线目录")
        if int(task.get("version") or 0) != int(task_version):
            raise OfflineTraceError(
                f"任务当前版本 v{task.get('version')} 与本次运行 v{task_version} "
                "不一致：拒绝注册旧运行")
        batch_id = str(hold["batch_id"])
        plan_id = str(hold["plan_id"])
        candidate_key = str(hold["candidate_key"])
        batch = self.batches.require_batch(batch_id)
        plan = self.batches.require_plan(plan_id)
        if str(plan.get("batch_id")) != batch_id:
            raise OfflineTraceError("plan 不属于该批次")
        if not boundary_before or not boundary_after:
            raise OfflineTraceError("缺少运行前后状态边界")
        if boundary_before != boundary_after:
            raise OfflineTraceError(
                "运行前后 task/status/version/hold/artifacts/provenance/outbox/"
                "mail 状态不一致：拒绝发布离线 trace")
        current = self.boundary(task_id)
        if current != boundary_after:
            raise OfflineTraceError(
                "注册时任务状态已变化（状态/版本/hold/artifacts/provenance/"
                "outbox/mail）：拒绝发布离线 trace")
        if not boundary_after.get("execution_hold"):
            raise OfflineTraceError("任务已不处于 execution_hold：拒绝离线 trace")
        verification = self.batches.verify_batch_task_snapshot(task_id)
        if not verification.get("ok"):
            raise OfflineTraceError("确认快照复核失败：拒绝离线 trace")
        snapshot_hash = str(verification.get("trusted_hash") or "")
        if not snapshot_hash:
            raise OfflineTraceError("确认快照缺少可信哈希")
        report_task = (report.get("task_id") or "")
        if str(report_task) != task_id:
            raise OfflineTraceError("report.task_id 与任务不符")
        if not report.get("state_unchanged"):
            raise OfflineTraceError("report 声明任务状态在运行期间发生变化")
        if report.get("snapshot", {}).get("trusted_hash") != snapshot_hash:
            raise OfflineTraceError("report 快照哈希与当前可信快照不符")
        if str(report.get("plan_id") or "") != plan_id:
            raise OfflineTraceError("report.plan_id 与任务绑定不符")
        if str(report.get("candidate_key") or "") != candidate_key:
            raise OfflineTraceError("report.candidate_key 与任务绑定不符")
        current_destination = self.destination(task_id)
        if not isinstance(destination, dict) or destination != current_destination:
            raise OfflineTraceError(
                "目的国确认与当前服务器状态不符（或运行后已变更）：拒绝注册")
        # Report bytes: parse and bind to the in-memory report; a changed
        # offline_report.json must not become catalog truth.
        try:
            report_file = json.loads(report_bytes.decode("utf-8"))
        except Exception as exc:
            raise OfflineTraceError(f"offline_report 不可解析：{exc}") from exc
        report_sha = sha256_bytes(report_bytes)
        for key in ("task_id", "plan_id", "candidate_key", "status",
                    "snapshot", "task_state_before", "task_state_after"):
            if report_file.get(key) != report.get(key):
                raise OfflineTraceError(
                    f"offline_report 的 {key} 与内存 report 不一致：拒绝发布")
        report_relative = "offline_report.json"

        # Reference snapshot: authoritative bytes actually consumed by the
        # offline core run, bound to its version + report hash.
        # 与 batch_offline 现有 report 哈希算法保持一致（默认分隔符），
        # 避免同一参考快照被误判为变化。
        reference_bytes = json.dumps(
            reference_payload, ensure_ascii=False, sort_keys=True,
            default=str).encode("utf-8")
        reference_sha = sha256_bytes(reference_bytes)
        current_reference_bytes = json.dumps(
            self.references.core_references(), ensure_ascii=False,
            sort_keys=True, default=str).encode("utf-8")
        if int(self.references.reference_version()) != int(reference_version):
            raise OfflineTraceError(
                "参考数据版本在运行后已变化：拒绝把旧参考绑定登记为当前运行")
        if current_reference_bytes != reference_bytes:
            raise OfflineTraceError(
                "参考数据字节在运行后已变化：拒绝登记（不允许把当前参考冒充历史）")
        report_ref = report.get("references") or {}
        if int(report_ref.get("version") or -1) != int(reference_version):
            raise OfflineTraceError("reference version 与 report 不一致")
        if str(report_ref.get("sha256") or "") != reference_sha:
            raise OfflineTraceError(
                "reference payload 与 report 登记的哈希不一致（运行后源变化）")
        reference_relative = "references.json"

        # Revalidate artifacts now (byte hashes/path boundary) so a changed
        # file between core validation and registration is never published.
        normalized = None
        if response is not None:
            try:
                normalized = validate_core_response(
                    response, output_dir=Path(output_dir))
            except Exception as exc:
                raise OfflineTraceError(
                    f"核心响应复核失败（文件/路径/哈希已变化）：{exc}") from exc
            if str(normalized.get("status")) != str(report.get("status")):
                raise OfflineTraceError("核心响应状态与 report 不一致")
        artifacts = list((normalized or {}).get("artifacts") or [])
        artifact_bindings = []
        for index, artifact in enumerate(artifacts, 1):
            path = Path(str(artifact["path"]))
            artifact_bindings.append({
                "key": f"artifact_{index}",
                "filename": str(artifact["filename"]),
                "sha256": str(artifact["sha256"]),
                "size_bytes": int(artifact["size_bytes"]),
                "template_key": artifact.get("template"),
                "template_sha256": artifact.get("template_sha256"),
                "template_verified": artifact.get("template_verified"),
                "template_error": artifact.get("template_error"),
                "_source_path": str(path),
            })
        provenance = list((normalized or {}).get("provenance") or [])
        issues = list((normalized or {}).get("issues") or [])
        layout = (normalized or {}).get("layout") or {}
        status = str((normalized or {}).get("status") or report.get("status")
                     or "unknown")
        run_key_data = {
            "task_id": task_id,
            "task_version": int(task_version),
            "snapshot_hash": snapshot_hash,
            "report_sha256": report_sha,
            "reference_sha256": reference_sha,
            "artifacts": [[item["key"], item["sha256"],
                           item["template_key"], item["template_sha256"],
                           item["template_verified"]]
                          for item in artifact_bindings],
            "status": status,
        }
        run_key = sha256_text(_canonical(run_key_data))
        existing = self.db.fetchone(
            "SELECT * FROM offline_trace_runs WHERE run_key = ?", (run_key,))
        if existing is not None:
            return self.get_run(existing["id"], task_id=task_id,
                                version=int(task_version), verify=False)
        run_id = "offrun_" + run_key[:24]
        run_dir = self._run_dir(run_id)
        root = self._root()
        if not is_within(run_dir, root):
            raise OfflineTraceError("离线运行目录越界")
        if run_dir.exists():
            # Only an orphan directory without a catalog row may be cleared;
            # this is a retry after a crash before DB commit.
            row = self.db.fetchone(
                "SELECT 1 FROM offline_trace_runs WHERE id = ?", (run_id,))
            if row is not None:
                return self.get_run(run_id, task_id=task_id,
                                     version=int(task_version), verify=False)
            shutil.rmtree(run_dir, ignore_errors=True)
        run_dir.mkdir(parents=True, exist_ok=False)
        try:
            stored_artifacts = []
            for item in artifact_bindings:
                source = Path(item.pop("_source_path"))
                if not is_within(source.resolve(), Path(output_dir).resolve()):
                    raise OfflineTraceError("artifact 路径越界")
                if not source.is_file() or sha256_file(source) != item["sha256"]:
                    raise OfflineTraceError(
                        f"artifact {item['filename']} 哈希校验失败")
                stored_name = stored_filename(item["sha256"],
                                              item["filename"])
                target = run_dir / stored_name
                shutil.copyfile(source, target)
                if sha256_file(target) != item["sha256"]:
                    raise OfflineTraceError(
                        f"artifact {item['filename']} 复制后哈希不一致")
                item["relative_path"] = stored_name
                stored_artifacts.append(item)
            (run_dir / reference_relative).write_bytes(reference_bytes)
            (run_dir / report_relative).write_bytes(report_bytes)
            manifest = {
                "schema": OFFLINE_RUN_SCHEMA,
                "run_id": run_id,
                "run_key": run_key,
                "task_id": task_id,
                "task_version": int(task_version),
                "batch_id": batch_id,
                "plan_id": plan_id,
                "candidate_key": candidate_key,
                "source_fingerprint": plan.get("source_fingerprint"),
                "snapshot_hash": snapshot_hash,
                "status": status,
                "kind": (normalized or {}).get("kind"),
                "content_hash": (normalized or {}).get("content_hash"),
                "business_identity": (normalized or {}).get("business_identity"),
                "records_count": len((normalized or {}).get("records") or []),
                "report": {"filename": report_relative,
                           "sha256": report_sha},
                "reference": {"filename": reference_relative,
                              "version": int(reference_version),
                              "sha256": reference_sha},
                "artifacts": stored_artifacts,
                "boundary_before": boundary_before,
                "boundary_after": boundary_after,
                "created_at": utc_now(),
            }
            manifest_bytes = _canonical(manifest).encode("utf-8")
            (run_dir / "manifest.json").write_bytes(manifest_bytes)
            manifest_sha = sha256_bytes(manifest_bytes)
            directory_relative = f"offline-runs/{run_id}"
            now = utc_now()
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO offline_trace_runs (
                        id, run_key, task_id, task_version, batch_id, plan_id,
                        candidate_key, source_fingerprint, snapshot_hash,
                        destination_json, reference_version, reference_sha256,
                        reference_relative_path, status, kind, content_hash,
                        business_identity, records_count, report_sha256,
                        report_relative_path, manifest_sha256,
                        directory_relative_path, issues_json, layout_json,
                        boundary_before_json, boundary_after_json,
                        state_unchanged, task_status_before,
                        task_status_after, execution_hold_before,
                        execution_hold_after, error, created_by, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id, run_key, task_id, int(task_version), batch_id,
                        plan_id, candidate_key, plan.get("source_fingerprint"),
                        snapshot_hash,
                        json.dumps(destination, ensure_ascii=False,
                                   default=str),
                        int(reference_version), reference_sha,
                        reference_relative, status,
                        (normalized or {}).get("kind"),
                        (normalized or {}).get("content_hash"),
                        (normalized or {}).get("business_identity"),
                        len((normalized or {}).get("records") or []),
                        report_sha, report_relative, manifest_sha,
                        directory_relative,
                        json.dumps(issues, ensure_ascii=False, default=str),
                        json.dumps(layout, ensure_ascii=False, default=str),
                        json.dumps(boundary_before, ensure_ascii=False,
                                   sort_keys=True),
                        json.dumps(boundary_after, ensure_ascii=False,
                                   sort_keys=True),
                        1 if report.get("state_unchanged") else 0,
                        (report.get("task_state_before") or {}).get("status"),
                        (report.get("task_state_after") or {}).get("status"),
                        1 if (report.get("task_state_before") or {}).get(
                            "execution_hold") else 0,
                        1 if (report.get("task_state_after") or {}).get(
                            "execution_hold") else 0,
                        report.get("error"), actor, now,
                    ),
                )
                for item in stored_artifacts:
                    conn.execute(
                        """
                        INSERT INTO offline_trace_artifacts (
                            run_id, artifact_key, filename, relative_path,
                            sha256, size_bytes, template_key, template_sha256,
                            template_verified, template_error
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (run_id, item["key"], item["filename"],
                         item["relative_path"], item["sha256"],
                         item["size_bytes"], item["template_key"],
                         item["template_sha256"], item["template_verified"],
                         item["template_error"]),
                    )
                for row in provenance:
                    if not isinstance(row, dict):
                        continue
                    source = row.get("source") if isinstance(
                        row.get("source"), dict) else None
                    source_kind = row.get("source_kind") or (
                        source.get("type") if source else None)
                    source_ref = row.get("source_ref") or source
                    conn.execute(
                        """
                        INSERT INTO offline_trace_provenance (
                            run_id, record_key, field, value_json,
                            source_kind, source_ref_json, mail_id, row_index,
                            created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (run_id, row.get("record_key"), row.get("field"),
                         json.dumps(row.get("value"), ensure_ascii=False,
                                    default=str),
                         source_kind,
                         json.dumps(source_ref, ensure_ascii=False,
                                    default=str),
                         row.get("mail_id"), row.get("row_index"), now),
                    )
        except Exception:
            shutil.rmtree(run_dir, ignore_errors=True)
            raise
        if self.logger:
            self.logger.info("offline_trace_registered", run_id=run_id,
                             task_id=task_id, status=status,
                             artifacts=len(stored_artifacts), actor=actor)
        return self.get_run(run_id, task_id=task_id,
                            version=int(task_version), verify=False)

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
        """Re-read the per-run manifest and bytes; never trust paths blindly."""
        root = self._root()
        try:
            run_dir = (Path(self.config.paths.runtime_dir)
                       / str(run.get("directory_relative_path") or "")).resolve()
        except OSError:
            return {"ok": False, "error": "运行目录不可解析"}
        if not is_within(run_dir, root):
            return {"ok": False, "error": "运行目录越界"}
        manifest_path = run_dir / "manifest.json"
        if not manifest_path.is_file():
            return {"ok": False, "error": "manifest.json 缺失"}
        try:
            manifest_bytes = manifest_path.read_bytes()
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": f"manifest 不可读：{exc}"}
        if sha256_bytes(manifest_bytes) != str(run.get("manifest_sha256") or ""):
            return {"ok": False, "error": "manifest 哈希与数据库登记不符"}
        for key in ("task_id", "task_version", "batch_id", "plan_id",
                    "candidate_key", "snapshot_hash", "status"):
            if manifest.get(key) != run.get(key):
                return {"ok": False,
                        "error": f"manifest 的 {key} 与数据库登记不符"}
        report = manifest.get("report") or {}
        report_path = run_dir / str(report.get("filename") or "")
        if not is_within(report_path, run_dir) or not report_path.is_file() \
                or sha256_file(report_path) != str(report.get("sha256") or ""):
            return {"ok": False, "error": "offline_report 缺失或哈希不符"}
        reference = manifest.get("reference") or {}
        reference_path = run_dir / str(reference.get("filename") or "")
        if not is_within(reference_path, run_dir) \
                or not reference_path.is_file() \
                or sha256_file(reference_path) != str(
                    reference.get("sha256") or ""):
            return {"ok": False, "error": "reference snapshot 缺失或哈希不符"}
        artifacts = self.artifacts(str(run["id"]))
        for artifact in artifacts:
            path = run_dir / str(artifact["relative_path"])
            if not is_within(path, run_dir) or not path.is_file() \
                    or sha256_file(path) != str(artifact["sha256"]):
                return {"ok": False,
                        "error": f"artifact {artifact['filename']} 缺失或哈希不符"}
        return {"ok": True, "manifest": manifest, "artifacts": artifacts,
                "reference_path": reference_path, "run_dir": run_dir}

    def get_run(self, run_id: str, *, task_id: str, version: int,
                verify: bool = True) -> dict:
        row = self.db.fetchone(
            "SELECT * FROM offline_trace_runs WHERE id = ? AND task_id = ?"
            " AND task_version = ?", (str(run_id), str(task_id), int(version)))
        if row is None:
            raise KeyError(run_id)
        run = self._decode(dict(row))
        run["artifacts"] = self.artifacts(run_id)
        run["provenance"] = self.provenance(run_id)
        if verify:
            check = self.verify(run)
            run["integrity_ok"] = bool(check.get("ok"))
            run["integrity_error"] = check.get("error")
            run["_verified"] = check if check.get("ok") else None
        else:
            run["integrity_ok"] = None
            run["integrity_error"] = None
            run["_verified"] = None
        return run

    def artifact_for_trace(self, run: dict, artifact_key: str) -> dict:
        if not run.get("integrity_ok"):
            raise OfflineTraceError(
                run.get("integrity_error") or "离线运行 manifest/文件未通过复核")
        artifact = next(
            (item for item in run["artifacts"]
             if str(item["artifact_key"]) == str(artifact_key)), None)
        if artifact is None:
            raise KeyError(artifact_key)
        path = Path(run["_verified"]["run_dir"]) / str(artifact["relative_path"])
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
