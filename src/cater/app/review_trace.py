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
from .offline_trace import OFFLINE_LABEL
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

# Authoritative dimensions for structured inputs. These are tied to the
# typed calculation/profile fields, not to whatever a provenance caller
# declares. Aliases are finite and case-insensitive; no implicit value
# conversion is applied (a different dimension must stay non-complete).
_UNIT_AUTHORITY = {
    "net_weight_total": "KG",
    "net_weight": "KG",
    "total_net": "KG",
    "qty": "UNITS",
    "original_unit_price": "CURRENCY",
    "original_line_total": "CURRENCY",
    "total_sales_price": "CURRENCY",
    "fee_allocated": "CURRENCY",
    "amended_line_total": "CURRENCY",
    "order_raw": "IDENTIFIER",
}
_UNIT_ALIASES = {
    "KG": frozenset({"kg", "kgs", "kilogram", "kilograms", "千克", "公斤"}),
    "UNITS": frozenset({"unit", "units", "pc", "pcs", "piece", "pieces",
                        "set", "sets", "件", "套"}),
    "CURRENCY": frozenset({"currency", "usd", "eur", "cny", "rmb",
                           "us$", "美元", "欧元", "人民币"}),
    "IDENTIFIER": frozenset({"identifier", "id", "text", "标识", "文本"}),
}


def _expected_input_unit(name: Any) -> Optional[str]:
    key = str(name or "").strip()
    if key.startswith("fee_line_"):
        return "CURRENCY"
    return _UNIT_AUTHORITY.get(key)


def _unit_check(name: Any, declared: Any) -> dict:
    expected = _expected_input_unit(name)
    if expected is None:
        return {"expected": None, "matches": None, "reason": None,
                "missing": False, "mismatch": False}
    text = str(declared or "").strip()
    if not text:
        return {"expected": expected, "matches": None,
                "reason": f"输入缺少单位，无法证明 {expected} 维度",
                "missing": True, "mismatch": False}
    if text.casefold() not in _UNIT_ALIASES[expected]:
        return {"expected": expected, "matches": False,
                "reason": (f"输入单位 {text!r} 与权威维度 {expected} 不符"),
                "missing": False, "mismatch": True}
    return {"expected": expected, "matches": True, "reason": None,
            "missing": False, "mismatch": False}


class TraceError(ValidationError):
    """追溯/审核准备请求非法（页面显示为明确业务错误，不 500）。"""


class TraceVersionError(TraceError):
    """请求的历史版本与 artifact/记录不匹配：明确拒绝，不回落最新版本。"""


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


