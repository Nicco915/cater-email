"""P4 人工审核界面与完整追溯查询的只读/窄动作服务。

本模块只做两件事，并且把职责分得很清楚：

1. **审核准备（stage）**：把服务端已登记、已通过验证的模型提案绑定为本票
   冻结映射的"准备"状态；stage **不是采用**，采用只能发生在
   :meth:`BatchService.confirm_and_create` 的确认建票事务内。
   通用规则启用是第三个权限动作，走独立的 ``RuleRegistry.review_rule``。
2. **追溯（trace）**：从已登记的输出 artifact/sheet/cell 或
   record/field 出发，沿真实数据库/快照/来源字节读出：
   输出值 → 标准值 → 来源单元格（原值/公式/缓存/哈希）→ 映射/规则/提案
   → checks → 审批/快照 → 固定模板契约与模板哈希。

安全边界：

- 所有查询都先按 ``task_id``/``batch_id`` 限定，跨票 artifact/proposal
  直接 404（KeyError），绝不"按 id 全局搜索"后展示别票数据；
- 文件只按数据库登记的 artifact/snapshot/asset/input 路径读取，且必须
  位于本次运行的 ``runtime`` 根目录内；不接受任何客户端路径；
- 不发明来源：没有记录的就显示"未记录/不可追溯"，绝不用当前模板或
  当前数据库值反推历史哈希；
- 输出模板不加任何审计列；追溯信息只存在于数据库/界面。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional

import openpyxl

from cater.core.template_writer import ALL_SPECS

from .errors import ValidationError
from .util import is_within, sha256_file, sha256_text, utc_now

TRACE_MAX_ROWS = 10_000
TRACE_MAX_EVIDENCE_CELLS = 80
TRACE_MAX_CHECKS = 300
TRACE_MAX_RECORD_FIELDS = 120

_CELL_RE = re.compile(r"^([A-Z]{1,3})([1-9][0-9]{0,6})$")
_JOB_SAFE_KEYS = (
    "id", "role", "mode", "status", "suggestion_status", "provider_id",
    "model_id", "model_revision", "prompt_version", "batch_id", "plan_id",
    "plan_version", "plan_fingerprint", "candidate_key", "task_id",
    "bundle_id", "bundle_digest", "input_digest", "input_complete",
    "redactions", "proposal_id", "attempts", "max_attempts",
    "run_after", "deadline_at", "tokens_used", "latency_ms",
    "cancel_reason", "created_by", "created_at", "started_at",
    "finished_at", "updated_at", "execution_mode", "execution_mode_epoch",
    "result_digest",
)

# 输出模板列字段 → 处理期 provenance 字段（只登记真实存在的等价字段，
# 不为缺失来源编造映射）。
_FIELD_ALIASES = {
    "machine_materials": {"part_code": "mso"},
    "machine_comm": {},
    "parts_ledger": {},
}

_ARTIFACT_FILENAME_SPEC = {
    "出口台账表体.xlsx": "parts_ledger",
    "企业物料 上传.xlsx": "machine_materials",
    "SEM发运沟通表 上传.xlsx": "machine_comm",
}

_KEY_COLUMN = {
    "parts_ledger": "B",
    "machine_materials": "A",
    "machine_comm": "D",
}


class TraceError(ValidationError):
    """追溯/审核准备请求非法（页面显示为明确业务错误，不 500）。"""


def _col_index(letter: str) -> int:
    index = 0
    for char in letter.upper():
        if not "A" <= char <= "Z":
            raise TraceError(f"非法列字母：{letter!r}")
        index = index * 26 + (ord(char) - 64)
    return index


def _display_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _raw_type(value: Any) -> str:
    if value is None:
        return "blank"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float, Decimal)):
        return "number"
    if isinstance(value, (datetime, date)):
        return "date"
    if isinstance(value, str) and value.startswith("="):
        return "formula"
    return "string"


def _bounded(value: Any, *, depth: int = 0) -> Any:
    """把任意 JSON 值限制成可安全渲染的摘要（不改变真假/数值）。"""

    if depth > 6:
        return "…[depth]"
    if isinstance(value, str):
        return value if len(value) <= 2_000 else value[:2_000] + "…[truncated]"
    if isinstance(value, list):
        items = [_bounded(item, depth=depth + 1) for item in value[:50]]
        if len(value) > 50:
            items.append(f"…[+{len(value) - 50} more]")
        return items
    if isinstance(value, dict):
        items = {
            str(key): _bounded(item, depth=depth + 1)
            for key, item in list(value.items())[:60]
        }
        if len(value) > 60:
            items["…"] = f"+{len(value) - 60} more keys"
        return items
    if isinstance(value, (datetime, date, Decimal)):
        return _display_value(value)
    return value


def _numeric_equal(left: Any, right: Any) -> Optional[bool]:
    try:
        return Decimal(str(left)) == Decimal(str(right))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _values_match(provenance_value: Any, output_value: Any) -> bool:
    if provenance_value in (None, "") and output_value in (None, ""):
        return True
    if output_value in (None, "") or provenance_value in (None, ""):
        return False
    numeric = _numeric_equal(provenance_value, output_value)
    if numeric is not None:
        return numeric
    return str(provenance_value).strip() == str(output_value).strip()


def _cell_parts(cell: str) -> tuple[str, int]:
    match = _CELL_RE.match(str(cell or "").strip().upper())
    if not match:
        raise TraceError(f"单元格定位非法：{cell!r}（示例 H6）")
    return match.group(1), int(match.group(2))


class ReviewTraceService:
    """审核准备 + 追溯；构造参数是 :class:`AppService`（鸭子类型）。"""

    def __init__(self, service: Any) -> None:
        self.service = service
        self.db = service.db
        self.tasks = service.tasks
        self.batches = service.batches
        self.proposals = service.proposal_store
        self.model_jobs = service.model_jobs
        self.registry = service.rule_registry
        self.settings = service.settings
        self.config = service.config
        self.logger = service.logger

    # ------------------------------------------------------------------
    # 基础读取（严格按 task/batch 边界）
    # ------------------------------------------------------------------
    def _mode(self) -> str:
        try:
            return str(self.settings.current().ai_mode or "off")
        except Exception:
            return "off"

    @staticmethod
    def _spec(artifact: dict) -> Optional[Any]:
        key = str(artifact.get("template_key") or "").strip()
        if key not in ALL_SPECS:
            key = _ARTIFACT_FILENAME_SPEC.get(
                str(artifact.get("filename") or ""), "")
        return ALL_SPECS.get(key)

    def _task(self, task_id: str) -> dict:
        return self.tasks.require(task_id)

    def _version(self, task: dict, version: Any = None) -> int:
        return int(version or task["version"])

    def _batch_link(self, task_id: str) -> Optional[dict]:
        row = self.db.fetchone(
            "SELECT * FROM batch_tasks WHERE task_id = ?", (task_id,))
        if row is None:
            return None
        link = dict(row)
        batch = self.db.fetchone(
            "SELECT * FROM mail_batches WHERE id = ?", (link["batch_id"],))
        plan = self.db.fetchone(
            "SELECT id, version, source_fingerprint FROM batch_plan_versions"
            " WHERE id = ?", (link["plan_id"],))
        link["batch"] = dict(batch) if batch is not None else {}
        link["plan"] = dict(plan) if plan is not None else {}
        return link

    def _snapshot_info(self, task_id: str, link: Optional[dict]) -> dict:
        if not link:
            return {"applicable": False}
        snap_dir = Path(str(link.get("snapshot_path") or ""))
        if snap_dir.is_file():
            snap_dir = snap_dir.parent
        result = {
            "applicable": True,
            "trusted_hash": link.get("snapshot_hash"),
            "verified_hash": None,
            "ok": False,
            "payload": None,
            "error": None,
            "created_at": None,
            "asset_count": 0,
        }
        root = Path(self.config.paths.runtime_dir).resolve()
        try:
            resolved = snap_dir.resolve()
        except OSError as exc:
            result["error"] = f"快照路径不可解析：{exc}"
            return result
        if not is_within(resolved, root):
            result["error"] = "快照路径越界，拒绝读取"
            return result
        snapshot_file = resolved / "snapshot.json"
        if not snapshot_file.is_file():
            result["error"] = "快照文件缺失"
            return result
        try:
            payload = json.loads(snapshot_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            result["error"] = f"快照文件不可读或损坏：{exc}"
            return result
        result["payload"] = payload if isinstance(payload, dict) else None
        if result["payload"]:
            result["created_at"] = result["payload"].get("created_at")
            result["asset_count"] = len(result["payload"].get("assets") or [])
        try:
            verification = self.batches.verify_batch_task_snapshot(task_id)
        except Exception as exc:  # 校验失败如实展示，不升级为可信
            result["error"] = f"{type(exc).__name__}: {exc}"
            return result
        result["verified_hash"] = verification.get("verified_hash")
        result["ok"] = bool(verification.get("ok"))
        if not result["ok"]:
            result["error"] = "快照哈希与数据库可信哈希不一致（疑似篡改/漂移）"
        return result

    @staticmethod
    def _mapping_summary(block: Any, proposal: Optional[dict] = None,
                         job: Optional[dict] = None) -> Optional[dict]:
        if not isinstance(block, dict):
            return None
        origin = block.get("origin")
        rule = block.get("rule")
        if isinstance(origin, dict):
            kind = str(origin.get("kind") or "")
        elif isinstance(rule, dict):
            kind = "rule"
        else:
            kind = "unknown"
        summary = {
            "schema_version": block.get("schema_version"),
            "origin_kind": kind,
            "origin": _bounded(origin) if isinstance(origin, dict) else None,
            "rule": _bounded(rule) if isinstance(rule, dict) else None,
            "profile": _bounded(block.get("profile")),
            "mapping_digest": block.get("mapping_digest"),
            "adapter_result_digest": block.get("adapter_result_digest"),
            "validator_version": block.get("validator_version"),
            "extractor_version": block.get("extractor_version"),
            "adapter_version": block.get("adapter_version"),
            "created_by": block.get("created_by"),
            "created_at": block.get("created_at"),
            "trusted_scope": _bounded(block.get("trusted_scope")),
            "proposal_id": None,
            "proposal_digest": None,
            "job_id": None,
            "proposal": None,
            "job": None,
        }
        if isinstance(origin, dict) and kind == "proposal":
            summary["proposal_id"] = origin.get("proposal_id")
            summary["proposal_digest"] = origin.get("proposal_digest")
            summary["job_id"] = origin.get("job_id")
        if proposal is not None:
            summary["proposal"] = ReviewTraceService._proposal_public(proposal)
            if summary["proposal_id"] is None:
                summary["proposal_id"] = proposal.get("proposal_id")
        if job is not None:
            summary["job"] = ReviewTraceService._job_public(job)
        return summary

    def _snapshot_mapping(self, task_id: str, snapshot: dict) -> Optional[dict]:
        payload = snapshot.get("payload") or {}
        block = payload.get("mapping")
        if not isinstance(block, dict):
            return None
        proposal = None
        job = None
        origin = block.get("origin")
        if isinstance(origin, dict) and origin.get("kind") == "proposal":
            proposal_id = str(origin.get("proposal_id") or "")
            if proposal_id:
                proposal = self.proposals.get_proposal(proposal_id)
            job_id = str(origin.get("job_id") or "")
            if job_id:
                job = self.model_jobs.maybe_get(job_id)
        return self._mapping_summary(block, proposal=proposal, job=job)

    # ------------------------------------------------------------------
    # 模板与产物
    # ------------------------------------------------------------------
    def _template_dir(self) -> Optional[Path]:
        try:
            from .engine import ensure_core_templates

            return ensure_core_templates()
        except Exception:
            return None

    def _template_info(self, artifact: dict) -> dict:
        spec = self._spec(artifact)
        if spec is None:
            return {
                "available": False,
                "reason": "无法识别该产物的固定模板契约（历史产物或非模板产物）",
                "recorded_key": artifact.get("template_key"),
                "recorded_sha256": artifact.get("template_sha256"),
            }
        current_sha = None
        template_path = None
        directory = self._template_dir()
        if directory is not None:
            template_path = Path(directory) / spec.template_filename
            if template_path.is_file():
                try:
                    current_sha = sha256_file(template_path)
                except OSError:
                    current_sha = None
        recorded_sha = artifact.get("template_sha256")
        return {
            "available": True,
            "key": spec.key,
            "filename": spec.template_filename,
            "sheet_name": spec.sheet_name,
            "protected_rows": spec.protected_rows,
            "data_start_row": spec.data_start_row,
            "columns": [
                {"column": letter, "field": field,
                 "numeric": field in spec.numeric_columns}
                for letter, field in spec.columns
            ],
            "recorded_key": artifact.get("template_key"),
            "recorded_sha256": recorded_sha,
            "current_sha256": current_sha,
            "hash_match": (recorded_sha == current_sha)
            if recorded_sha and current_sha else None,
            "note": "历史产物未登记模板哈希时不做反推" if not recorded_sha else "",
        }

    def _artifact_path(self, artifact: dict) -> tuple[Path, dict]:
        try:
            path = Path(str(artifact.get("path") or "")).resolve()
        except OSError:
            return Path("."), {"ok": False, "error": "产物路径不可解析"}
        tasks_root = Path(self.config.tasks_dir).resolve()
        if not is_within(path, tasks_root):
            return path, {"ok": False, "error": "产物路径越界，拒绝读取"}
        if not path.is_file():
            return path, {"ok": False, "error": "产物文件缺失"}
        try:
            actual = sha256_file(path)
        except OSError as exc:
            return path, {"ok": False, "error": f"产物哈希不可读：{exc}"}
        recorded = str(artifact.get("sha256") or "")
        return path, {
            "ok": actual == recorded,
            "recorded_sha256": recorded,
            "actual_sha256": actual,
            "error": None if actual == recorded else
            "产物字节哈希与数据库登记不一致（文件被改动或损坏）",
        }

    def _artifact(self, task_id: str, artifact_id: Any) -> dict:
        try:
            identifier = int(artifact_id)
        except (TypeError, ValueError):
            raise KeyError(artifact_id)
        row = self.db.fetchone(
            "SELECT * FROM task_artifacts WHERE id = ? AND task_id = ?",
            (identifier, task_id))
        if row is None:
            raise KeyError(artifact_id)
        return dict(row)

    # ------------------------------------------------------------------
    # 输出网格与来源单元格
    # ------------------------------------------------------------------
    def _output_grid(self, artifact: dict) -> dict:
        spec = self._spec(artifact)
        if spec is None:
            raise TraceError(
                "无法识别该产物的模板契约（没有模板列映射），不能按 cell 追溯")
        path, integrity = self._artifact_path(artifact)
        if not path.is_file():
            raise TraceError(integrity.get("error") or "产物文件缺失")
        columns = {letter: field for letter, field in spec.columns}
        key_letter = _KEY_COLUMN.get(spec.key, "")
        if not key_letter:
            raise TraceError("该模板没有登记稳定的记录键列")
        key_field = columns.get(key_letter)
        max_col = max(_col_index(letter) for letter in columns)
        key_col = _col_index(key_letter)
        rows: dict[int, dict] = {}
        row_by_key: dict[str, list[int]] = {}
        try:
            workbook = openpyxl.load_workbook(str(path), data_only=True)
        except Exception as exc:
            raise TraceError(f"产物工作簿不可读：{type(exc).__name__}: {exc}")
        try:
            if spec.sheet_name not in workbook.sheetnames:
                raise TraceError(
                    f"产物缺少模板工作表 {spec.sheet_name!r}")
            sheet = workbook[spec.sheet_name]
            max_row = int(sheet.max_row or 0)
            limit = min(max_row, spec.data_start_row + TRACE_MAX_ROWS)
            if limit < spec.data_start_row:
                return {
                    "path": path,
                    "spec": spec,
                    "sheet": spec.sheet_name,
                    "key_field": key_field,
                    "rows": {},
                    "row_by_key": {},
                    "integrity": integrity,
                    "artifact": artifact,
                }
            for row_number, values in enumerate(
                    sheet.iter_rows(min_row=spec.data_start_row,
                                    max_row=limit, min_col=1,
                                    max_col=max_col, values_only=True),
                    start=spec.data_start_row):
                item: dict[str, Any] = {}
                for letter, field in columns.items():
                    index = _col_index(letter) - 1
                    if index < len(values):
                        item[field] = values[index]
                rows[row_number] = item
                key_value = item.get(key_field) if key_field else None
                normalized = self._key_text(key_value)
                if normalized:
                    row_by_key.setdefault(normalized, []).append(row_number)
        finally:
            workbook.close()
        return {
            "path": path,
            "spec": spec,
            "sheet": spec.sheet_name,
            "key_field": key_field,
            "rows": rows,
            "row_by_key": row_by_key,
            "integrity": integrity,
            "artifact": artifact,
        }

    @staticmethod
    def _key_text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        return str(value).strip()

    def _read_workbook_cell(self, path: Path, sheet_name: str,
                            cell: str, *, formulas: bool = True) -> dict:
        column, row = _cell_parts(cell)
        if path.suffix.lower() == ".xls":
            try:
                import xlrd

                book = xlrd.open_workbook(str(path), on_demand=True)
                try:
                    sheet = book.sheet_by_name(sheet_name)
                    value = sheet.cell_value(row - 1, _col_index(column) - 1)
                finally:
                    book.release_resources()
            except Exception as exc:
                raise TraceError(
                    f"旧版 .xls 来源不可读：{type(exc).__name__}: {exc}")
            return {
                "raw": _display_value(value),
                "formula": None,
                "cached_value": _display_value(value),
                "cache_present": None,
                "raw_type": _raw_type(value),
                "formula_info": False,
                "note": "旧版 .xls 无公式/缓存信息可提取",
            }
        try:
            workbook = openpyxl.load_workbook(str(path), data_only=False)
        except Exception as exc:
            raise TraceError(
                f"来源工作簿不可读：{type(exc).__name__}: {exc}")
        try:
            if sheet_name not in workbook.sheetnames:
                raise TraceError(f"来源工作表 {sheet_name!r} 不存在")
            try:
                raw = workbook[sheet_name][cell.upper()].value
            except Exception as exc:
                raise TraceError(
                    f"来源单元格 {sheet_name}!{cell.upper()} 不可读："
                    f"{type(exc).__name__}: {exc}")
        finally:
            workbook.close()
        formula = raw if isinstance(raw, str) and raw.startswith("=") else None
        cached = raw
        cache_present = None
        if formula is not None and formulas:
            try:
                cached_book = openpyxl.load_workbook(str(path), data_only=True)
                try:
                    cached = cached_book[sheet_name][cell.upper()].value
                finally:
                    cached_book.close()
            except Exception:
                cached = None
            cache_present = cached is not None
        return {
            "raw": _display_value(raw),
            "formula": formula,
            "cached_value": _display_value(cached) if formula is not None else None,
            "cache_present": cache_present,
            "raw_type": _raw_type(raw),
            "formula_info": True,
        }

    # ------------------------------------------------------------------
    # 来源文件定位（只读、哈希复核）
    # ------------------------------------------------------------------
    def _locate_source_file(self, task: dict, version: int,
                            link: Optional[dict], snapshot: dict,
                            filename: str) -> dict:
        wanted = str(filename or "").strip()
        if not wanted:
            return {"available": False, "reason": "来源未记录文件名"}
        candidates: list[dict] = []
        payload = snapshot.get("payload") or {}
        for asset in payload.get("assets") or []:
            if str(asset.get("filename") or "") == wanted:
                candidates.append({
                    "filename": wanted,
                    "sha256": asset.get("sha256"),
                    "path": asset.get("path"),
                    "origin": "确认快照资产（不可变副本）",
                })
        if link:
            for row in self.db.fetchall(
                    "SELECT id, filename, sha256, path FROM batch_assets"
                    " WHERE batch_id = ? AND filename = ?",
                    (link["batch_id"], wanted)):
                candidates.append({
                    "filename": wanted,
                    "sha256": row["sha256"],
                    "path": row["path"],
                    "asset_id": row["id"],
                    "origin": "批次原始资产",
                })
        for row in self.db.fetchall(
                "SELECT filename, file_hash, path FROM task_inputs"
                " WHERE task_id = ? AND version = ? AND filename = ?",
                (task["id"], version, wanted)):
            candidates.append({
                "filename": wanted,
                "sha256": row["file_hash"],
                "path": row["path"],
                "origin": "任务输入",
            })
        distinct = {
            str(item.get("sha256") or "").strip().lower()
            for item in candidates if item.get("sha256")
        }
        if not candidates:
            return {"available": False, "reason": "来源文件未登记到本任务/本票"}
        if len(distinct) > 1:
            return {
                "available": False,
                "reason": "同名来源文件存在多个不同哈希，无法在不猜测的前提下定位",
                "candidates": [
                    {"filename": item["filename"], "sha256": item["sha256"],
                     "origin": item["origin"]}
                    for item in candidates
                ],
            }
        selected = candidates[0]
        path = Path(str(selected.get("path") or ""))
        root = Path(self.config.paths.runtime_dir).resolve()
        try:
            resolved = path.resolve()
        except OSError:
            return {"available": False, "reason": "来源路径不可解析"}
        if not is_within(resolved, root):
            return {"available": False, "reason": "来源路径越界，拒绝读取"}
        if not resolved.is_file():
            return {
                "available": False,
                "reason": "来源文件缺失（被清理或未复制）",
                "filename": wanted,
                "sha256": selected.get("sha256"),
                "origin": selected.get("origin"),
            }
        try:
            actual = sha256_file(resolved)
        except OSError as exc:
            return {"available": False, "reason": f"来源哈希不可读：{exc}"}
        recorded = str(selected.get("sha256") or "")
        return {
            "available": True,
            "filename": wanted,
            "sha256": recorded,
            "actual_sha256": actual,
            "hash_verified": actual == recorded,
            "origin": selected.get("origin"),
            "asset_id": selected.get("asset_id"),
            "batch_id": link.get("batch_id") if link else None,
            "path": resolved,
        }

    def _source_chain(self, task: dict, version: int, link: Optional[dict],
                      snapshot: dict, source: Any) -> dict:
        if not isinstance(source, dict):
            return {"available": False, "reason": "字段来源未记录"}
        kind = str(source.get("type") or "unknown")
        locator = {
            "type": kind,
            "filename": source.get("filename"),
            "sheet": source.get("sheet"),
            "cell": source.get("cell"),
            "table_index": source.get("table_index"),
            "row": source.get("row"),
            "detail": source.get("detail"),
            "message_id": source.get("message_id"),
        }
        result = {
            "available": False,
            "kind": kind,
            "locator": locator,
            "detail": source.get("detail"),
            "file": None,
            "cell": None,
            "reference": None,
            "reason": None,
        }
        filename = str(source.get("filename") or "").strip()
        sheet = str(source.get("sheet") or "").strip()
        cell = str(source.get("cell") or "").strip()
        if filename:
            located = self._locate_source_file(
                task, version, link, snapshot, filename)
            file_info = {
                key: value for key, value in located.items()
                if key != "path"
            }
            result["file"] = file_info
            if located.get("available"):
                if sheet and cell:
                    try:
                        result["cell"] = self._read_workbook_cell(
                            located["path"], sheet, cell)
                        result["available"] = True
                    except TraceError as exc:
                        result["reason"] = str(exc)
                else:
                    result["available"] = True
                    result["reason"] = "来源记录到文件但未记录精确 sheet/cell"
            else:
                result["reason"] = located.get("reason")
        elif kind in {"fixed", "user_input", "reference", "computed"}:
            # 这些来源没有单一原始单元格可读：如实展示处理期记录的业务
            # 说明/计算式，并标记为"非单元格来源"（不猜测定位）。
            result["available"] = bool(locator.get("detail"))
            result["reason"] = None if result["available"] else "来源未记录说明"
            if kind == "reference":
                result["reference"] = self._reference_context(task, version)
        elif kind in {"mail_html", "mail_text"}:
            result["available"] = True
            result["reason"] = "正文来源：记录表格/行定位，原始邮件未在本页展开"
        else:
            result["reason"] = "未知来源类型，无可靠定位"
        return result

    def _reference_context(self, task: dict, version: int) -> dict:
        version_dir = Path(self.config.tasks_dir) / str(task["id"]) / str(version)
        references_path = version_dir / "references.json"
        if not is_within(references_path, Path(self.config.tasks_dir).resolve()):
            return {"available": False, "reason": "参考快照路径越界"}
        if not references_path.is_file():
            return {"available": False,
                    "reason": "该版本未保存参考快照（历史/旧格式）"}
        try:
            digest = sha256_file(references_path)
            data = json.loads(references_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"available": False, "reason": f"参考快照不可读：{exc}"}
        machines = data.get("machines") if isinstance(data, dict) else None
        return {
            "available": True,
            "sha256": digest,
            "machine_count": len(machines) if isinstance(machines, list) else None,
            "recorded_version": task.get("config_version"),
            "note": "参考机型库逐版本快照；当前数据库后续编辑不改变本版本",
        }

    # ------------------------------------------------------------------
    # checks / approvals
    # ------------------------------------------------------------------
    def _checks(self, task: dict, version: int, *,
                record_key: Optional[str] = None,
                field: Optional[str] = None) -> dict:
        issues = []
        for issue in self.tasks.issues(str(task["id"]), version):
            if record_key and str(issue.get("record_key") or "") not in {
                    "", record_key}:
                continue
            if field and issue.get("field"):
                fields = {
                    part.strip() for part in str(issue["field"]).split(",")
                    if part.strip()
                }
                if field not in fields:
                    continue
            issues.append(_bounded(issue))
            if len(issues) >= TRACE_MAX_CHECKS:
                break
        layout = self.tasks.layout(str(task["id"]), version) or {}
        execution_checks = []
        mapping_confirmation = layout.get("mapping_confirmation") or {}
        for check in mapping_confirmation.get("effective_checks") or []:
            if not isinstance(check, dict):
                continue
            if record_key and str(check.get("record_key") or "") not in {
                    "", record_key}:
                continue
            execution_checks.append(_bounded(check))
            if len(execution_checks) >= TRACE_MAX_CHECKS:
                break
        return {
            "issues": issues,
            "issue_count": len(issues),
            "blocking_count": sum(1 for item in issues if item.get("blocking")),
            "layout_checks": _bounded(layout.get("checks") or []),
            "execution_checks": execution_checks,
            "mapping_confirmation": _bounded(mapping_confirmation),
            "layout_fingerprint": layout.get("fingerprint"),
        }

    def _approvals(self, task: dict, link: Optional[dict],
                   snapshot: dict) -> dict:
        result: dict[str, Any] = {
            "batch": None,
            "source_reviews": [],
            "proposal_decisions": [],
            "stage_events": [],
            "destination_events": [],
            "overrides": [],
        }
        if link:
            batch = link.get("batch") or {}
            result["batch"] = {
                "batch_id": link.get("batch_id"),
                "plan_id": link.get("plan_id"),
                "candidate_key": link.get("candidate_key"),
                "status": batch.get("status"),
                "confirmed_at": batch.get("confirmed_at"),
                "confirmed_by": batch.get("confirmed_by"),
                "confirmed_fingerprint": batch.get("confirmed_fingerprint"),
                "confirmed_plan_id": batch.get("confirmed_plan_id"),
            }
            for row in self.db.fetchall(
                    "SELECT * FROM source_reviews WHERE batch_id = ?"
                    " AND candidate_key = ? ORDER BY created_at",
                    (link["batch_id"], link["candidate_key"])):
                result["source_reviews"].append(_bounded(dict(row)))
            candidate_proposals = [
                proposal for proposal in self.proposals.list_proposals(
                    batch_id=str(link["batch_id"]))
                if str(proposal.get("candidate_key") or "") == str(
                    link["candidate_key"])
            ]
            for proposal in candidate_proposals:
                if proposal.get("status") == "pending" \
                        and not proposal.get("decided_at"):
                    continue
                result["proposal_decisions"].append({
                    "proposal_id": proposal.get("proposal_id"),
                    "status": proposal.get("status"),
                    "decided_by": proposal.get("decided_by"),
                    "decided_at": proposal.get("decided_at"),
                    "reason": proposal.get("decision_reason"),
                })
            ids = [
                str(proposal["proposal_id"])
                for proposal in candidate_proposals
            ]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                for row in self.db.fetchall(
                        f"SELECT * FROM mapping_stage_events"
                        f" WHERE proposal_id IN ({placeholders})"
                        f" ORDER BY created_at, id", ids):
                    result["stage_events"].append(_bounded(dict(row)))
        for event in self.tasks.events(str(task["id"]), limit=500):
            if event.get("code") == "batch_destination_confirmed":
                result["destination_events"].append(_bounded(event))
        result["overrides"] = _bounded(self.tasks.overrides(str(task["id"])))
        return result

    # ------------------------------------------------------------------
    # 字段级追溯核心
    # ------------------------------------------------------------------
    def _provenance_rows(self, task: dict, version: int,
                         record_key: str,
                         row_index: Optional[int] = None) -> list[dict]:
        rows = [
            row for row in self.tasks.provenance(str(task["id"]), version)
            if str(row.get("record_key") or "") == record_key
        ]
        if row_index is not None:
            exact = [row for row in rows
                     if row.get("row_index") == row_index]
            if exact:
                return exact
            # 历史行没有 row_index：保留记录键匹配，由调用方标注歧义；
            # 绝不在多个同键行中静默任取一行。
            return rows
        return rows

    @staticmethod
    def _normalization(task: dict, version: int, record_key: str,
                       field: str) -> Optional[dict]:
        layout = task.get("_layout") or {}
        for item in layout.get("corrections") or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("record_key") or "") == record_key \
                    and str(item.get("field") or "") == field:
                return _bounded(item)
        return None

    @staticmethod
    def _field_provenance(rows: list[dict], spec: Any,
                          field: str) -> Optional[dict]:
        alias = _FIELD_ALIASES.get(spec.key, {}).get(field, field) \
            if spec is not None else field
        for row in rows:
            if str(row.get("field") or "") == alias:
                return row
        for row in rows:
            if str(row.get("field") or "") == field:
                return row
        return None

    def _field_chain(self, task: dict, version: int, link: Optional[dict],
                     snapshot: dict, artifact: Optional[dict],
                     record_key: str, field: str,
                     output_value: Any, output_cell: Optional[str],
                     grid: Optional[dict], normalization: Optional[dict],
                     row_index: Optional[int] = None,
                     include_record_fields: bool = True) -> dict:
        rows = self._provenance_rows(task, version, record_key, row_index)
        spec = grid["spec"] if grid else None
        alias = _FIELD_ALIASES.get(spec.key, {}).get(field, field) \
            if spec is not None else field
        matching = [
            row for row in rows
            if str(row.get("field") or "") in {alias, field}
        ]
        ambiguous = len(matching) > 1
        provenance = matching[0] if matching else None
        source = None
        standard_value = None
        if provenance is not None:
            standard_value = provenance.get("value")
            source = self._source_chain(
                task, version, link, snapshot, provenance.get("source_ref"))
        expected_value = standard_value
        normalized = False
        if normalization is not None and normalization.get("after") is not None:
            expected_value = normalization.get("after")
            normalized = True
        if provenance is None:
            matches = None
            match_note = "该输出字段没有处理期字段来源记录"
        elif output_value in (None, "") and expected_value in (None, ""):
            matches = True
            match_note = "输出与来源均为空"
        else:
            matches = _values_match(expected_value, output_value)
            match_note = "输出值与标准值一致"
            if normalized and matches:
                match_note = "规范化后的标准值与输出一致"
            elif not matches:
                match_note = "输出值与标准值不一致：产物可能被改动或版本错配"
        return {
            "record_key": record_key,
            "field": field,
            "row_index": row_index,
            "output_cell": output_cell,
            "output_value": _display_value(output_value),
            "standard_value": _display_value(standard_value),
            "expected_value": _display_value(expected_value),
            "matches_output": matches,
            "match_note": match_note,
            "normalization": normalization,
            "ambiguous_provenance": ambiguous,
            "provenance": _bounded(provenance) if provenance is not None else None,
            "source": source,
            "all_record_fields": [
                {
                    "field": row.get("field"),
                    "value": _display_value(row.get("value")),
                }
                for row in rows[:TRACE_MAX_RECORD_FIELDS]
            ] if include_record_fields else [],
        }

    def _warnings(self, grid: Optional[dict], snapshot: dict,
                  chains: list[dict], template: Optional[dict]) -> list[str]:
        warnings: list[str] = []
        if grid and not grid["integrity"].get("ok"):
            warnings.append(grid["integrity"].get("error")
                            or "产物哈希不一致")
        if snapshot.get("applicable") and not snapshot.get("ok"):
            warnings.append(snapshot.get("error")
                            or "快照复核未通过，映射/提案证据不可信")
        for chain in chains:
            if chain.get("ambiguous_provenance"):
                warnings.append(
                    f"字段 {chain.get('field')} 存在多个同键来源行："
                    "历史数据缺行号，无法在不猜测的前提下唯一定位")
            source = chain.get("source") or {}
            file_info = source.get("file") or {}
            if file_info and file_info.get("available") is False:
                warnings.append(
                    f"来源 {file_info.get('filename')}: "
                    f"{file_info.get('reason')}")
            if file_info.get("hash_verified") is False:
                warnings.append(
                    f"来源 {file_info.get('filename')} 的字节哈希与登记不符")
            if chain.get("matches_output") is False:
                warnings.append(
                    f"字段 {chain.get('field')} 输出值与标准值不一致")
        if template and template.get("hash_match") is False:
            warnings.append("当前模板字节与产物登记模板哈希不一致（模板已变更）")
        return warnings

    def _completeness(self, snapshot: dict, mapping: Optional[dict],
                      chains: list[dict], template: Optional[dict],
                      artifact: Optional[dict],
                      batch_bound: bool, *, grid: Optional[dict] = None) -> dict:
        missing: list[str] = []
        not_applicable: list[str] = []
        if batch_bound:
            if not snapshot.get("applicable"):
                missing.append("确认快照")
            elif not snapshot.get("ok"):
                missing.append("快照可信校验")
            if mapping is None:
                missing.append("冻结映射版本")
        else:
            not_applicable.append("冻结映射/确认快照（旧单票路径）")
        if artifact is None:
            missing.append("输出 artifact")
        if not chains:
            missing.append("record/field")
        elif all(chain.get("provenance") is None for chain in chains):
            missing.append("标准值来源记录")
        for chain in chains:
            if chain.get("ambiguous_provenance"):
                warnings.append(
                    f"字段 {chain.get('field')} 存在多个同键来源行："
                    "历史数据缺行号，无法在不猜测的前提下唯一定位")
            source = chain.get("source") or {}
            if not source.get("available"):
                missing.append(f"来源证据（{chain.get('field')}）")
                break
        if template is None:
            missing.append("模板契约")
        elif not template.get("recorded_sha256"):
            missing.append("模板哈希（历史产物未登记）")
        warnings = self._warnings(grid, snapshot, chains, template)
        # 区分“完整性被破坏/值不一致”（untrusted）与“历史数据本来没记录
        # 或被清理”（partial）。缺文件不等于被篡改，不能夸大成不可信。
        untrusted = False
        if grid is not None and not grid["integrity"].get("ok"):
            untrusted = True
        if snapshot.get("applicable") and not snapshot.get("ok"):
            untrusted = True
        if template is not None and template.get("hash_match") is False:
            untrusted = True
        for chain in chains:
            if chain.get("matches_output") is False:
                untrusted = True
            file_info = (chain.get("source") or {}).get("file") or {}
            if file_info.get("hash_verified") is False:
                untrusted = True
        if untrusted:
            status = "untrusted"
        elif missing:
            status = "partial"
        elif not_applicable and not batch_bound:
            status = "legacy_complete"
        else:
            status = "complete"
        return {
            "status": status,
            "missing": missing,
            "not_applicable": not_applicable,
            "label": {
                "complete": "完整（含冻结映射/快照/来源哈希/模板哈希）",
                "legacy_complete": "完整（旧单票路径；无冻结映射/快照）",
                "partial": "部分（存在未记录的环节）",
                "untrusted": "不可信（哈希/值一致性复核失败）",
            }[status],
        }

    # ------------------------------------------------------------------
    # 公开追溯查询
    # ------------------------------------------------------------------
    def task_overview(self, task_id: str, version: Any = None) -> dict:
        task = self._task(task_id)
        selected = self._version(task, version)
        link = self._batch_link(str(task["id"]))
        snapshot = self._snapshot_info(str(task["id"]), link)
        mapping = self._snapshot_mapping(str(task["id"]), snapshot)
        artifacts = []
        for artifact in self.tasks.artifacts(str(task["id"]), selected):
            spec = self._spec(artifact)
            artifacts.append({
                **artifact,
                "spec_key": spec.key if spec else None,
                "spec_sheet": spec.sheet_name if spec else None,
                "template": self._template_info(artifact),
            })
        provenance = self.tasks.provenance(str(task["id"]), selected)
        record_keys = sorted({
            str(item.get("record_key")) for item in provenance
            if item.get("record_key")
        })
        jobs = self.model_jobs.list_jobs(task_id=str(task["id"]), limit=100)
        if link:
            jobs += [
                job for job in self.model_jobs.list_jobs(
                    batch_id=str(link["batch_id"]), limit=200)
                if str(job.get("candidate_key") or "") == str(
                    link["candidate_key"])
            ]
        deduped_jobs = {job["id"]: job for job in jobs}
        return {
            "task": task,
            "version": selected,
            "versions": [
                dict(row) for row in self.db.fetchall(
                    "SELECT * FROM task_versions WHERE task_id = ?"
                    " ORDER BY version DESC", (str(task["id"]),))
            ],
            "batch": link,
            "snapshot": {key: value for key, value in snapshot.items()
                         if key != "payload"},
            "mapping": mapping,
            "artifacts": artifacts,
            "record_keys": record_keys[:TRACE_MAX_RECORD_FIELDS],
            "provenance_count": len(provenance),
            "jobs": [self._job_public(job)
                     for job in sorted(deduped_jobs.values(),
                                       key=lambda item: item["created_at"])],
            "ai_mode": self._mode(),
            "checks": self._checks(task, selected),
        }

    def trace_cell(self, task_id: str, artifact_id: Any, cell: str,
                   sheet: Optional[str] = None) -> dict:
        task = self._task(task_id)
        artifact = self._artifact(str(task["id"]), artifact_id)
        version = int(artifact["version"])
        grid = self._output_grid(artifact)
        spec = grid["spec"]
        if sheet and str(sheet).strip() != spec.sheet_name:
            raise TraceError(
                f"工作表 {sheet!r} 不属于模板契约（只允许 {spec.sheet_name!r}）")
        column, row_number = _cell_parts(cell)
        fields = {letter: field for letter, field in spec.columns}
        field = fields.get(column)
        if field is None:
            raise TraceError(
                f"列 {column} 不在模板契约列映射中，无法追溯")
        row = grid["rows"].get(row_number)
        if row is None:
            raise TraceError(
                f"第 {row_number} 行不在数据区（起始行 {spec.data_start_row}）")
        key_value = row.get(grid["key_field"]) if grid["key_field"] else None
        record_key = self._key_text(key_value)
        if not record_key:
            raise TraceError(
                f"第 {row_number} 行缺少记录键列 {_KEY_COLUMN.get(spec.key)}："
                "该行不在已登记的业务数据中")
        link = self._batch_link(str(task["id"]))
        snapshot = self._snapshot_info(str(task["id"]), link)
        mapping = self._snapshot_mapping(str(task["id"]), snapshot)
        task_layout = self.tasks.layout(str(task["id"]), version) or {}
        task_for_norm = {**task, "_layout": task_layout}
        normalization = self._normalization(
            task_for_norm, version, record_key, field)
        output_value = row.get(field)
        row_index = row_number - int(spec.data_start_row)
        chain = self._field_chain(
            task, version, link, snapshot, artifact, record_key, field,
            output_value, f"{column}{row_number}", grid, normalization,
            row_index=row_index)
        template = self._template_info(artifact)
        completeness = self._completeness(
            snapshot, mapping, [chain], template, artifact, bool(link),
            grid=grid)
        return {
            "kind": "cell",
            "task": task,
            "version": version,
            "artifact": artifact,
            "sheet": spec.sheet_name,
            "cell": f"{column}{row_number}",
            "column": column,
            "field": field,
            "row": row_number,
            "record_key": record_key,
            "output_value": _display_value(output_value),
            "chain": chain,
            "mapping": mapping,
            "checks": self._checks(task, version,
                                   record_key=record_key, field=field),
            "approvals": self._approvals(task, link, snapshot),
            "snapshot": {key: value for key, value in snapshot.items()
                         if key != "payload"},
            "template": template,
            "completeness": completeness,
            "warnings": self._warnings(grid, snapshot, [chain], template),
            "ai_mode": self._mode(),
        }

    def trace_record(self, task_id: str, record_key: str,
                     field: Optional[str] = None) -> dict:
        task = self._task(task_id)
        key_text = str(record_key or "").strip()
        if not key_text or len(key_text) > 200:
            raise TraceError("record_key 缺失或过长")
        field_text = str(field or "").strip()
        if len(field_text) > 100:
            raise TraceError("field 过长")
        version = int(task["version"])
        provenance_rows = self._provenance_rows(task, version, key_text)
        link = self._batch_link(str(task["id"]))
        snapshot = self._snapshot_info(str(task["id"]), link)
        mapping = self._snapshot_mapping(str(task["id"]), snapshot)
        artifacts = self.tasks.artifacts(str(task["id"]), version)
        grids: list[dict] = []
        for artifact in artifacts:
            if self._spec(artifact) is None:
                continue
            try:
                grid = self._output_grid(artifact)
            except TraceError:
                continue
            if grid["row_by_key"].get(key_text):
                grids.append(grid)
        if not provenance_rows and not grids:
            raise KeyError(record_key)

        # 输出行身份：优先使用 provenance.row_index（P4 起）；历史行
        # 没有 row_index 时退化为按记录键展示并显式标注歧义。
        targets: list[dict] = []
        seen_rows: set[tuple] = set()
        for grid in grids:
            for row_number in grid["row_by_key"].get(key_text, []):
                row_index = row_number - int(grid["spec"].data_start_row)
                marker = (grid["artifact"]["id"], row_number)
                if marker in seen_rows:
                    continue
                seen_rows.add(marker)
                targets.append({"grid": grid, "row": row_number,
                                "row_index": row_index})
        if not targets:
            row_indexes = sorted({
                row["row_index"] for row in provenance_rows
                if row.get("row_index") is not None
            })
            for row_index in row_indexes or [None]:
                targets.append({"grid": None, "row": None,
                                "row_index": row_index})

        fields: list[str] = []
        seen_fields: set[str] = set()
        if field_text:
            fields = [field_text]
        else:
            for row in provenance_rows:
                name = str(row.get("field") or "")
                if name and name not in seen_fields:
                    seen_fields.add(name)
                    fields.append(name)
            for target in targets:
                grid = target["grid"]
                if grid is None:
                    continue
                for _, field_name in grid["spec"].columns:
                    if field_name not in seen_fields:
                        seen_fields.add(field_name)
                        fields.append(field_name)
            fields = fields[:TRACE_MAX_RECORD_FIELDS]

        task_layout = self.tasks.layout(str(task["id"]), version) or {}
        task_for_norm = {**task, "_layout": task_layout}
        chains: list[dict] = []
        for target in targets:
            grid = target["grid"]
            row_number = target["row"]
            row_index = target["row_index"]
            for field_name in fields:
                normalization = self._normalization(
                    task_for_norm, version, key_text, field_name)
                output_value = None
                output_cell = None
                letter = None
                if grid is not None:
                    letter = next(
                        (column for column, column_field
                         in grid["spec"].columns
                         if column_field == field_name), None)
                    if row_number is not None and letter is not None:
                        output_value = grid["rows"][row_number].get(field_name)
                        output_cell = f"{letter}{row_number}"
                chain = self._field_chain(
                    task, version, link, snapshot,
                    grid["artifact"] if grid else None, key_text, field_name,
                    output_value, output_cell, grid, normalization,
                    row_index=row_index,
                    include_record_fields=bool(field_text))
                chain["row_index"] = row_index
                chains.append(chain)

        template = self._template_info(grids[0]["artifact"]) if grids else None
        completeness = self._completeness(
            snapshot, mapping, chains, template,
            grids[0]["artifact"] if grids else None, bool(link),
            grid=grids[0] if grids else None)
        return {
            "kind": "record",
            "task": task,
            "version": version,
            "record_key": key_text,
            "field": field_text or None,
            "row_indexes": [target["row_index"] for target in targets],
            "chains": chains,
            "artifacts": [
                {"artifact": grid["artifact"],
                 "template": self._template_info(grid["artifact"]),
                 "rows": grid["row_by_key"].get(key_text, [])}
                for grid in grids
            ],
            "mapping": mapping,
            "checks": self._checks(task, version,
                                   record_key=key_text,
                                   field=field_text or None),
            "approvals": self._approvals(task, link, snapshot),
            "snapshot": {key: value for key, value in snapshot.items()
                         if key != "payload"},
            "template": template,
            "completeness": completeness,
            "warnings": self._warnings(
                grids[0] if grids else None, snapshot, chains, template),
            "ai_mode": self._mode(),
        }

    # ------------------------------------------------------------------
    # 批次识别/建议/异步作业视图（P4.1）
    # ------------------------------------------------------------------
    def _bundle_for_candidate(self, batch_id: str, plan_id: str,
                              candidate_key: str) -> tuple[Optional[Any], Optional[str]]:
        try:
            resolved = self.model_jobs.authorized_scope_for_candidate(
                batch_id=batch_id, plan_id=plan_id,
                candidate_key=candidate_key)
            return resolved, None
        except Exception as exc:
            return None, f"{type(exc).__name__}: {exc}"

    def _rule_status(self, batch_id: str, plan: dict, candidate: dict,
                     resolved: Optional[dict], error: Optional[str]) -> dict:
        if resolved is None:
            return {"available": False, "error": error,
                    "matches": [], "match_count": None,
                    "detected_profiles": []}
        try:
            from cater.core.mapping import detect_profiles

            from .mapping_confirm import _candidate_conditions
            from .registry import rule_applies

            bundle = resolved["bundle"]
            detected = sorted(detect_profiles(bundle))
            kind = str(candidate.get("kind") or "unknown")
            conditions = _candidate_conditions(candidate)
            matches: list[dict] = []
            for rule in self.registry.list_rules(status="enabled"):
                applies = rule.get("applies_to") or {}
                pinned = applies.get("profile")
                if pinned is not None and pinned not in detected:
                    continue
                if rule_applies(rule, kind=kind, profile=pinned,
                                conditions=conditions) is None:
                    matches.append({
                        "rule_key": rule["rule_key"],
                        "version": rule["version"],
                        "name": rule.get("name"),
                        "profile_refs": rule.get("profile_refs") or [],
                    })
            return {
                "available": True,
                "matches": matches,
                "match_count": len(matches),
                "detected_profiles": detected,
                "candidate_kind": kind,
            }
        except Exception as exc:
            return {"available": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "matches": [], "match_count": None,
                    "detected_profiles": []}

    def _jobs_for_batch(self, batch_id: str) -> list[dict]:
        jobs = self.model_jobs.list_jobs(batch_id=batch_id, limit=500)
        return sorted(jobs, key=lambda item: item.get("created_at") or "")

    def _proposals_for_batch(self, batch_id: str) -> list[dict]:
        return self.proposals.list_proposals(batch_id=batch_id)

    @staticmethod
    def _recognition(plan: dict, candidate: dict,
                     rule_status: dict, jobs: list[dict],
                     proposals: list[dict]) -> dict:
        blocking = [
            issue for issue in (candidate.get("issues") or [])
            if issue.get("blocking")
        ]
        if not plan.get("batch_ready") or blocking \
                or candidate.get("needs_confirmation"):
            return {"code": "blocked", "label": "存在阻断问题",
                    "reason": "需人工核对/调整后才能建票"}
        if rule_status.get("available") and rule_status.get("match_count") == 1:
            match = rule_status["matches"][0]
            return {"code": "rule_matched",
                    "label": f"规则命中 {match['rule_key']}@{match['version']}",
                    "reason": "已知规则优先，零模型调用即可准备映射"}
        if rule_status.get("available") and (rule_status.get("match_count") or 0) > 1:
            return {"code": "ambiguous", "label": "多规则同时命中",
                    "reason": "不得任取，需要人工选择/重新分析"}
        pending = [item for item in proposals if item.get("status") == "pending"]
        if pending:
            return {"code": "suggestion_pending",
                    "label": "有 pending 模型建议",
                    "reason": "可在例外确认页审阅并本票 stage（不是采用）"}
        latest = jobs[-1] if jobs else None
        if latest and latest.get("status") in {"pending", "running"}:
            return {"code": "analyzing",
                    "label": f"分析中（{latest['status']}）",
                    "reason": "异步作业在后台运行，不阻塞页面"}
        if latest and latest.get("status") == "failed":
            return {"code": "model_failed", "label": "模型分析失败",
                    "reason": latest.get("error") or "请查看作业详情"}
        return {"code": "recognized", "label": "已识别，待人工确认",
                "reason": "当前无唯一规则命中"}

    def batch_overview(self, batch_id: str, *,
                       plan_id: Optional[str] = None) -> dict:
        batch = self.batches.require_batch(batch_id)
        plans = self.batches.plans(batch_id)
        selected_id = plan_id or batch.get("current_plan_id")
        plan = next((item for item in plans if item["id"] == selected_id), None)
        if plan is None and plans:
            plan = plans[-1]
        preview = json.loads(str(plan["preview_json"])) if plan else {}
        jobs = self._jobs_for_batch(batch_id)
        proposals = self._proposals_for_batch(batch_id)
        plans_by_id = {str(item["id"]): item for item in plans}
        jobs_by_candidate: dict[str, list[dict]] = {}
        for job in jobs:
            key = str(job.get("candidate_key") or "")
            if key:
                jobs_by_candidate.setdefault(key, []).append(job)
        current_plan_id = str(batch.get("current_plan_id") or "")
        proposals_by_candidate: dict[str, list[dict]] = {}
        public_proposals: list[dict] = []
        for proposal in proposals:
            item = self._proposal_public(proposal)
            plan_row = plans_by_id.get(str(proposal.get("plan_id") or ""))
            item["plan_version"] = plan_row.get("version") if plan_row else None
            # “过期”永远相对批次真实 current_plan_id，而不是页面正在
            # 查看的旧方案（查看旧方案不能把旧提案洗成当前）。
            item["plan_current"] = bool(
                plan_row and current_plan_id
                and str(plan_row["id"]) == current_plan_id)
            item["stale_plan"] = bool(
                plan_row and current_plan_id
                and str(plan_row["id"]) != current_plan_id
                and proposal.get("status") == "pending")
            public_proposals.append(item)
            key = str(proposal.get("candidate_key") or "")
            if key:
                proposals_by_candidate.setdefault(key, []).append(item)
        candidates: list[dict] = []
        if plan:
            for candidate in (preview.get("candidates") or [])[:50]:
                key = str(candidate.get("candidate_id") or "")
                resolved, error = self._bundle_for_candidate(
                    batch_id, str(plan["id"]), key)
                rule_status = self._rule_status(
                    batch_id, plan, candidate, resolved, error)
                candidate_jobs = [
                    self._job_public(job)
                    for job in jobs_by_candidate.get(key, [])
                ]
                candidate_proposals = [
                    self._proposal_public(item)
                    for item in proposals_by_candidate.get(key, [])
                ]
                candidates.append({
                    "candidate": candidate,
                    "candidate_key": key,
                    "rule_status": rule_status,
                    "jobs": candidate_jobs,
                    "proposals": candidate_proposals,
                    "recognition": self._recognition(
                        plan, candidate, rule_status, candidate_jobs,
                        candidate_proposals),
                })
        return {
            "batch": batch,
            "plan": plan,
            "preview": preview,
            "candidates": candidates,
            "jobs": [self._job_public(job) for job in jobs],
            "proposals": public_proposals,
            "ai_mode": self._mode(),
        }

    def candidate_review(self, batch_id: str, candidate_key: str,
                         *, plan_id: Optional[str] = None) -> dict:
        overview = self.batch_overview(batch_id, plan_id=plan_id)
        plan = overview.get("plan")
        if plan is None:
            raise KeyError(batch_id)
        candidate = next(
            (item for item in (overview.get("preview") or {}).get(
                "candidates") or []
             if str(item.get("candidate_id")) == candidate_key),
            None,
        )
        if candidate is None:
            raise KeyError(candidate_key)
        resolved, error = self._bundle_for_candidate(
            batch_id, str(plan["id"]), candidate_key)
        rule_status = self._rule_status(
            batch_id, plan, candidate, resolved, error)
        jobs = [job for job in overview["jobs"]
                if str(job.get("candidate_key") or "") == candidate_key]
        proposals = [item for item in overview["proposals"]
                     if str(item.get("candidate_key") or "") == candidate_key]
        issue_evidence = self._issue_evidence(batch_id, candidate)
        proposal_evidence: dict[str, list] = {}
        if resolved is not None:
            for proposal in proposals:
                if proposal.get("status") != "pending" and not proposal.get(
                        "frozen_block"):
                    continue
                proposal_evidence[str(proposal["proposal_id"])] = \
                    self._proposal_evidence(proposal, resolved["bundle"])
        return {
            "batch": overview["batch"],
            "plan": plan,
            "candidate": candidate,
            "candidate_key": candidate_key,
            "rule_status": rule_status,
            "jobs": jobs,
            "proposals": proposals,
            "recognition": self._recognition(
                plan, candidate, rule_status, jobs, proposals),
            "issue_evidence": issue_evidence,
            "proposal_evidence": proposal_evidence,
            "ai_mode": overview["ai_mode"],
            "bundle_error": error,
        }

    def _batch_asset(self, batch_id: str, filename: str) -> Optional[dict]:
        row = self.db.fetchone(
            "SELECT * FROM batch_assets WHERE batch_id = ? AND filename = ?"
            " ORDER BY id LIMIT 1", (batch_id, filename))
        return dict(row) if row is not None else None

    def _issue_evidence(self, batch_id: str, candidate: dict) -> list[dict]:
        seen: set[tuple] = set()
        result: list[dict] = []
        for issue in candidate.get("issues") or []:
            for source in issue.get("sources") or []:
                if not isinstance(source, dict):
                    continue
                filename = str(source.get("filename") or "")
                sheet = str(source.get("sheet") or "")
                cell = str(source.get("cell") or "")
                marker = (filename, sheet, cell, str(source.get("type") or ""))
                if marker in seen or len(result) >= TRACE_MAX_EVIDENCE_CELLS:
                    continue
                seen.add(marker)
                item = {
                    "issue_code": issue.get("code"),
                    "issue_message": _bounded(issue.get("message")),
                    "required_action": _bounded(issue.get("required_action")),
                    "source": _bounded(source),
                    "file": None,
                    "cell": None,
                    "error": None,
                }
                if filename:
                    asset = self._batch_asset(batch_id, filename)
                    if asset is None:
                        item["error"] = "附件不在本批次资产中"
                    else:
                        item["file"] = {
                            "filename": asset.get("filename"),
                            "sha256": asset.get("sha256"),
                            "size_bytes": asset.get("size_bytes"),
                            "asset_id": asset.get("id"),
                        }
                        if sheet and cell:
                            path = Path(str(asset.get("path") or ""))
                            root = Path(self.config.paths.runtime_dir).resolve()
                            try:
                                resolved_path = path.resolve()
                            except OSError:
                                resolved_path = path
                            if not is_within(resolved_path, root) \
                                    or not resolved_path.is_file():
                                item["error"] = "来源文件缺失或路径越界"
                            elif sha256_file(resolved_path) != str(
                                    asset.get("sha256")):
                                item["error"] = "来源文件哈希与批次资产不符"
                            else:
                                try:
                                    item["cell"] = self._read_workbook_cell(
                                        resolved_path, sheet, cell)
                                except TraceError as exc:
                                    item["error"] = str(exc)
                result.append(item)
        return result

    def _proposal_evidence(self, proposal: dict, bundle: Any) -> list[dict]:
        payload = proposal.get("payload") or {}
        region_ids: list[str] = list(payload.get("region_refs") or [])
        for mapping in payload.get("field_mappings") or []:
            op = mapping.get("op") or {}
            if isinstance(op, dict) and op.get("region"):
                region_ids.append(str(op["region"]))
        for link in payload.get("identity_links") or []:
            for side in ("left", "right"):
                region = (link.get(side) or {}).get("region")
                if region:
                    region_ids.append(str(region))
        for exclusion in payload.get("exclusions") or []:
            if exclusion.get("region"):
                region_ids.append(str(exclusion["region"]))
        wanted = list(dict.fromkeys(region_ids))
        by_id = {region.region_id: region for region in bundle.regions}
        sources = {
            source.source_id: source for source in bundle.sources
        }
        result: list[dict] = []
        seen_cells = 0
        for region_id in wanted:
            region = by_id.get(region_id)
            if region is None:
                result.append({"region_id": region_id,
                               "error": "提案引用的区域不在当前证据束中"})
                continue
            source = sources.get(region.source_id)
            cells = []
            for cell in region.cells[:12]:
                if seen_cells >= TRACE_MAX_EVIDENCE_CELLS:
                    break
                seen_cells += 1
                cells.append(_bounded(cell.to_dict()))
            result.append({
                "region_id": region_id,
                "kind": region.kind,
                "locator": _bounded(region.locator),
                "source_filename": source.filename if source else None,
                "source_sha256": source.sha256 if source else None,
                "formula_info": region.formula_info,
                "truncated": region.truncated,
                "cells": cells,
            })
        return result

    # ------------------------------------------------------------------
    # 显式窄动作（仍然只调用既有服务；不新增采用旁路）
    # ------------------------------------------------------------------
    def _pending_proposals(self, batch_id: str, plan_id: str,
                           candidate_key: str) -> list[dict]:
        return [
            item for item in self.proposals.list_proposals(
                batch_id=batch_id, status="pending")
            if str(item.get("plan_id") or "") == plan_id
            and str(item.get("candidate_key") or "") == candidate_key
        ]

    def _record_review_event(self, batch_id: str, plan_id: str, action: str,
                             actor: str, detail: dict) -> None:
        try:
            self.db.insert(
                "INSERT INTO batch_events (batch_id, plan_id, action, actor,"
                " detail_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (batch_id, plan_id, action, actor,
                 json.dumps(detail, ensure_ascii=False, default=str),
                 utc_now()),
            )
        except Exception:
            # 审计落库失败不应静默：记录日志，但业务动作按调用方结果处理。
            try:
                self.logger.exception("review_event_failed", None,
                                      batch_id=batch_id, action=action)
            except Exception:
                pass

    def analyze_candidate(self, batch_id: str, *, candidate_key: str,
                          plan_id: str, actor: str, reason: str,
                          reanalyze: bool = False) -> dict:
        if not isinstance(actor, str) or not actor.strip():
            raise TraceError("必须提供真实 actor")
        if not isinstance(reason, str) or not reason.strip():
            raise TraceError("必须填写分析/重新分析的业务理由")
        if len(reason) > 500:
            raise TraceError("理由过长（最多 500 字）")
        batch = self.batches.require_batch(batch_id)
        if str(batch.get("status")) != "open":
            raise TraceError(
                f"批次状态 {batch.get('status')} 不允许提交分析")
        plan = self.batches.require_plan(plan_id)
        if str(plan["batch_id"]) != batch_id \
                or str(plan["id"]) != str(batch.get("current_plan_id")):
            raise TraceError("方案版本已过期：请刷新页面后按当前方案重试")
        preview = json.loads(str(plan["preview_json"]))
        if not any(str(item.get("candidate_id")) == candidate_key
                   for item in preview.get("candidates") or []):
            raise KeyError(candidate_key)
        mode = self._mode()
        if mode == "off":
            raise TraceError(
                "ai.mode=off：模型分析未启用（零 provider 调用）。"
                "需要先在设置页显式切换模式并填写审计理由；"
                "已启用的规则路径不受影响。")
        latest = self.db.fetchone(
            "SELECT id, status, suggestion_status FROM model_jobs"
            " WHERE batch_id = ? AND candidate_key = ?"
            " AND role = 'document_understanding'"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (batch_id, candidate_key))
        if latest is not None and str(latest["status"]) in {
                "pending", "running"}:
            raise TraceError(
                f"已有在途分析作业 {latest['id']}（{latest['status']}）："
                "请等待完成或先取消，不重复提交")
        pending = self._pending_proposals(
            batch_id, str(plan["id"]), candidate_key)
        idempotency_key = None
        if reanalyze:
            if latest is None:
                reanalyze = False
            elif pending:
                raise TraceError(
                    "该票仍有 pending 模型提案：请先拒绝该提案（保留审计）"
                    "或直接对其 staging，不能同时生成并存的 pending 提案")
            else:
                idempotency_key = "reanalyze:" + sha256_text(
                    f"{batch_id}:{candidate_key}:{plan['id']}:{latest['id']}")
        route = self.model_jobs.route_candidate(
            batch_id=batch_id, candidate_key=candidate_key,
            actor=actor.strip(), idempotency_key=idempotency_key)
        self._record_review_event(
            batch_id, str(plan["id"]),
            "model_reanalysis_requested" if reanalyze
            else "model_analysis_requested",
            actor.strip(),
            {"candidate_key": candidate_key, "reason": reason.strip(),
             "route": {key: value for key, value in route.items()
                       if key in {"action", "job_id", "rule",
                                  "model_calls", "ambiguous_rules"}}})
        return route

    def stage_candidate(self, batch_id: str, *, candidate_key: str,
                        plan_id: str, proposal_id: str, actor: str,
                        reason: str) -> dict:
        if not isinstance(reason, str) or not reason.strip():
            raise TraceError("必须填写本票 staging 的业务理由")
        proposal = self.proposals.get_proposal(proposal_id)
        if proposal is None:
            raise KeyError(proposal_id)
        if str(proposal.get("batch_id") or "") != batch_id \
                or str(proposal.get("candidate_key") or "") != candidate_key:
            raise KeyError(proposal_id)
        if str(proposal.get("plan_id") or "") != str(plan_id):
            raise TraceError(
                "该提案绑定的是旧方案版本：不能套用当前方案，请重新分析")
        return self.service.mapping_confirm.stage_proposal(
            proposal_id, batch_id=batch_id, plan_id=plan_id,
            candidate_key=candidate_key, actor=actor, reason=reason.strip())

    def reject_candidate_proposal(self, batch_id: str, *,
                                  proposal_id: str, actor: str,
                                  reason: str) -> dict:
        if not isinstance(reason, str) or not reason.strip():
            raise TraceError("必须填写拒绝理由（保留审计）")
        proposal = self.proposals.get_proposal(proposal_id)
        if proposal is None:
            raise KeyError(proposal_id)
        if str(proposal.get("batch_id") or "") != batch_id:
            raise KeyError(proposal_id)
        if str(proposal.get("status") or "") != "pending":
            raise TraceError(
                f"提案状态为 {proposal.get('status')}：只有 pending 提案可拒绝")
        return self.service.mapping_confirm.finalize_proposal(
            proposal_id, adopted=False, actor=actor, reason=reason.strip())

    # ------------------------------------------------------------------
    # 模型作业/规则查询（P4.4）
    # ------------------------------------------------------------------
    @staticmethod
    def _job_public(job: dict, *, include_payload: bool = False) -> dict:
        from cater.core.model.output import redact_tree

        out: dict[str, Any] = {}
        for key in _JOB_SAFE_KEYS:
            if key in job:
                out[key] = _bounded(job[key])
        # 列表/批次页只展示有界摘要；完整（已脱敏）输入/输出只在
        # 作业详情页按需展开，避免大 packet 进入每个页面。
        for key in ("reject_reasons", "error", "request_versions"):
            if key in job:
                redacted, _ = redact_tree(job[key])
                out[key] = _bounded(redacted)
        if include_payload:
            for key in ("result", "input"):
                if job.get(key) is not None:
                    redacted, _ = redact_tree(job[key])
                    out[key] = _bounded(redacted)
        if job.get("evidence_index") is not None:
            index = job["evidence_index"]
            out["evidence_index_counts"] = {
                key: len(value) for key, value in index.items()
                if isinstance(value, list)
            }
        return out

    @staticmethod
    def _proposal_public(proposal: dict) -> dict:
        from cater.core.model.output import redact_tree

        redacted, _ = redact_tree(proposal)
        item = {
            key: _bounded(redacted.get(key))
            for key in (
                "proposal_id", "batch_id", "plan_id", "candidate_key",
                "bundle_id", "bundle_digest", "status", "created_by",
                "created_at", "decided_by", "decided_at",
                "decision_reason", "proposal_digest", "source_manifest",
                "payload", "validation", "frozen_block", "staged_context",
            )
            if key in redacted
        }
        validation = redacted.get("validation")
        if isinstance(validation, dict):
            checks = validation.get("checks") or []
            failures = [item for item in checks
                        if isinstance(item, dict)
                        and item.get("status") == "fail"]
            item["validation_summary"] = {
                "result_id": validation.get("result_id"),
                "blocking": validation.get("blocking"),
                "pass_count": len(checks) - len(failures),
                "fail_count": len(failures),
                "blocking_rules": sorted({
                    str(check.get("rule_id")) for check in failures
                    if check.get("blocking")
                }),
            }
        item["staged"] = isinstance(proposal.get("frozen_block"), dict)
        return item

    def job_detail(self, job_id: str) -> dict:
        job = self.model_jobs.maybe_get(job_id)
        if job is None:
            raise KeyError(job_id)
        events = []
        for event in self.model_jobs.events(job_id):
            item = dict(event)
            detail = item.pop("detail_json", None)
            try:
                item["detail"] = json.loads(detail) if detail else None
            except (TypeError, ValueError):
                item["detail"] = detail
            events.append(item)
        proposal = None
        if job.get("proposal_id"):
            proposal = self.proposals.get_proposal(str(job["proposal_id"]))
        return {
            "job": self._job_public(job, include_payload=True),
            "events": [_bounded(event) for event in events],
            "proposal": self._proposal_public(proposal)
            if proposal is not None else None,
            "ai_mode": self._mode(),
        }

    def list_jobs(self, *, status: Optional[str] = None,
                  role: Optional[str] = None, batch_id: Optional[str] = None,
                  task_id: Optional[str] = None) -> list[dict]:
        return [
            self._job_public(job)
            for job in self.model_jobs.list_jobs(
                status=status, role=role, batch_id=batch_id,
                task_id=task_id, limit=200)
        ]

    def list_rules(self) -> list[dict]:
        rules = []
        for rule in self.registry.list_rules():
            item = {key: _bounded(value) for key, value in rule.items()}
            item["reviews"] = [
                _bounded(review)
                for review in self.registry.reviews(
                    rule["rule_key"], rule["version"])
            ]
            rules.append(item)
        return rules
