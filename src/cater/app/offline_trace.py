"""P4 rework F2 — immutable, explicitly unreleased offline-run trace catalog.

This module is **read-only trace metadata**, never production output:

- ``run-batch-offline --register-trace`` copies the validated offline artifacts
  and the immutable reference snapshot into a per-run directory under
  ``runtime/offline-runs/<run_id>/`` and writes ``manifest.json``. Registration
  is only via a short-lived server-owned execution context created by the
  runner; there is no generic CLI import of caller-supplied provenance.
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
import secrets
import shutil
import tempfile
import threading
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
class _RunnerExecution:
    """Runner-created opaque capability before validation/publication.

    The registry never builds this from a rich public payload. The runner holds
    a private session token opened at construction and fills the actual
    execution facts after its core request/validation.
    """
    session: str
    token: str
    task_id: str
    task_version: int
    report: dict
    report_bytes: bytes
    normalized: Optional[dict]
    output_dir: Path
    reference_payload: dict
    reference_version: int
    destination: dict
    boundary_before: dict
    boundary_after: dict
    actor: str


@dataclass
class _OfflineExecution:
    """Validated server-owned execution context created by the offline runner.

    The object is held in the registry's in-process map; the CLI never accepts
    caller-supplied reports/provenance/approval payloads. It is intentionally
    private and short-lived (consumed by ``publish``).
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
        self._execution_lock = threading.Lock()
        self._runner_sessions: set[str] = set()
        self._completed: dict[str, str] = {}

    def _open_runner_session(self) -> str:
        """Issue the runner's private publication session (no rich payload)."""
        token = secrets.token_hex(32)
        with self._execution_lock:
            self._runner_sessions.add(token)
        return token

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

    def _validate_capability(self, capability: _RunnerExecution) -> _OfflineExecution:
        """Validate a runner-created capability into a publishable context.

        There is deliberately no registry method accepting a rich public
        payload: the runner opens a private session, performs the actual
        request/core/validation, and submits only that capability.
        """
        if not isinstance(capability, _RunnerExecution):
            raise OfflineTraceError(
                "离线 trace 发布被拒绝：缺少 runner 创建的 opaque capability")
        with self._execution_lock:
            if capability.session not in self._runner_sessions:
                raise OfflineTraceError(
                    "离线 trace 发布被拒绝：runner 会话未授权/已失效")
        task_id = str(capability.task_id or "").strip()
        task_version = int(capability.task_version)
        report = capability.report
        report_bytes = capability.report_bytes
        response = capability.normalized
        output_dir = capability.output_dir
        reference_payload = capability.reference_payload
        reference_version = int(capability.reference_version)
        destination = capability.destination
        boundary_before = capability.boundary_before
        boundary_after = capability.boundary_after
        actor = capability.actor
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
                "运行前后 task/status/version/hold/声明/输出/outbox/mail "
                "状态边界不一致：拒绝发布离线 trace")
        current = self.boundary(task_id)
        if current != boundary_after:
            raise OfflineTraceError(
                "运行结束后任务状态已变化（内容摘要不一致）：拒绝发布离线 trace")
        if not boundary_after.get("execution_hold"):
            raise OfflineTraceError("任务已不处于 execution_hold：拒绝离线 trace")
        verification = self.batches.verify_batch_task_snapshot(task_id)
        if not verification.get("ok"):
            raise OfflineTraceError("确认快照复核失败：拒绝离线 trace")
        snapshot_hash = str(verification.get("trusted_hash") or "")
        if not snapshot_hash:
            raise OfflineTraceError("确认快照缺少可信哈希")
        if str(report.get("task_id") or "") != task_id:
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
        self._report_bytes_check(report, report_bytes)
        report_sha = sha256_bytes(report_bytes)

        reference_bytes = self._reference_bytes(reference_payload)
        reference_sha = sha256_bytes(reference_bytes)
        current_reference_bytes = self._reference_bytes(
            self.references.core_references())
        if int(self.references.reference_version()) != int(reference_version):
            raise OfflineTraceError(
                "参考数据版本在运行后已变化：拒绝发布离线 trace")
        if current_reference_bytes != reference_bytes:
            raise OfflineTraceError(
                "参考数据字节在运行后已变化：拒绝发布离线 trace")
        report_ref = report.get("references") or {}
        if int(report_ref.get("version") or -1) != int(reference_version):
            raise OfflineTraceError("reference version 与 report 不一致")
        if str(report_ref.get("sha256") or "") != reference_sha:
            raise OfflineTraceError(
                "reference payload 与 report 登记的哈希不一致（运行后源变化）")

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
        artifact_bindings = []
        for index, artifact in enumerate(
                list((normalized or {}).get("artifacts") or []), 1):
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
        provenance = [
            self._normalized_provenance(row)
            for row in ((normalized or {}).get("provenance") or [])
            if isinstance(row, dict)
        ]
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
        run_id = "offrun_" + run_key[:24]
        execution = _OfflineExecution(
            token=capability.token, task_id=task_id,
            task_version=int(task_version), report=dict(report),
            report_bytes=bytes(report_bytes), normalized=normalized,
            output_dir=Path(output_dir), reference_payload=reference_payload,
            reference_version=int(reference_version),
            reference_bytes=reference_bytes, reference_sha=reference_sha,
            destination=dict(destination), boundary_before=boundary_before,
            boundary_after=boundary_after, actor=actor, status=status,
            artifact_bindings=artifact_bindings, provenance=provenance,
            issues=issues, layout=layout, truth={}, truth_sha="",
            run_key=run_key, run_id=run_id)
        return execution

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

    def publish(self, capability: _RunnerExecution) -> dict:
        """Publish the exact execution capability created by the runner.

        File staging is per-attempt; catalog rows become visible only after
        final authority checks inside a serializing SQLite transaction and an
        atomic directory rename. Replays reverify the existing run and reject a
        same-key capability with changed trace truth rather than silently
        reusing an older success.
        """
        if not isinstance(capability, _RunnerExecution):
            raise OfflineTraceError(
                "离线 trace 发布被拒绝：缺少 runner 创建的 opaque capability")
        token = str(capability.token)
        with self._execution_lock:
            completed = self._completed.get(token)
        if completed:
            return self._get_by_id(completed)
        execution = self._validate_capability(capability)
        run_id = execution.run_id
        run_key = execution.run_key

        catalog = self._catalog_root(create=True)
        staging = Path(tempfile.mkdtemp(
            prefix=f".staging-{run_id}-", dir=str(catalog))).resolve()
        if not is_within(staging, catalog) or staging == catalog:
            shutil.rmtree(staging, ignore_errors=True)
            raise OfflineTraceError("离线运行暂存目录越界")
        renamed = False
        run_dir = self._run_dir(run_id)
        try:
            stored_artifacts = []
            for item in execution.artifact_bindings:
                source = Path(str(item["_source_path"]))
                output_dir = execution.output_dir.resolve()
                if not is_within(source.resolve(), output_dir):
                    raise OfflineTraceError("artifact 路径越界")
                if not source.is_file() or sha256_file(source) != item["sha256"]:
                    raise OfflineTraceError(
                        f"artifact {item['filename']} 哈希校验失败")
                stored_name = stored_filename(item["sha256"],
                                              item["filename"])
                target = staging / stored_name
                shutil.copyfile(source, target)
                if sha256_file(target) != item["sha256"]:
                    raise OfflineTraceError(
                        f"artifact {item['filename']} 复制后哈希不一致")
                item["relative_path"] = stored_name
                stored_artifacts.append({key: value for key, value in item.items()
                                         if key != "_source_path"})
            (staging / "references.json").write_bytes(
                execution.reference_bytes)
            (staging / "offline_report.json").write_bytes(
                execution.report_bytes)
            truth = self._truth(
                task_id=execution.task_id,
                task_version=execution.task_version,
                batch_id=str(execution.boundary_before.get("batch_id") or ""),
                plan_id=str(execution.boundary_before.get("plan_id") or ""),
                candidate_key=str(
                    execution.boundary_before.get("candidate_key") or ""),
                snapshot_hash=str(
                    execution.report.get("snapshot", {}).get(
                        "trusted_hash") or ""),
                status=execution.status, normalized=execution.normalized,
                artifacts=stored_artifacts, provenance=execution.provenance,
                issues=execution.issues, layout=execution.layout,
                destination=execution.destination,
                reference_version=execution.reference_version,
                reference_sha=execution.reference_sha,
                report=execution.report)
            truth_sha = sha256_text(_canonical(truth))
            execution.truth = truth
            execution.truth_sha = truth_sha
            existing = self.db.fetchone(
                "SELECT * FROM offline_trace_runs WHERE run_key = ?",
                (run_key,))
            if existing is not None:
                result = self._verified_existing(
                    str(existing["id"]), execution.task_id,
                    execution.task_version)
                old_manifest = (result.get("_verified") or {}).get(
                    "manifest") or {}
                if str(old_manifest.get("trace_truth_sha256") or "") \
                        != truth_sha:
                    raise OfflineTraceError(
                        "同一 run_key 的归一化 trace truth 已改变：拒绝复用"
                        "既有成功（不静默混用旧 provenance/checks/layout）")
                shutil.rmtree(staging, ignore_errors=True)
                with self._execution_lock:
                    self._completed[token] = str(existing["id"])
                return result
            directory_relative = f"offline-runs/{run_id}"
            manifest = {
                "schema": OFFLINE_RUN_SCHEMA,
                "run_id": run_id,
                "run_key": run_key,
                "task_id": execution.task_id,
                "task_version": execution.task_version,
                "batch_id": str(execution.boundary_before.get("batch_id") or ""),
                "plan_id": str(execution.boundary_before.get("plan_id") or ""),
                "candidate_key": str(
                    execution.boundary_before.get("candidate_key") or ""),
                "source_fingerprint": (
                    self.batches.require_plan(str(
                        execution.boundary_before.get("plan_id") or ""))
                    .get("source_fingerprint")
                    if execution.boundary_before.get("plan_id") else None),
                "snapshot_hash": truth["snapshot_hash"],
                "status": execution.status,
                "kind": truth["kind"],
                "content_hash": truth["content_hash"],
                "business_identity": truth["business_identity"],
                "records_count": truth["records_count"],
                "report": {"filename": "offline_report.json",
                           "sha256": sha256_bytes(execution.report_bytes)},
                "reference": {"filename": "references.json",
                              "version": execution.reference_version,
                              "sha256": execution.reference_sha},
                "artifacts": stored_artifacts,
                "destination": execution.destination,
                "trace_truth": truth,
                "trace_truth_sha256": truth_sha,
                "boundary_before": execution.boundary_before,
                "boundary_after": execution.boundary_after,
                "created_at": utc_now(),
            }
            manifest_bytes = _canonical(manifest).encode("utf-8")
            (staging / "manifest.json").write_bytes(manifest_bytes)
            manifest_sha = sha256_bytes(manifest_bytes)
            now = utc_now()
            existing_id = None
            with self.db.transaction() as conn:
                row = conn.execute(
                    "SELECT id FROM offline_trace_runs WHERE run_key = ?",
                    (run_key,)).fetchone()
                if row is not None:
                    existing_id = str(row["id"])
                else:
                    self._verify_staging(
                        staging, stored_artifacts, execution.reference_sha,
                        sha256_bytes(execution.report_bytes), manifest_sha)
                    self._assert_publish_authority(execution)
                    if run_dir.exists():
                        # Only a crashed pre-commit rename may leave a
                        # directory with no catalog row; we hold the write lock
                        # while removing it, so no sibling publisher can be
                        # actively committing this run id.
                        if conn.execute(
                                "SELECT 1 FROM offline_trace_runs WHERE id = ?",
                                (run_id,)).fetchone() is not None:
                            existing_id = run_id
                        else:
                            if run_dir.is_symlink():
                                raise OfflineTraceError(
                                    "离线运行目录是符号链接：拒绝")
                            shutil.rmtree(run_dir)
                    if existing_id is None:
                        os.replace(staging, run_dir)
                        renamed = True
                        conn.execute(
                            """
                            INSERT INTO offline_trace_runs (
                                id, run_key, task_id, task_version, batch_id,
                                plan_id, candidate_key, source_fingerprint,
                                snapshot_hash, destination_json,
                                reference_version, reference_sha256,
                                reference_relative_path, status, kind,
                                content_hash, business_identity, records_count,
                                report_sha256, report_relative_path,
                                manifest_sha256, directory_relative_path,
                                issues_json, layout_json, boundary_before_json,
                                boundary_after_json, state_unchanged,
                                task_status_before, task_status_after,
                                execution_hold_before, execution_hold_after,
                                error, created_by, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                                      ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                                      ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                run_id, run_key, execution.task_id,
                                execution.task_version,
                                manifest["batch_id"], manifest["plan_id"],
                                manifest["candidate_key"],
                                manifest["source_fingerprint"],
                                manifest["snapshot_hash"],
                                json.dumps(execution.destination,
                                           ensure_ascii=False, default=str),
                                execution.reference_version,
                                execution.reference_sha, "references.json",
                                execution.status, truth["kind"],
                                truth["content_hash"],
                                truth["business_identity"],
                                truth["records_count"],
                                manifest["report"]["sha256"],
                                "offline_report.json", manifest_sha,
                                directory_relative,
                                json.dumps(execution.issues,
                                           ensure_ascii=False, default=str),
                                json.dumps(execution.layout,
                                           ensure_ascii=False, default=str),
                                json.dumps(execution.boundary_before,
                                           ensure_ascii=False, sort_keys=True),
                                json.dumps(execution.boundary_after,
                                           ensure_ascii=False, sort_keys=True),
                                1 if execution.report.get(
                                    "state_unchanged") else 0,
                                (execution.report.get(
                                    "task_state_before") or {}).get("status"),
                                (execution.report.get(
                                    "task_state_after") or {}).get("status"),
                                1 if (execution.report.get(
                                    "task_state_before") or {}).get(
                                        "execution_hold") else 0,
                                1 if (execution.report.get(
                                    "task_state_after") or {}).get(
                                        "execution_hold") else 0,
                                execution.report.get("error"),
                                execution.actor, now,
                            ),
                        )
                        for item in stored_artifacts:
                            conn.execute(
                                """
                                INSERT INTO offline_trace_artifacts (
                                    run_id, artifact_key, filename,
                                    relative_path, sha256, size_bytes,
                                    template_key, template_sha256,
                                    template_verified, template_error
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (run_id, item["key"], item["filename"],
                                 item["relative_path"], item["sha256"],
                                 item["size_bytes"], item["template_key"],
                                 item["template_sha256"],
                                 item["template_verified"],
                                 item["template_error"]),
                            )
                        for item in execution.provenance:
                            conn.execute(
                                """
                                INSERT INTO offline_trace_provenance (
                                    run_id, record_key, field, value_json,
                                    source_kind, source_ref_json, mail_id,
                                    row_index, created_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (run_id, item.get("record_key"),
                                 item.get("field"),
                                 json.dumps(item.get("value"),
                                            ensure_ascii=False, default=str),
                                 item.get("source_kind"),
                                 json.dumps(item.get("source_ref"),
                                            ensure_ascii=False, default=str),
                                 item.get("mail_id"),
                                 item.get("row_index"), now),
                            )
            if existing_id is not None:
                shutil.rmtree(staging, ignore_errors=True)
                result = self._verified_existing(
                    str(existing_id), execution.task_id,
                    execution.task_version)
                old_manifest = (result.get("_verified") or {}).get(
                    "manifest") or {}
                if str(old_manifest.get("trace_truth_sha256") or "") \
                        != truth_sha:
                    raise OfflineTraceError(
                        "并发 run_key 的归一化 trace truth 不同：拒绝复用")
                shutil.rmtree(staging, ignore_errors=True)
                with self._execution_lock:
                    self._completed[token] = str(existing_id)
                return result
        except Exception:
            if renamed:
                try:
                    row = self.db.fetchone(
                        "SELECT 1 FROM offline_trace_runs WHERE id = ?",
                        (run_id,))
                    if row is None:
                        shutil.rmtree(run_dir, ignore_errors=True)
                except Exception:
                    pass
            shutil.rmtree(staging, ignore_errors=True)
            raise
        with self._execution_lock:
            self._completed[token] = run_id
        if self.logger:
            self.logger.info("offline_trace_registered", run_id=run_id,
                             task_id=execution.task_id, status=execution.status,
                             artifacts=len(stored_artifacts),
                             actor=execution.actor)
        return self._verified_existing(
            run_id, execution.task_id, execution.task_version)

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