def _clip_text(value: Any, limit: int = 2000) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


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
        self.offline_trace = getattr(service, "offline_trace", None)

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
        verified = artifact.get("template_verified")
        if verified is not None and int(verified) == 0:
            # 显式校验失败：不得把未验证标签当作模板契约或推断列映射。
            return None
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

    def _candidate_assets(self, batch_id: str, plan_id: str,
                          candidate_key: str) -> list[dict]:
        """只返回本候选 source_refs 授权的批次资产（按 hash 绑定）。

        文件名不是身份；同批次其他票的同名文件绝不能成为本票证据。
        """
        plan = self.db.fetchone(
            "SELECT preview_json FROM batch_plan_versions WHERE id = ?"
            " AND batch_id = ?", (plan_id, batch_id))
        if plan is None:
            return []
        try:
            preview = json.loads(str(plan["preview_json"]))
        except (TypeError, ValueError):
            return []
        candidate = next(
            (item for item in preview.get("candidates") or []
             if str(item.get("candidate_id")) == candidate_key), None)
        if candidate is None:
            return []
        shas = sorted({
            str(ref.get("sha256") or "").strip().lower()
            for ref in candidate.get("source_refs") or []
            if str(ref.get("sha256") or "").strip()
        })
        if not shas:
            return []
        placeholders = ",".join("?" for _ in shas)
        rows = self.db.fetchall(
            f"SELECT * FROM batch_assets WHERE batch_id = ?"
            f" AND sha256 IN ({placeholders})", [batch_id, *shas])
        return [dict(row) for row in rows]

    def _resolve_candidate_asset(self, batch_id: str, plan_id: str,
                                 candidate_key: str, filename: str) -> dict:
        wanted = str(filename or "").strip()
        if not wanted:
            return {"available": False, "reason": "来源未记录文件名"}
        rows = [
            row for row in self._candidate_assets(
                batch_id, plan_id, candidate_key)
            if str(row.get("filename") or "") == wanted
        ]
        if not rows:
            return {"available": False, "reason":
                    "来源文件不属于本候选授权资产（跨票/同名文件已拒绝）"}
        hashes = {str(row.get("sha256") or "").lower() for row in rows}
        if len(hashes) > 1:
            return {"available": False, "reason":
                    "本候选存在多个同名不同哈希来源，无法唯一定位",
                    "candidates": sorted(hashes)}
        return {"available": True, "asset": rows[0]}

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
        recorded_key = artifact.get("template_key")
        recorded_sha = artifact.get("template_sha256")
        verified = artifact.get("template_verified")
        error = artifact.get("template_error")
        if verified is not None and int(verified) == 0:
            return {
                "available": False,
                "verified": False,
                "reason": ("模板标签未通过服务端校验，拒绝展示为固定契约"
                           + (f"：{error}" if error else "")),
                "recorded_key": recorded_key,
                "recorded_sha256": recorded_sha,
                "template_error": error,
                "hash_match": None,
            }
        spec = self._spec(artifact)
        if spec is None:
            return {
                "available": False,
                "verified": False,
                "reason": "无法识别该产物的固定模板契约（历史产物或非模板产物）",
                "recorded_key": recorded_key,
                "recorded_sha256": recorded_sha,
                "template_error": error,
                "hash_match": None,
            }
        current_sha = None
        directory = self._template_dir()
        if directory is not None:
            template_path = Path(directory) / spec.template_filename
            if template_path.is_file():
                try:
                    current_sha = sha256_file(template_path)
                except OSError:
                    current_sha = None
        # NULL = P4 rework 之前的历史产物：保留标签/文件名推断供追溯，
        # 但明确标记未验证，绝不冒充已校验契约或指控模板被改。
        trusted = verified is not None and int(verified) == 1
        return {
            "available": True,
            "verified": trusted,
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
            "recorded_key": recorded_key,
            "recorded_sha256": recorded_sha,
            "current_sha256": current_sha,
            "hash_match": ((recorded_sha == current_sha)
                           if trusted and recorded_sha and current_sha
                           else None),
            "current_drift": bool(
                trusted and recorded_sha and current_sha
                and recorded_sha != current_sha),
            "execution_verified": bool(trusted),
            "template_error": error,
            "note": (
                "历史产物模板标签未验证（partial）" if not trusted
                else ("历史产物未登记模板哈希时不做反推"
                      if not recorded_sha else "")
            ),
        }

    def _artifact_path(self, artifact: dict) -> tuple[Path, dict]:
        try:
            path = Path(str(artifact.get("path") or "")).resolve()
        except OSError:
            return Path("."), {"ok": False, "error": "产物路径不可解析"}
        if artifact.get("scope") == "offline_run":
            root = (Path(self.config.paths.runtime_dir)
                    / "offline-runs").resolve()
        else:
            root = Path(self.config.tasks_dir).resolve()
        if not is_within(path, root):
            return path, {"ok": False, "safe": False,
                          "error": "产物路径越界，拒绝读取"}
        if not path.is_file():
            return path, {"ok": False, "safe": False,
                          "error": "产物文件缺失"}
        try:
            actual = sha256_file(path)
        except OSError as exc:
            return path, {"ok": False, "safe": False,
                          "error": f"产物哈希不可读：{exc}"}
        recorded = str(artifact.get("sha256") or "")
        return path, {
            "ok": actual == recorded,
            "safe": True,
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
        if integrity.get("safe") is False:
            raise TraceError(integrity.get("error") or "产物路径不可读")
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
            # 只用本候选 source_refs 绑定的资产；绝不再按 filename 跨票
            # 取批次第一条同名文件。
            try:
                resolved = self._resolve_candidate_asset(
                    str(link["batch_id"]), str(link["plan_id"]),
                    str(link["candidate_key"]), wanted)
            except Exception:
                resolved = {"available": False}
            if resolved.get("available"):
                row = resolved["asset"]
                candidates.append({
                    "filename": wanted,
                    "sha256": row["sha256"],
                    "path": row["path"],
                    "asset_id": row["id"],
                    "origin": "本候选批次资产",
                })
            elif resolved.get("reason"):
                return {"available": False,
                        "reason": resolved["reason"]}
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

    @staticmethod
    def _declared_value_match(declared: Any, actual: Any,
                              cell: Optional[dict] = None) -> tuple[
                                  bool, str, Any]:
        """Compare a declared structured input with actual retained evidence.

        Numbers use Decimal equality (so ``24000`` == ``"24000"``); identifiers
        stay text-exact so leading zeros are preserved. Formula cells use the
        cached value only; a missing cache is not proof of the formula result.
        """
        if declared is None or (isinstance(declared, str)
                                and not declared.strip()):
            return False, "结构化输入缺少声明值", actual
        if cell is not None and cell.get("formula"):
            if not cell.get("cache_present"):
                return (False, "输入来源是公式但缓存不可用（不把公式文本当值）",
                        None)
            actual = cell.get("cached_value")
        if actual is None or (isinstance(actual, str) and not actual.strip()):
            return False, "输入来源单元格/字段为空，不能证明声明值", actual
        # Excel numeric cells are numbers; text identifiers remain strings.
        numeric_actual = isinstance(actual, (int, float)) and not isinstance(
            actual, bool)
        if numeric_actual:
            try:
                expected_num = Decimal(str(declared).strip())
            except (InvalidOperation, ValueError):
                return (False,
                        f"声明值 {declared!r} 不是数值，但实际单元格是数字 "
                        f"{actual!r}", actual)
            actual_num = Decimal(str(actual))
            if expected_num == actual_num:
                return True, "", actual
            return (False,
                    f"声明输入值 {declared!r} 与实际单元格值 {actual!r} 不一致",
                    actual)
        if isinstance(actual, bool):
            if str(declared).strip().lower() == str(actual).lower():
                return True, "", actual
            return (False, f"声明值 {declared!r} 与实际布尔值 {actual!r} 不一致",
                    actual)
        text_actual = str(actual).strip()
        text_declared = str(declared).strip()
        if text_declared == text_actual:
            return True, "", actual
        # A text cell holding a number is still text; do not silently coerce
        # identifiers with leading zeros. Only accept exact fallback when both
        # sides are plain integers/floats and the source cell itself is numeric.
        return (False,
                f"声明输入值 {text_declared!r} 与实际单元格/字段值 "
                f"{text_actual!r} 不一致", actual)

    @staticmethod
    def _mail_input_field(source: dict, name: Optional[str]) -> str:
        field = str(source.get("field") or source.get("mail_field") or "").strip()
        if field:
            return field.casefold()
        aliases = {
            "order_raw": "order",
            "total_sales_price": "total_sales_price",
            "mso": "mso",
            "material": "material",
            "serial_number": "serial_number",
            "dealer_code": "dealer_code",
            "dealer_order": "dealer_order",
        }
        return aliases.get(str(name or "").strip(), "")

    def _cell_evidence(self, task: dict, version: int,
                       link: Optional[dict], snapshot: dict,
                       source: dict, *,
                       declared_value: Any = None,
                       name: Optional[str] = None,
                       unit: Optional[str] = None) -> dict:
        """Read one structured input source and verify its declared value.

        ``available`` means the exact declared value is present in the actual
        authorized evidence; a readable but different cell is an
        ``input_mismatch`` (never silently available).
        """
        filename = str(source.get("filename") or "").strip()
        sheet = str(source.get("sheet") or "").strip()
        cell = str(source.get("cell") or "").strip()
        kind = str(source.get("type") or "")
        result = {
            "available": False, "file": None, "cell": None,
            "mail": None, "reason": None,
            "declared_value": _display_value(declared_value),
            "value_matches": None, "input_mismatch": False,
            "declared_unit": unit,
        }
        if filename:
            located = self._locate_source_file(
                task, version, link, snapshot, filename)
            result["file"] = {
                key: value for key, value in located.items() if key != "path"
            }
            if not located.get("available"):
                result["reason"] = located.get("reason")
                return result
            if not (sheet and cell):
                result["reason"] = "来源记录到文件但未记录精确 sheet/cell"
                return result
            try:
                cell_info = self._read_workbook_cell(
                    located["path"], sheet, cell)
            except TraceError as exc:
                result["reason"] = str(exc)
                return result
            result["cell"] = cell_info
            matched, reason, _actual = self._declared_value_match(
                declared_value, cell_info.get("raw"), cell_info)
            result["value_matches"] = matched
            if not matched:
                result["input_mismatch"] = True
                result["reason"] = reason
                return result
            unit_info = _unit_check(name, unit)
            result["expected_unit"] = unit_info["expected"]
            result["unit_matches"] = unit_info["matches"]
            if unit_info["mismatch"]:
                result["input_mismatch"] = True
                result["unit_mismatch"] = True
                result["reason"] = unit_info["reason"]
                return result
            if unit_info["missing"]:
                result["unit_missing"] = True
                result["reason"] = unit_info["reason"]
                return result
            result["available"] = True
            return result
        if kind in {"mail_html", "mail_text"}:
            mail = self._mail_evidence(task, version, source)
            result["mail"] = mail
            if not mail.get("available"):
                result["reason"] = mail.get("reason")
                return result
            field = self._mail_input_field(source, name)
            if not field:
                result["reason"] = (
                    "邮件结构化输入未绑定可核对字段（message_id/row 不足以"
                    "证明具体输入值）")
                return result
            fields = mail.get("fields") or {}
            if field not in fields:
                result["reason"] = (
                    f"保留邮件行中没有字段 {field!r}，无法核对声明输入值")
                return result
            actual = fields.get(field)
            matched, reason, _actual = self._declared_value_match(
                declared_value, actual)
            result["value_matches"] = matched
            result["mail_field"] = field
            if not matched:
                result["input_mismatch"] = True
                result["reason"] = reason
                return result
            unit_info = _unit_check(name, unit)
            result["expected_unit"] = unit_info["expected"]
            result["unit_matches"] = unit_info["matches"]
            if unit_info["mismatch"]:
                result["input_mismatch"] = True
                result["unit_mismatch"] = True
                result["reason"] = unit_info["reason"]
                return result
            if unit_info["missing"]:
                result["unit_missing"] = True
                result["reason"] = unit_info["reason"]
                return result
            result["available"] = True
            return result
        if kind in {"fixed", "user_input", "reference", "computed"}:
            # These source records must at least carry a business explanation;
            # a declared input value with only a detail string is not
            # independently proven. This keeps historical/legacy partial.
            result["available"] = bool(source.get("detail"))
            if not result["available"]:
                result["reason"] = "来源未记录说明"
            elif declared_value is not None:
                result["reason"] = (
                    "该输入只有说明性 detail，没有可独立核对的字段/单元格，"
                    "不宣称值已验证")
                result["available"] = False
            return result
        result["reason"] = "来源没有文件/单元格/邮件定位"
        return result

    def _mail_evidence(self, task: dict, version: int,
                       source: dict) -> dict:
        """从保留的原始邮件 + 实际表格/文本行重建可见证据。

        message_id 单独不构成证据：必须解析出对应表格行/文本行，否则
        返回 partial 原因，供 completeness 降级。
        """
        message_id = str(source.get("message_id") or "").strip()
        if not message_id:
            return {"available": False, "reason": "来源未记录 message_id"}
        mail_ids = {str(task.get("origin_mail_id") or "")}
        mail_ids.discard("")
        for row in self.db.fetchall(
                "SELECT mail_id FROM task_version_mails"
                " WHERE task_id = ? AND version = ?",
                (str(task["id"]), version)):
            mail_ids.add(str(row["mail_id"]))
        if not mail_ids:
            return {"available": False,
                    "reason": "任务没有可核对的来源邮件"}
        id_placeholders = ",".join("?" for _ in mail_ids)
        variants = [message_id, f"<{message_id}>", message_id.strip("<>")]
        variants = [value for value in dict.fromkeys(variants) if value]
        message_placeholders = ",".join("?" for _ in variants)
        rows = self.db.fetchall(
            f"SELECT * FROM mail_messages WHERE message_id IN"
            f" ({message_placeholders}) AND id IN ({id_placeholders})",
            [*variants, *sorted(mail_ids)])
        if len(rows) != 1:
            return {"available": False,
                    "reason": ("来源邮件不在本任务保留邮件中"
                               if not rows else "message_id 命中多封邮件，拒绝猜测")}
        mail = dict(rows[0])
        raw_path = str(mail.get("raw_path") or "")
        root = Path(self.config.paths.runtime_dir).resolve()
        if not raw_path:
            return {"available": False, "reason": "来源邮件未保留原始字节"}
        try:
            resolved = Path(raw_path).resolve()
        except OSError:
            return {"available": False, "reason": "来源邮件路径不可解析"}
        if not is_within(resolved, root):
            return {"available": False, "reason": "来源邮件路径越界，拒绝读取"}
        if not resolved.is_file():
            return {"available": False, "reason": "来源邮件文件缺失（被清理）"}
        try:
            data = resolved.read_bytes()
            digest = sha256_file(resolved)
        except OSError as exc:
            return {"available": False, "reason": f"来源邮件不可读：{exc}"}
        if mail.get("raw_hash") and str(mail["raw_hash"]) != digest:
            return {"available": False, "hash_verified": False,
                    "reason": "来源邮件哈希与登记不符"}
        try:
            from cater.app.mail.message import parse_mail

            parsed = parse_mail(data)
        except Exception as exc:
            return {"available": False,
                    "reason": f"来源邮件解析失败：{type(exc).__name__}: {exc}"}
        table_index = source.get("table_index")
        row_index = source.get("row")
        kind = str(source.get("type") or "")
        if row_index is None:
            return {"available": False,
                    "message_id": message_id,
                    "reason": ("来源只记录 message_id/表级定位，没有可核对的"
                               "表格行/文本行；不足以宣称完整来源证据")}
        parsed_rows = []
        excerpt = ""
        try:
            if kind == "mail_html":
                from cater.core.parsing.mail_html import parse_mail_html

                result = parse_mail_html(
                    parsed.html_body, message_id, require_mso=False)
                parsed_rows = list(result.rows or [])
                excerpt = _clip_text(parsed.text_body or "")
            elif kind == "mail_text":
                from cater.core.parsing.mail_html import parse_mail_text

                result = parse_mail_text(
                    parsed.text_body, message_id, require_mso=False)
                parsed_rows = list(result.rows or [])
                excerpt = _clip_text(parsed.text_body or "")
            else:
                excerpt = _clip_text(parsed.text_body or "")
        except Exception as exc:
            return {"available": False,
                    "reason": f"邮件表格解析失败：{type(exc).__name__}: {exc}"}
        matched = None
        for item in parsed_rows:
            src = item.source
            if table_index is not None and (
                    src.table_index is None
                    or int(src.table_index) != int(table_index)):
                continue
            if row_index is not None and (
                    src.row is None or int(src.row) != int(row_index)):
                continue
            matched = item
            break
        if matched is None:
            if row_index is not None and excerpt:
                lines = [line for line in excerpt.splitlines() if line.strip()]
                offset = int(row_index) - 1
                raw_line = lines[offset] if 0 <= offset < len(lines) else ""
                if raw_line:
                    return {
                        "available": True,
                        "message_id": message_id,
                        "subject": mail.get("subject"),
                        "sender": mail.get("sender"),
                        "table_index": table_index,
                        "row": row_index,
                        "fields": {},
                        "raw_line": _clip_text(raw_line),
                        "raw_sha256": digest,
                        "hash_verified": True,
                        "reason": "已解析出原始文本行；未建立结构化字段映射",
                    }
            return {"available": False,
                    "reason": "邮件表格/文本行未保留或无法定位（partial）"}
        fields = {
            str(name): _clip_text(value, 500)
            for name, value in (matched.fields or {}).items()
            if value not in (None, "")
        }
        if not fields:
            return {"available": False,
                    "reason": "邮件行没有可展示的原始字段值（partial）"}
        return {
            "available": True,
            "message_id": message_id,
            "subject": mail.get("subject"),
            "sender": mail.get("sender"),
            "table_index": table_index if table_index is not None
            else matched.source.table_index,
            "row": row_index if row_index is not None else matched.source.row,
            "fields": fields,
            "raw_sha256": digest,
            "hash_verified": True,
            "excerpt": excerpt,
            "reason": None,
        }

    def _reference_lookup(self, task: dict, version: int,
                          reference: Any,
                          *, run: Optional[dict] = None) -> dict:
        """在不可变 reference snapshot 中定位实际 model/scope 行与值。"""
        if not isinstance(reference, dict):
            return {"available": False,
                    "reason": "参考选择未结构登记（历史产物 partial）"}
        if run is not None:
            raw_path = str(run.get("reference_path") or "")
            recorded_sha = str(run.get("reference_sha256") or "")
            version_label = run.get("reference_version")
        else:
            raw_path = str(
                Path(self.config.tasks_dir) / str(task["id"])
                / f"v{version}" / "references.json")
            recorded_sha = ""
            version_label = task.get("config_version")
        root = Path(self.config.paths.runtime_dir).resolve()
        try:
            resolved = Path(raw_path).resolve()
        except OSError:
            return {"available": False, "reason": "参考快照路径不可解析"}
        if not is_within(resolved, root):
            return {"available": False, "reason": "参考快照路径越界"}
        if not resolved.is_file():
            return {"available": False,
                    "reason": "该版本未保存参考快照（历史/旧格式）"}
        try:
            digest = sha256_file(resolved)
        except OSError as exc:
            return {"available": False, "reason": f"参考快照不可读：{exc}"}
        if recorded_sha and digest != recorded_sha:
            return {"available": False,
                    "reason": "参考快照字节哈希与运行登记不符（tampered）"}
        try:
            data = json.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"available": False, "reason": f"参考快照不可读：{exc}"}
        machines = data.get("machines") if isinstance(data, dict) else None
        if not isinstance(machines, list):
            return {"available": False, "reason": "参考快照不含 machines 列表"}
        model = str(reference.get("model") or "").strip().casefold()
        scope = str(reference.get("destination_scope") or "").strip().casefold()
        field = str(reference.get("field") or "").strip()
        if not model or not field:
            return {"available": False,
                    "reason": "参考选择缺少 model/field 标识"}
        matches = []
        for index, row in enumerate(machines):
            if not isinstance(row, dict):
                continue
            if str(row.get("model") or "").strip().casefold() != model:
                continue
            row_scope = str(row.get("destination_scope") or "").strip().casefold()
            if scope and row_scope and row_scope != scope:
                continue
            matches.append((index, row))
        if len(matches) != 1:
            return {"available": False,
                    "reason": ("参考快照中匹配行不唯一，拒绝任取"
                               if matches else "参考快照中没有匹配的模型行")}
        row_index, row = matches[0]
        actual = row.get(field)
        recorded_value = reference.get("value")
        matches_value = (actual is not None
                         and str(actual) == str(recorded_value))
        return {
            "available": True,
            "sha256": digest,
            "recorded_sha256": recorded_sha or None,
            "hash_verified": (digest == recorded_sha) if recorded_sha else None,
            "snapshot_version": version_label,
            "row_index": row_index,
            "record_key": row.get("model"),
            "model": row.get("model"),
            "destination_scope": row.get("destination_scope"),
            "field": field,
            "value": _display_value(actual),
            "recorded_value": _display_value(recorded_value),
            "value_matches": matches_value,
            "row": _bounded(row),
            "note": ("参考机型库逐版本不可变快照；当前数据库后续编辑不改变"
                     "本版本" if run is None else
                     "离线运行保留的参考快照字节，按登记哈希复核"),
        }

    def _source_chain(self, task: dict, version: int, link: Optional[dict],
                      snapshot: dict, source: Any,
                      *, expected_value: Any = None,
                      run: Optional[dict] = None) -> dict:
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
            "mail": None,
            "inputs": [],
            "operation": source.get("operation")
            if isinstance(source.get("operation"), dict) else None,
            "structured": False,
            "reason": None,
        }
        raw_inputs = source.get("inputs") or []
        for entry in raw_inputs[:32]:
            if not isinstance(entry, dict):
                continue
            item = {
                "name": entry.get("name"),
                "value": _display_value(entry.get("value")),
                "unit": entry.get("unit"),
                "source": _bounded(entry.get("source")),
            }
            src = entry.get("source")
            if isinstance(src, dict):
                item.update(self._cell_evidence(
                    task, version, link, snapshot, src,
                    declared_value=entry.get("value"),
                    name=entry.get("name"), unit=entry.get("unit")))
            else:
                item["available"] = False
                item["reason"] = "structured input 缺少 source"
            result["inputs"].append(item)

        filename = str(source.get("filename") or "").strip()
        sheet = str(source.get("sheet") or "").strip()
        cell = str(source.get("cell") or "").strip()
        if result["operation"] and not result["inputs"]:
            result["reason"] = "操作/计算登记缺少结构化 inputs（partial）"
            return result
        unresolved_inputs = [
            item for item in result["inputs"]
            if not item.get("available")
        ]
        if unresolved_inputs:
            result["input_mismatch"] = any(
                item.get("input_mismatch") for item in unresolved_inputs)
            result["reason"] = (
                "结构化输入未通过实际证据核对："
                + "、".join(str(item.get("name") or "?")
                            for item in unresolved_inputs))
            return result
        if kind == "computed":
            if not result["inputs"] or not result["operation"]:
                result["reason"] = ("计算输入/操作未结构登记（历史产物 "
                                    "partial；detail 文本不是事实证据）")
                return result
            missing = [
                item.get("name") for item in result["inputs"]
                if not item.get("available")
            ]
            if missing:
                result["reason"] = (
                    "结构化计算输入证据缺失：" + "、".join(
                        str(item) for item in missing))
                return result
            # anchor cell 可选：仅作为附加证据，不要求它非空。
            if filename and sheet and cell:
                located = self._locate_source_file(
                    task, version, link, snapshot, filename)
                result["file"] = {
                    key: value for key, value in located.items()
                    if key != "path"
                }
                if located.get("available"):
                    try:
                        result["cell"] = self._read_workbook_cell(
                            located["path"], sheet, cell)
                    except TraceError as exc:
                        result["reason"] = str(exc)
                        return result
            result["structured"] = True
            result["available"] = True
            return result

        if kind == "merged":
            merged = source.get("merged_sources") or []
            if not merged:
                result["reason"] = ("合并来源未结构化登记（历史产物 "
                                    "partial；detail 文本不是来源事实）")
                return result
            subchains = []
            for item in merged[:32]:
                subchains.append(self._source_chain(
                    task, version, link, snapshot, item,
                    expected_value=expected_value, run=run))
            result["merged"] = subchains
            result["available"] = all(
                item.get("available") for item in subchains)
            if not result["available"]:
                result["reason"] = "合并来源中有证据不可用"
            return result

        if kind == "reference":
            lookup = self._reference_lookup(
                task, version, source.get("reference"), run=run)
            result["reference"] = lookup
            result["available"] = bool(
                lookup.get("available") and lookup.get("value_matches"))
            if not lookup.get("available"):
                result["reason"] = lookup.get("reason")
            elif not lookup.get("value_matches"):
                result["reason"] = "参考快照中的实际值与 provenance 登记不一致"
            return result

        if kind in {"mail_html", "mail_text"}:
            mail = self._mail_evidence(task, version, source)
            result["mail"] = mail
            result["available"] = bool(mail.get("available"))
            if not result["available"]:
                result["reason"] = mail.get("reason")
            return result

        if filename:
            located = self._locate_source_file(
                task, version, link, snapshot, filename)
            result["file"] = {
                key: value for key, value in located.items()
                if key != "path"
            }
            if not located.get("available"):
                result["reason"] = located.get("reason")
                return result
            if not (sheet and cell):
                result["reason"] = "来源记录到文件但未记录精确 sheet/cell"
                return result
            try:
                result["cell"] = self._read_workbook_cell(
                    located["path"], sheet, cell)
            except TraceError as exc:
                result["reason"] = str(exc)
                return result
            raw = result["cell"].get("raw")
            if raw in (None, "") and expected_value not in (None, ""):
                result["reason"] = ("原始单元格为空，与登记的字段值不一致"
                                    "（不把空锚点当来源证据）")
                return result
            result["available"] = True
            return result

        if kind in {"fixed", "user_input"}:
            result["available"] = bool(locator.get("detail"))
            if not result["available"]:
                result["reason"] = "固定/用户来源未记录业务说明"
            return result
        result["reason"] = "未知来源类型，无可靠定位"
        return result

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

    def _field_chain(self, task: dict, version: int, link: Optional[dict],
                     snapshot: dict, artifact: Optional[dict],
                     record_key: str, field: str,
                     output_value: Any, output_cell: Optional[str],
                     grid: Optional[dict], normalization: Optional[dict],
                     row_index: Optional[int] = None,
                     include_record_fields: bool = True,
                     compare_output: bool = True,
                     run: Optional[dict] = None,
                     provenance_rows: Optional[list] = None) -> dict:
        if provenance_rows is None:
            rows = self._provenance_rows(task, version, record_key, row_index)
        else:
            rows = [
                row for row in provenance_rows
                if str(row.get("record_key") or "") == record_key
            ]
            if row_index is not None:
                exact = [row for row in rows
                         if row.get("row_index") == row_index]
                if exact:
                    rows = exact
        spec = grid["spec"] if grid else None
        alias = _FIELD_ALIASES.get(spec.key, {}).get(field, field) \
            if spec is not None else field
        exact = [row for row in rows
                 if str(row.get("field") or "") == field]
        matching = exact or [
            row for row in rows
            if str(row.get("field") or "") == alias
        ]
        ambiguous = len(matching) > 1
        provenance = matching[0] if matching else None
        source = None
        standard_value = None
        if provenance is not None:
            standard_value = provenance.get("value")
            source = self._source_chain(
                task, version, link, snapshot, provenance.get("source_ref"),
                expected_value=provenance.get("value"), run=run)
        expected_value = standard_value
        normalized = False
        if normalization is not None and normalization.get("after") is not None:
            expected_value = normalization.get("after")
            normalized = True
        if ambiguous:
            matches = None
            match_note = ("同一记录键在历史来源中有多行且缺 row_index："
                          "无法在不猜测的前提下做值比对（partial）")
        elif not compare_output:
            matches = None
            match_note = "该字段没有出现在所查询产物的模板列中（N/A，不构成值比对）"
        elif provenance is None:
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
            "output_not_applicable": not compare_output,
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
            if source and not source.get("available") \
                    and source.get("reason"):
                warnings.append(
                    f"字段 {chain.get('field')} 来源不完整："
                    f"{source.get('reason')}")
            file_info = source.get("file") or {}
            if file_info and file_info.get("available") is False:
                warnings.append(
                    f"来源 {file_info.get('filename')}: "
                    f"{file_info.get('reason')}")
            if file_info.get("hash_verified") is False:
                warnings.append(
                    f"来源 {file_info.get('filename')} 的字节哈希与登记不符")
            if source.get("input_mismatch"):
                warnings.append(
                    f"字段 {chain.get('field')} 的结构化输入声明值与实际证据不一致")
            if chain.get("matches_output") is False:
                warnings.append(
                    f"字段 {chain.get('field')} 输出值与标准值不一致")
        if template and template.get("current_drift"):
            warnings.append(
                "当前固定模板与执行时登记哈希不同（历史执行绑定仍保留；"
                "这是当前模板版本漂移，不是产物/业务值篡改）")
        return warnings

    def _completeness(self, snapshot: dict, mapping: Optional[dict],
                      chains: list[dict], template: Optional[dict],
                      artifact: Optional[dict],
                      batch_bound: bool, *, grid: Optional[dict] = None,
                      grids: Optional[list] = None) -> dict:
        missing: list[str] = []
        not_applicable: list[str] = []
        untrusted_input = False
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
                missing.append(
                    f"同键来源行唯一性（{chain.get('field')}，历史缺 row_index）")
            source = chain.get("source") or {}
            if source.get("input_mismatch"):
                untrusted_input = True
            if not source.get("available"):
                missing.append(f"来源证据（{chain.get('field')}）")
                break
        if template is None:
            missing.append("模板契约")
        elif not template.get("available"):
            missing.append("模板契约（标签未验证/不可用）")
        elif template.get("verified") is not True:
            missing.append("模板可信校验（历史未验证）")
        elif not template.get("recorded_sha256"):
            missing.append("模板哈希（历史产物未登记）")
        elif template.get("current_drift"):
            missing.append(
                "当前固定模板版本漂移（历史执行时哈希/结构已验证；"
                "非产物或业务值篡改）")
        output_na = sorted({
            str(chain.get("field")) for chain in chains
            if chain.get("output_not_applicable")
        })
        if output_na:
            not_applicable.append("输出列（" + "、".join(output_na) + "）")
        warnings = self._warnings(grid, snapshot, chains, template)
        effective_grids = list(grids or ([] if grid is None else [grid]))
        # 区分“完整性被破坏/值不一致”（untrusted）与“历史数据本来没记录
        # 或被清理”（partial）。缺文件不等于被篡改，不能夸大成不可信。
        untrusted = untrusted_input
        for candidate_grid in effective_grids:
            if not candidate_grid["integrity"].get("ok"):
                untrusted = True
        if snapshot.get("applicable") and not snapshot.get("ok"):
            untrusted = True
        # Current-template drift is not corruption of an artifact that was
        # verified against its execution-time contract. Actual artifact/value/
        # snapshot/evidence hash mismatches below still make this untrusted.
        for chain in chains:
            if chain.get("matches_output") is False:
                untrusted = True
            source = chain.get("source") or {}
            file_info = source.get("file") or {}
            if file_info.get("hash_verified") is False:
                untrusted = True
            reference = source.get("reference") or {}
            if reference.get("hash_verified") is False \
                    or reference.get("available") and \
                    reference.get("value_matches") is False:
                untrusted = True
            mail = source.get("mail") or {}
            if mail.get("hash_verified") is False:
                untrusted = True
            for merged in source.get("merged") or []:
                merged_file = (merged.get("file") or {})
                if merged_file and merged_file.get("hash_verified") is False:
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
    # 离线运行（未发布）查询
    # ------------------------------------------------------------------
    def _offline_run_summaries(self, task_id: str, version: int) -> list[dict]:
        if self.offline_trace is None:
            return []
        summaries = []
        for run in self.offline_trace.list_runs(task_id, version):
            artifacts = []
            for artifact in self.offline_trace.artifacts(str(run["id"])):
                info = self._template_info({
                    "template_key": artifact.get("template_key"),
                    "template_sha256": artifact.get("template_sha256"),
                    "template_verified": artifact.get("template_verified"),
                    "template_error": artifact.get("template_error"),
                    "filename": artifact.get("filename"),
                })
                artifacts.append({
                    "key": artifact.get("artifact_key"),
                    "filename": artifact.get("filename"),
                    "sha256": artifact.get("sha256"),
                    "size_bytes": artifact.get("size_bytes"),
                    "template": info,
                })
            item = dict(run)
            item["artifacts"] = artifacts
            item["integrity_ok"] = None
            item["integrity_error"] = None
            item["publication_status"] = "offline_unreleased"
            item["publication_label"] = OFFLINE_LABEL
            summaries.append(item)
        return summaries

    def _offline_run(self, task_id: str, version: int,
                     run_id: str) -> dict:
        if self.offline_trace is None:
            raise KeyError(run_id)
        run = self.offline_trace.get_run(
            run_id, task_id=str(task_id), version=int(version))
        if not run.get("integrity_ok"):
            raise TraceError(
                "离线运行 manifest/文件复核失败："
                + str(run.get("integrity_error") or "不可信"))
        if run.get("_verified"):
            run["reference_path"] = str(
                run["_verified"].get("reference_path") or "")
        run["publication_status"] = "offline_unreleased"
        run["publication_label"] = OFFLINE_LABEL
        return run

    def _offline_artifact(self, run: dict, artifact_key: str) -> dict:
        return self.offline_trace.artifact_for_trace(run, artifact_key)

    @staticmethod
    def _offline_checks(run: dict, *, record_key: Optional[str] = None,
                        field: Optional[str] = None) -> dict:
        issues = []
        for issue in (run.get("issues") or []):
            if not isinstance(issue, dict):
                continue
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
        layout = run.get("layout") if isinstance(run.get("layout"), dict) else {}
        confirmation = layout.get("mapping_confirmation") or {}
        return {
            "issues": issues,
            "issue_count": len(issues),
            "blocking_count": sum(1 for item in issues if item.get("blocking")),
            "layout_checks": _bounded(layout.get("checks") or []),
            "execution_checks": _bounded(
                confirmation.get("effective_checks") or []),
            "mapping_confirmation": _bounded(confirmation),
            "layout_fingerprint": layout.get("fingerprint"),
            "source": "offline_run",
        }

    @staticmethod
    def _offline_run_public(run: dict) -> dict:
        return {
            "id": run.get("id"),
            "task_id": run.get("task_id"),
            "task_version": run.get("task_version"),
            "batch_id": run.get("batch_id"),
            "plan_id": run.get("plan_id"),
            "candidate_key": run.get("candidate_key"),
            "status": run.get("status"),
            "kind": run.get("kind"),
            "created_by": run.get("created_by"),
            "created_at": run.get("created_at"),
            "snapshot_hash": run.get("snapshot_hash"),
            "destination": _bounded(run.get("destination")),
            "reference_version": run.get("reference_version"),
            "reference_sha256": run.get("reference_sha256"),
            "state_unchanged": run.get("state_unchanged"),
            "integrity_ok": run.get("integrity_ok"),
            "integrity_error": run.get("integrity_error"),
            "publication_status": "offline_unreleased",
            "publication_label": OFFLINE_LABEL,
            "artifacts": [
                {"key": item.get("artifact_key"),
                 "filename": item.get("filename"),
                 "sha256": item.get("sha256"),
                 "size_bytes": item.get("size_bytes"),
                 "template_key": item.get("template_key"),
                 "template_sha256": item.get("template_sha256"),
                 "template_verified": item.get("template_verified")}
                for item in (run.get("artifacts") or [])
            ],
        }

    # ------------------------------------------------------------------
    # 公开追溯查询
    # ------------------------------------------------------------------
    def task_overview(self, task_id: str, version: Any = None) -> dict:
        task = self._task(task_id)
        selected = self._version(task, version)
        known_versions = {
            int(row["version"]) for row in self.db.fetchall(
                "SELECT version FROM task_versions WHERE task_id = ?",
                (str(task["id"]),))
        }
        if selected not in known_versions:
            raise TraceVersionError(f"任务没有 v{selected} 历史版本")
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
        offline_runs = self._offline_run_summaries(str(task["id"]), selected)
        record_keys = sorted({
            str(item.get("record_key")) for item in provenance
            if item.get("record_key")
        })
        if not record_keys:
            for run in offline_runs:
                for item in self.offline_trace.provenance(str(run["id"])):
                    key = str(item.get("record_key") or "")
                    if key and key not in record_keys:
                        record_keys.append(key)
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
            "record_keys": sorted(record_keys)[:TRACE_MAX_RECORD_FIELDS],
            "provenance_count": len(provenance),
            "offline_runs": offline_runs,
            "jobs": [self._job_public(job)
                     for job in sorted(deduped_jobs.values(),
                                       key=lambda item: item["created_at"])],
            "ai_mode": self._mode(),
            "checks": self._checks(task, selected),
        }

    def trace_cell(self, task_id: str, artifact_id: Any, cell: str,
                   sheet: Optional[str] = None,
                   version: Optional[int] = None,
                   *, offline_run_id: Optional[str] = None,
                   artifact_key: Optional[str] = None) -> dict:
        task = self._task(task_id)
        offline_run = None
        provenance_rows = None
        if offline_run_id:
            if not artifact_key:
                raise TraceError("离线运行追溯必须同时指定 artifact key")
            selected_version = int(
                version if version is not None else task["version"])
            offline_run = self._offline_run(
                str(task["id"]), selected_version, str(offline_run_id))
            artifact = self._offline_artifact(offline_run, str(artifact_key))
            version = int(offline_run["task_version"])
            provenance_rows = offline_run.get("provenance") or []
        else:
            if artifact_id is None:
                raise KeyError(artifact_id)
            artifact = self._artifact(str(task["id"]), artifact_id)
        artifact_version = int(artifact["version"])
        if version is not None and int(version) != artifact_version:
            raise TraceVersionError(
                f"artifact 属于 v{artifact_version}，与请求的 v{int(version)} "
                "不匹配：历史追溯不会回落或展示其他版本")
        version = artifact_version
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
            row_index=row_index, run=offline_run,
            provenance_rows=provenance_rows)
        template = self._template_info(artifact)
        completeness = self._completeness(
            snapshot, mapping, [chain], template, artifact, bool(link),
            grid=grid)
        checks = (self._offline_checks(
            offline_run, record_key=record_key, field=field)
            if offline_run is not None else
            self._checks(task, version, record_key=record_key, field=field))
        result = {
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
            "checks": checks,
            "approvals": self._approvals(task, link, snapshot),
            "snapshot": {key: value for key, value in snapshot.items()
                         if key != "payload"},
            "template": template,
            "completeness": completeness,
            "warnings": self._warnings(grid, snapshot, [chain], template),
            "ai_mode": self._mode(),
            "offline_run": self._offline_run_public(offline_run)
            if offline_run is not None else None,
            "publication_status": ("offline_unreleased"
                                   if offline_run is not None else "task"),
        }
        if offline_run is not None:
            result["offline_artifact_key"] = artifact.get("artifact_key")
        return result

    def trace_record(self, task_id: str, record_key: str,
                     field: Optional[str] = None,
                     version: Optional[int] = None,
                     *, offline_run_id: Optional[str] = None) -> dict:
        task = self._task(task_id)
        key_text = str(record_key or "").strip()
        if not key_text or len(key_text) > 200:
            raise TraceError("record_key 缺失或过长")
        field_text = str(field or "").strip()
        if len(field_text) > 100:
            raise TraceError("field 过长")
        version = int(version if version is not None else task["version"])
        known_versions = {
            int(row["version"]) for row in self.db.fetchall(
                "SELECT version FROM task_versions WHERE task_id = ?",
                (str(task["id"]),))
        }
        if version not in known_versions:
            raise TraceVersionError(f"任务没有 v{version} 历史版本")

        offline_run = None
        provenance_rows = self._provenance_rows(task, version, key_text)
        artifacts = self.tasks.artifacts(str(task["id"]), version)
        if offline_run_id:
            offline_run = self._offline_run(
                str(task["id"]), version, str(offline_run_id))
            if int(offline_run["task_version"]) != version:
                raise TraceVersionError("离线运行版本与请求版本不匹配")
            provenance_rows = offline_run.get("provenance") or []
            artifacts = [
                self._offline_artifact(offline_run, str(item["artifact_key"]))
                for item in (offline_run.get("artifacts") or [])
            ]
        elif not artifacts and not provenance_rows:
            # 已确认批次子任务没有 task_artifacts；只有显式登记的离线运行
            # 才提供输出追溯。默认取该版本最新一次离线运行（仍是未发布）。
            runs = (self.offline_trace.list_runs(str(task["id"]), version)
                    if self.offline_trace is not None else [])
            if runs:
                offline_run = self._offline_run(
                    str(task["id"]), version, str(runs[0]["id"]))
                provenance_rows = offline_run.get("provenance") or []
                artifacts = [
                    self._offline_artifact(offline_run,
                                           str(item["artifact_key"]))
                    for item in (offline_run.get("artifacts") or [])
                ]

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

        targets: list[dict] = []
        seen_rows: set[tuple] = set()
        for grid in grids:
            for row_number in grid["row_by_key"].get(key_text, []):
                row_index = row_number - int(grid["spec"].data_start_row)
                marker = (grid["artifact"].get("id"),
                          grid["artifact"].get("artifact_key"), row_number)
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

        grid_fields: dict[int, dict[str, str]] = {}
        for grid in grids:
            grid_fields[id(grid)] = {
                field_name: letter
                for letter, field_name in grid["spec"].columns
            }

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
            for grid in grids:
                for _, field_name in grid["spec"].columns:
                    if field_name not in seen_fields:
                        seen_fields.add(field_name)
                        fields.append(field_name)
            fields = fields[:TRACE_MAX_RECORD_FIELDS]

        if offline_run is not None:
            task_layout = offline_run.get("layout") or {}
        else:
            task_layout = self.tasks.layout(str(task["id"]), version) or {}
        task_for_norm = {**task, "_layout": task_layout}
        link = self._batch_link(str(task["id"]))
        snapshot = self._snapshot_info(str(task["id"]), link)
        chains: list[dict] = []
        for field_name in fields:
            normalization = self._normalization(
                task_for_norm, version, key_text, field_name)
            matched = False
            for target in targets:
                grid = target["grid"]
                row_number = target["row"]
                row_index = target["row_index"]
                if grid is None:
                    continue
                letter = grid_fields.get(id(grid), {}).get(field_name)
                if letter is None:
                    continue
                matched = True
                output_value = grid["rows"][row_number].get(field_name)
                output_cell = f"{letter}{row_number}"
                chain = self._field_chain(
                    task, version, link, snapshot, grid["artifact"],
                    key_text, field_name, output_value, output_cell,
                    grid, normalization, row_index=row_index,
                    include_record_fields=bool(field_text),
                    compare_output=True, run=offline_run,
                    provenance_rows=provenance_rows)
                chain["row_index"] = row_index
                chain["artifact_id"] = grid["artifact"].get("id")
                chain["offline_artifact_key"] = grid["artifact"].get(
                    "artifact_key")
                chains.append(chain)
            if not matched:
                row_index = targets[0]["row_index"] if targets else None
                chain = self._field_chain(
                    task, version, link, snapshot, None, key_text,
                    field_name, None, None, None, normalization,
                    row_index=row_index,
                    include_record_fields=bool(field_text),
                    compare_output=False, run=offline_run,
                    provenance_rows=provenance_rows)
                chain["row_index"] = row_index
                chain["artifact_id"] = None
                chains.append(chain)

        mapping = self._snapshot_mapping(str(task["id"]), snapshot)
        template_infos = [
            self._template_info(grid["artifact"]) for grid in grids
        ]
        template = template_infos[0] if template_infos else None
        warnings = self._warnings(None, snapshot, chains, template)
        for grid in grids:
            if not grid["integrity"].get("ok"):
                warnings.append(grid["integrity"].get("error")
                                or "产物哈希不一致")
        for info in template_infos:
            if info.get("hash_match") is False:
                warnings.append(
                    "当前模板字节与产物登记模板哈希不一致（模板已变更）")
        checks = (self._offline_checks(
            offline_run, record_key=key_text, field=field_text or None)
            if offline_run is not None else
            self._checks(task, version, record_key=key_text,
                         field=field_text or None))
        completeness = self._completeness(
            snapshot, mapping, chains, template,
            grids[0]["artifact"] if grids else None, bool(link),
            grids=grids)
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
            "templates": template_infos,
            "mapping": mapping,
            "checks": checks,
            "approvals": self._approvals(task, link, snapshot),
            "snapshot": {key: value for key, value in snapshot.items()
                         if key != "payload"},
            "template": template,
            "completeness": completeness,
            "warnings": warnings,
            "ai_mode": self._mode(),
            "offline_run": self._offline_run_public(offline_run)
            if offline_run is not None else None,
            "publication_status": ("offline_unreleased"
                                   if offline_run is not None else "task"),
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
        issue_evidence = self._issue_evidence(
            batch_id, candidate, str(plan["id"]))
        proposal_evidence: dict[str, list] = {}
        if resolved is not None:
            for proposal in proposals:
                if proposal.get("status") != "pending" and not proposal.get(
                        "frozen_block"):
                    continue
                proposal_evidence[str(proposal["proposal_id"])] = \
                    self._proposal_evidence(proposal, resolved["bundle"])
        adoption_previews: dict[str, dict] = {}
        for proposal in proposals:
            if proposal.get("status") == "pending":
                adoption_previews[str(proposal["proposal_id"])] = \
                    self._adoption_preview(
                        batch_id, plan, candidate, proposal, resolved)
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
            "adoption_previews": adoption_previews,
            "ai_mode": overview["ai_mode"],
            "bundle_error": error,
        }

    def _adoption_preview(self, batch_id: str, plan: dict,
                          candidate: dict, proposal: dict,
                          resolved: Optional[dict]) -> dict:
        """用真实受限映射执行器/验证器投影“采用后”标准记录（只读）。

        - 不 stage、不写 proposal、不建票、不改任务；
        - trusted_scope 来自服务端当前候选授权，不接受调用方声明；
        - 无效/旧方案/验证失败时只返回错误与 checks，绝不把投影值
          展示成已批准/当前值；
        - raw→value 与 source 逐字段列出，供人工看 adopt 前后差异。
        """
        base = {
            "available": False,
            "error": None,
            "blocking_checks": [],
            "validation": None,
            "records": [],
            "current": {
                "label": "当前未采用映射：没有本票标准记录（仅候选原始证据）",
                "facts": _bounded(candidate.get("facts") or {}),
            },
            "after": None,
        }
        if proposal.get("status") != "pending":
            base["error"] = f"提案状态为 {proposal.get('status')}，不提供采用预览"
            return base
        if proposal.get("stale_plan"):
            base["error"] = "提案绑定旧方案版本：不能预览为当前采用结果，请重新分析"
            return base
        if str(proposal.get("plan_id") or "") != str(plan.get("id") or ""):
            base["error"] = "提案与当前查看方案不匹配：不提供采用预览"
            return base
        if resolved is None:
            base["error"] = "当前候选证据不可用，无法执行受限映射预览"
            return base
        payload = proposal.get("payload") or {}
        bundle = resolved["bundle"]
        scope = resolved["scope"]
        try:
            from cater.core.mapping import (MappingRejectedError,
                                            build_standard_records,
                                            validate_mapping)

            validation = validate_mapping(
                bundle, payload, trusted_scope=scope).to_dict()
            blocking = [
                check for check in validation.get("checks") or []
                if check.get("status") == "fail" and check.get("blocking")
            ]
            base["validation"] = {
                "result_id": validation.get("result_id"),
                "blocking": bool(validation.get("blocking")),
                "checks": _bounded(validation.get("checks") or []),
            }
            base["blocking_checks"] = [
                {"rule_id": check.get("rule_id"),
                 "reason": check.get("reason"),
                 "action": check.get("action")}
                for check in blocking[:20]
            ]
            if blocking:
                base["error"] = ("提案当前验证存在 blocking：不能显示为可"
                                 "采用值（仅显示验证失败项）")
                base["available"] = True
                return base
            adapter = build_standard_records(
                bundle, payload, trusted_scope=scope)
        except Exception as exc:
            base["available"] = True
            base["error"] = f"{type(exc).__name__}: {str(exc)[:400]}"
            return base

        records = []
        unknown_fields: set[str] = set()
        changed_total = 0
        for record in (adapter.get("records") or [])[:50]:
            fields = []
            for name, item in sorted((record.get("fields") or {}).items()):
                if not isinstance(item, dict):
                    continue
                raw = item.get("raw")
                value = item.get("value")
                sources = []
                for source in item.get("sources") or []:
                    if isinstance(source, dict):
                        sources.append(_bounded(source))
                changed = str(raw) != str(value) if raw is not None else False
                if changed:
                    changed_total += 1
                if value in (None, ""):
                    unknown_fields.add(name)
                fields.append({
                    "field": name,
                    "raw_value": _display_value(raw),
                    "proposed_value": _display_value(value),
                    "changed": changed,
                    "sources": sources,
                })
            records.append({
                "record_key": record.get("record_key"),
                "row_id": record.get("row_id"),
                "fields": fields[:100],
            })
        derived = _bounded(adapter.get("fee_rows") or [])
        base.update({
            "available": True,
            "error": None,
            "validation": base["validation"],
            "records": records,
            "after": {
                "label": (f"采用后预览（profile {adapter.get('adapter')}"
                          f"@{adapter.get('adapter_version')}；仅预览，未写入）"),
                "record_count": len(adapter.get("records") or []),
                "changed_field_count": changed_total,
                "unknown_fields": sorted(unknown_fields),
                "fee_rows": derived,
                "adapter_result_digest": None,
                "mapping_digest": proposal.get("proposal_digest"),
            },
            "diff": {
                "changed": changed_total,
                "unknown_fields": sorted(unknown_fields),
                "records": len(records),
                "note": ("当前本票尚未采用映射，故“前值”为原始证据 raw；"
                         "“后值”为受限适配器投影的标准值。未写入/未批准。"),
            },
        })
        return base

    def _issue_evidence(self, batch_id: str, candidate: dict,
                        plan_id: str) -> list[dict]:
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
                    resolved = self._resolve_candidate_asset(
                        batch_id, plan_id, str(candidate.get("candidate_id")),
                        filename)
                    asset = resolved.get("asset") if resolved.get(
                        "available") else None
                    if asset is None:
                        item["error"] = resolved.get(
                            "reason", "附件不属于本候选授权资产")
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
