"""Publish locally verified workbooks using the existing core writer.

``write_parts`` is the P1 parts publisher. ``write_and_verify`` publishes a
parts ledger or both machine workbooks, re-reads them, and binds the files
to the declaration and review digests.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from cater.core.api import _template_dir, process_standard
from cater.core.reconcile import reconcile_machines
from cater.core.references import CountryIndex, MachineIndex
from cater.core.template_writer import (
    MACHINE_COMM_SPEC,
    MACHINE_MATERIALS_SPEC,
    PARTS_LEDGER_SPEC,
)
from cater.core.transform import build_machine_rows

from .sandbox import ensure_real_dir
from .template_readback import (
    build_delivery_manifest,
    verify_delivery_manifest,
    verify_machine_pair_readback,
    verify_template_readback,
)
from .validator import VerifiedParts

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_OUTPUT_SPECS = {
    "parts": (PARTS_LEDGER_SPEC,),
    "machine": (MACHINE_MATERIALS_SPEC, MACHINE_COMM_SPEC),
}


def parts_template_sha256() -> str:
    """Hash the exact template consumed by the reused core writer."""
    template = _template_dir() / PARTS_LEDGER_SPEC.template_filename
    return hashlib.sha256(template.read_bytes()).hexdigest()


def template_digests(business_type: str) -> dict[str, str]:
    """Hash every template ``write_and_verify`` will copy for ``business_type``."""
    specs = _OUTPUT_SPECS.get(business_type)
    if specs is None:
        raise ValueError(f"unsupported business_type: {business_type!r}")
    directory = _template_dir()
    return {
        spec.key: hashlib.sha256((directory / spec.template_filename).read_bytes()).hexdigest()
        for spec in specs
    }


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


def write_and_verify(
    verified: Any,
    destination_dir: str | Path,
    *,
    review_digest: str,
    expected_rows: list[dict] | dict[str, list[dict]] | None = None,
    expected_totals: dict | None = None,
) -> dict[str, Any]:
    """Publish one parts workbook, or both machine workbooks, only if readback passes.

    Source hashes are checked before staging and again before the files are
    moved into ``destination_dir``. A failed readback or a failed second
    machine publish leaves no workbook behind.
    """
    business_type = getattr(verified, "business_type", None)
    specs = _OUTPUT_SPECS.get(business_type)
    if specs is None:
        raise ValueError(f"unsupported business_type: {business_type!r}")
    declaration_digest = _require_sha256(
        getattr(verified, "declaration_digest", None), "declaration_digest")
    review_digest = _require_sha256(review_digest, "review_digest")
    _assert_manifest_unchanged(verified.manifest)
    directory = ensure_real_dir(Path(destination_dir))
    before_templates = template_digests(business_type)
    published_paths: dict[str, Path] = {}
    try:
        derived: dict[str, list] = {}
        with TemporaryDirectory(prefix=".publish-", dir=directory) as staging:
            response = process_standard(
                verified.ticket_id,
                verified.business_type,
                verified.standard,
                verified.destination,
                staging,
                references=verified.references,
                mail_rows=verified.mail_rows,
            )
            artifacts = _index_artifacts(response, specs)
            if template_digests(business_type) != before_templates:
                raise ValueError("template changed during workbook generation")
            staged_paths: dict[str, Path] = {}
            for spec in specs:
                artifact = artifacts[spec.key]
                if artifact.get("template_sha256") != before_templates[spec.key]:
                    raise ValueError("template changed during workbook generation")
                staged = Path(artifact["path"])
                if hashlib.sha256(staged.read_bytes()).hexdigest() != artifact.get("sha256"):
                    raise ValueError("workbook changed after core read-back")
                staged_paths[spec.key] = staged
            derived = _derived_rows(verified, response)
            _readback_all(
                business_type, specs, staged_paths, derived, expected_rows,
                expected_totals, declaration_digest, review_digest, before_templates,
            )
            _assert_manifest_unchanged(verified.manifest)
            published_paths = _publish_staged(directory, specs, staged_paths)
        published_reports = _readback_all(
            business_type, specs, published_paths, derived, expected_rows,
            expected_totals, declaration_digest, review_digest, before_templates,
        )
        ordered = [published_reports[spec.key] for spec in specs]
        delivery_manifest = build_delivery_manifest(
            verified.ticket_id,
            verified.input_revision,
            declaration_digest,
            review_digest,
            ordered,
        )
        manifest_issues = verify_delivery_manifest(
            delivery_manifest,
            expected_declaration_digest=declaration_digest,
            expected_review_digest=review_digest,
        )
        if manifest_issues:
            codes = ", ".join(issue.code for issue in manifest_issues)
            raise ValueError(f"delivery manifest blocked ({codes})")
        primary_key = "parts_ledger" if business_type == "parts" else "machine_comm"
        result = {
            "business_type": business_type,
            "outputs": {key: str(path) for key, path in published_paths.items()},
            "primary_output": str(published_paths[primary_key]),
            "template_digests": before_templates,
            "readback_reports": {
                key: report.to_dict() for key, report in published_reports.items()
            },
            "delivery_manifest": delivery_manifest,
        }
    except Exception:
        for path in published_paths.values():
            try:
                path.unlink()
            except OSError:
                pass
        raise
    return result


def _require_sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a 64-character SHA-256 hex digest")
    return value


def _assert_manifest_unchanged(manifest: Any) -> None:
    if manifest is None or isinstance(manifest, (str, bytes, Mapping)):
        raise ValueError("source changed before workbook publication")
    try:
        entries = list(manifest)
    except TypeError as exc:
        raise ValueError("source changed before workbook publication") from exc
    if not entries:
        raise ValueError("source changed before workbook publication")
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ValueError("source changed before workbook publication")
        raw_path = entry.get("path")
        expected = entry.get("sha256")
        if isinstance(raw_path, bool) or not isinstance(raw_path, (str, Path)):
            raise ValueError("source changed before workbook publication")
        if not isinstance(expected, str) or _SHA256_RE.fullmatch(expected) is None:
            raise ValueError("source changed before workbook publication")
        actual = _hash_regular_file(Path(raw_path))
        if actual.lower() != expected.lower():
            raise ValueError("source changed before workbook publication")


def _hash_regular_file(path: Path) -> str:
    if os.path.islink(path) or _is_reparse_point(path):
        raise ValueError("source changed before workbook publication")
    flags = os.O_RDONLY
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if nofollow:
        flags |= nofollow
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError("source changed before workbook publication") from exc
    # Buffered reads: raw os.read can report a short EOF on Windows xlsx files.
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("source changed before workbook publication")
        digest = hashlib.sha256()
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            while True:
                chunk = stream.read(1 << 16)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()
    finally:
        if fd >= 0:
            os.close(fd)


def _is_reparse_point(path: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        info = os.lstat(path)
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & 0x400)


def _index_artifacts(response: Mapping[str, Any], specs: tuple) -> dict[str, dict]:
    artifacts = list(response.get("artifacts") or [])
    issues = response.get("issues") or []
    if response.get("status") != "ready" or len(artifacts) != len(specs):
        codes = ", ".join(
            str(issue.get("code", "")) for issue in issues if isinstance(issue, Mapping))
        raise ValueError(f"writer did not produce a ready workbook ({codes})")
    by_key: dict[str, dict] = {}
    for artifact in artifacts:
        if not isinstance(artifact, Mapping):
            raise ValueError("writer did not produce a ready workbook ()")
        key = artifact.get("template")
        if not isinstance(key, str) or key in by_key:
            raise ValueError(f"writer returned a duplicate artifact ({key})")
        by_key[key] = dict(artifact)
    if set(by_key) != {spec.key for spec in specs}:
        raise ValueError("writer did not produce the expected artifacts")
    return by_key


def _derived_rows(verified: Any, response: Mapping[str, Any]) -> dict[str, list]:
    if verified.business_type == "parts":
        return {"parts_ledger": [record["row"] for record in response["records"]]}
    references = verified.references or {}
    machine_index = MachineIndex(
        references.get("machines"), references.get("machine_aliases"))
    country_index = CountryIndex(references.get("countries"))
    standard = verified.standard
    reconciled = reconcile_machines(
        list(verified.mail_rows),
        standard.invoice_rows,
        standard.packing_rows,
        standard.weight_groups,
        machine_index=machine_index,
    )
    material_rows, comm_rows, _records, _provenance = build_machine_rows(
        reconciled.records,
        machine_index,
        verified.destination,
        [],
        country_index=country_index,
    )
    return {"machine_materials": material_rows, "machine_comm": comm_rows}


def _rows_for(spec_key: str, business_type: str, expected_rows: Any,
              derived: Mapping[str, list]) -> list:
    if expected_rows is None:
        return list(derived[spec_key])
    if isinstance(expected_rows, Mapping):
        rows = expected_rows.get(spec_key, [])
        if not isinstance(rows, list):
            return []
        return rows
    if isinstance(expected_rows, list) and business_type == "parts" and spec_key == "parts_ledger":
        return expected_rows
    raise ValueError("expected_rows does not match the workbook")


def _totals_for(spec_key: str, expected_totals: dict | None) -> dict | None:
    if not expected_totals:
        return None
    nested = expected_totals.get(spec_key)
    if isinstance(nested, dict):
        return nested
    return expected_totals


def _readback_all(business_type: str, specs: tuple, paths: Mapping[str, Path],
                  derived: Mapping[str, list], expected_rows: Any,
                  expected_totals: dict | None, declaration_digest: str,
                  review_digest: str, before_templates: Mapping[str, str]) -> dict:
    template_dir = _template_dir()
    reports = {}
    for spec in specs:
        report = verify_template_readback(
            paths[spec.key],
            template_dir / spec.template_filename,
            spec.key,
            _rows_for(spec.key, business_type, expected_rows, derived),
            expected_totals=_totals_for(spec.key, expected_totals),
            declaration_digest=declaration_digest,
            review_digest=review_digest,
            expected_template_sha256=before_templates[spec.key],
            require_review_binding=True,
        )
        if not report.ok:
            codes = ", ".join(issue.code for issue in report.blocking_issues)
            raise ValueError(f"template readback blocked: {spec.key} ({codes})")
        reports[spec.key] = report
    if business_type == "machine":
        pair_issues = verify_machine_pair_readback(
            reports["machine_materials"],
            reports["machine_comm"],
            paths["machine_materials"],
            paths["machine_comm"],
        )
        if pair_issues:
            codes = ", ".join(issue.code for issue in pair_issues)
            raise ValueError(f"machine pair readback blocked ({codes})")
    return reports


def _publish_staged(directory: Path, specs: tuple,
                    staged_paths: Mapping[str, Path]) -> dict[str, Path]:
    published: dict[str, Path] = {}
    try:
        for spec in specs:
            target = directory / staged_paths[spec.key].name
            os.replace(staged_paths[spec.key], target)
            published[spec.key] = target
    except Exception:
        # A machine pair is one delivery. Drop the first file if the second move fails.
        for path in published.values():
            try:
                path.unlink()
            except OSError:
                pass
        raise
    return published
