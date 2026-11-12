"""证据层公共入口（plan/ai-integration 阶段 P1，contracts.md §1）。

稳定导入面（后续阶段依赖，不经本层不得触碰内部模块）：

- :class:`EvidenceBundle` / :class:`SourceManifest` / :class:`Region` /
  :class:`EvidenceCell` / :func:`load_bundle` / :class:`BundleSchemaError`
- :func:`extract_workbook` / :class:`WorkbookLimits`
- :func:`extract_mail_html` / :func:`extract_mail_text` / :class:`MailLimits`
- 常量 ``SCHEMA_VERSION`` / ``EXTRACTOR_VERSION``

JSON 契约见 docs/evidence-and-mapping.md §1。
"""
from .bundle import (EXTRACTOR_VERSION, SCHEMA_VERSION, BundleSchemaError,
                     EvidenceBundle, EvidenceCell, Region, SourceManifest,
                     load_bundle, stable_id, validate_bundle_structure)
from .mail import MailLimits, extract_mail_html, extract_mail_text
from .workbook import WorkbookLimits, extract_workbook

__all__ = [
    "SCHEMA_VERSION", "EXTRACTOR_VERSION",
    "BundleSchemaError", "EvidenceBundle", "EvidenceCell", "Region",
    "SourceManifest", "load_bundle", "stable_id", "validate_bundle_structure",
    "WorkbookLimits", "extract_workbook",
    "MailLimits", "extract_mail_html", "extract_mail_text",
]
