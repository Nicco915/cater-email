"""Validate the untrusted-by-contract core response before persistence/delivery."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .errors import ValidationError
from .util import is_within, safe_filename, sha256_file

VALID_STATUSES = {"ready", "waiting_input", "unsupported"}
# The core reports "unsupported" as the kind when it cannot classify a mail or
# workbook. This is a valid terminal-ish response: the app turns it into a
# WAITING_INPUT task with an explanation, never a retry loop.
VALID_KINDS = {"parts", "machine", "auto", "unsupported"}


def _verify_template_binding(raw: dict[str, Any], path: Path) -> tuple[
        str | None, str | None, int | None, str | None]:
    """校验 core 返回的固定模板 key/hash 与实际模板契约/产物工作表。

    返回 ``(key, sha256, verified, error)``。标签缺失 = 历史/第三方产物
    （verified=None，不伪造）。标签存在但 key 未知、哈希不匹配当前固定
    模板字节、或产物不含该契约工作表 = verified=0 + error；调用方保留
    原始标签供审计，但追溯界面绝不把它展示为可信契约。
    """
    template = raw.get("template")
    template_sha = raw.get("template_sha256")
    if not isinstance(template, str) or not isinstance(template_sha, str):
        return (template if isinstance(template, str) else None,
                template_sha if isinstance(template_sha, str) else None,
                None, None)
    try:
        from cater.core.template_writer import ALL_SPECS
        from .engine import ensure_core_templates
        from .util import sha256_file
    except Exception as exc:  # pragma: no cover - import environment
        return template, template_sha, 0, f"模板校验组件不可用：{exc}"
    spec = ALL_SPECS.get(template)
    if spec is None:
        return template, template_sha, 0, f"未知模板契约 key {template!r}"
    try:
        directory = ensure_core_templates()
        actual = sha256_file(Path(directory) / spec.template_filename)
    except Exception as exc:
        return template, template_sha, 0, f"固定模板不可读：{exc}"
    if actual != template_sha.strip().lower():
        return (template, template_sha, 0,
                "模板哈希与当前固定模板字节不一致")
    try:
        import openpyxl
        workbook = openpyxl.load_workbook(str(path))
        template_book = openpyxl.load_workbook(
            str(Path(directory) / spec.template_filename))
        try:
            if list(workbook.sheetnames) != list(template_book.sheetnames):
                return (template, template_sha, 0,
                        "产物工作表集合与固定模板不一致")
            sheet = workbook[spec.sheet_name]
            template_sheet = template_book[spec.sheet_name]
            for row in range(1, int(spec.protected_rows) + 1):
                for column in range(1, template_sheet.max_column + 1):
                    if sheet.cell(row, column).value != template_sheet.cell(
                            row, column).value:
                        return (
                            template, template_sha, 0,
                            f"产物受保护表头与固定模板不一致："
                            f"{spec.sheet_name}!{template_sheet.cell(row, column).coordinate}")
        finally:
            workbook.close()
            template_book.close()
    except Exception as exc:
        return template, template_sha, 0, f"产物/固定模板工作簿不可读：{exc}"
    return template, template_sha, 1, None


def validate_core_response(response: Any, *, output_dir: Path) -> dict[str, Any]:
    if not isinstance(response, dict):
        raise ValidationError("core process_job must return a dict")
    status = response.get("status")
    if status not in VALID_STATUSES:
        raise ValidationError(f"Invalid core status: {status!r}")
    kind = response.get("kind")
    if kind not in VALID_KINDS:
        raise ValidationError(f"Invalid core kind: {kind!r}")
    records = response.get("records") or []
    if not isinstance(records, list):
        raise ValidationError("core records must be a list")
    issues = response.get("issues") or []
    if not isinstance(issues, list):
        raise ValidationError("core issues must be a list")
    provenance = response.get("provenance") or []
    if not isinstance(provenance, list):
        raise ValidationError("core provenance must be a list")
    artifacts_raw = response.get("artifacts") or []
    if not isinstance(artifacts_raw, list):
        raise ValidationError("core artifacts must be a list")

    issues_normalized: list[dict[str, Any]] = []
    for issue in issues:
        if not isinstance(issue, dict):
            raise ValidationError("each core issue must be an object")
        issues_normalized.append(
            {
                "code": str(issue.get("code") or "CORE_ISSUE"),
                "record_key": issue.get("record_key"),
                "field": issue.get("field"),
                "message": str(issue.get("message") or ""),
                "sources": issue.get("sources") or [],
                "required_action": issue.get("required_action"),
                "blocking": bool(issue.get("blocking", True)),
            }
        )

    blocking = any(issue["blocking"] for issue in issues_normalized)
    if status == "ready" and blocking:
        raise ValidationError("core returned ready with blocking issues")
    if status == "ready" and not records:
        raise ValidationError("core returned ready with zero records")
    if status == "waiting_input" and not issues_normalized:
        raise ValidationError("core returned waiting_input without issues")
    if status == "ready" and not response.get("content_hash"):
        raise ValidationError("core returned ready without content_hash")

    output_dir = output_dir.resolve()
    artifacts: list[dict[str, Any]] = []
    seen_paths: set[Path] = set()
    for raw in artifacts_raw:
        if not isinstance(raw, dict) or not raw.get("path"):
            raise ValidationError("each artifact must have a path")
        path = Path(str(raw["path"]))
        if not path.is_absolute():
            # Core may return either an output-relative filename or a cwd-relative
            # path already containing runtime/tasks/.../outputs. Never prefix twice.
            from_cwd = path.resolve()
            path = from_cwd if is_within(from_cwd, output_dir) else output_dir / path
        path = path.resolve()
        if not is_within(path, output_dir):
            raise ValidationError("core artifact path escapes the task output directory")
        if not path.is_file():
            raise ValidationError(f"core artifact is missing: {path.name}")
        if path in seen_paths:
            raise ValidationError(f"duplicate core artifact: {path.name}")
        seen_paths.add(path)
        expected = str(raw.get("sha256") or "")
        actual = sha256_file(path)
        if not expected or expected != actual:
            raise ValidationError(f"core artifact hash mismatch: {path.name}")
        filename = safe_filename(str(raw.get("filename") or path.name))
        template, template_sha, template_verified, template_error = \
            _verify_template_binding(raw, path)
        artifacts.append(
            {
                "path": str(path),
                "filename": filename,
                "sha256": actual,
                "size_bytes": path.stat().st_size,
                "kind": raw.get("kind"),
                # P4 rework F7：模板 key/hash 只有经服务端校验（固定模板
                # 当前字节 + 产物工作表）后才是可信契约；历史/未验证标签
                # 保留但界面必须降级为 partial/未验证。
                "template": template,
                "template_sha256": template_sha,
                "template_verified": template_verified,
                "template_error": template_error,
            }
        )
    if status == "ready" and not artifacts:
        raise ValidationError("core returned ready without output artifacts")

    layout = response.get("layout")
    if layout is not None and not isinstance(layout, dict):
        raise ValidationError("core layout must be a dict")
    if isinstance(layout, dict) and len(str(layout)) > 200_000:
        raise ValidationError("core layout is unreasonably large")

    return {
        "status": status,
        "kind": kind,
        "records": records,
        "issues": issues_normalized,
        "artifacts": artifacts,
        "provenance": [item for item in provenance if isinstance(item, dict)],
        "business_identity": response.get("business_identity"),
        "content_hash": response.get("content_hash"),
        "layout": layout or {},
    }