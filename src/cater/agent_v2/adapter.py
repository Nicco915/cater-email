"""Publish a locally verified parts ledger using the existing core writer."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from cater.core.api import _template_dir, process_standard
from cater.core.template_writer import PARTS_LEDGER_SPEC

from .sandbox import ensure_real_dir
from .validator import VerifiedParts


def parts_template_sha256() -> str:
    """Hash the exact template consumed by the reused core writer."""
    template = _template_dir() / PARTS_LEDGER_SPEC.template_filename
    return hashlib.sha256(template.read_bytes()).hexdigest()


def write_parts(verified: VerifiedParts, destination_dir: str | Path) -> Path:
    """Stage the core's read-back-verified workbook, then publish it atomically."""
    directory = ensure_real_dir(Path(destination_dir))
    template_sha256 = parts_template_sha256()
    with TemporaryDirectory(prefix=".parts-", dir=directory) as staging:
        response = process_standard(
            verified.parsed.invoice_no, "parts", verified.parsed,
            verified.destination, staging,
        )
        artifacts = response["artifacts"]
        if response["status"] != "ready" or len(artifacts) != 1:
            codes = ", ".join(issue["code"] for issue in response["issues"])
            raise ValueError(f"parts writer did not produce a ready workbook ({codes})")
        artifact = artifacts[0]
        if (artifact["template_sha256"] != template_sha256
                or parts_template_sha256() != template_sha256):
            raise ValueError("template changed during workbook generation")
        staged = Path(artifact["path"])
        if hashlib.sha256(staged.read_bytes()).hexdigest() != artifact["sha256"]:
            raise ValueError("workbook changed after core read-back")
        if hashlib.sha256(verified.source.read_bytes()).hexdigest() != verified.source_sha256:
            raise ValueError("source changed before workbook publication")
        published = directory / staged.name
        os.replace(staged, published)
        return published
