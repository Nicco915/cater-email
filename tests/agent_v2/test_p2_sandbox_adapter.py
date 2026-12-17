"""P2 multi-file sandbox mounts, unified publication, and skill queries.

All inputs are synthetic files created in pytest temp directories. These tests
do not read input/, output/, or database/.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest

from cater.agent_v2 import sandbox
from cater.agent_v2.adapter import (
    parts_template_sha256,
    template_digests,
    write_and_verify,
)
from cater.agent_v2.evidence import (
    CARE_KIT_RULE_ID,
    declaration_to_machine_standard,
    declaration_to_parts_standard,
    validate_declaration,
)
from cater.agent_v2.knowledge import search_skills
from cater.agent_v2.sandbox import (
    SOURCE_TARGET,
    Sandbox,
    SandboxError,
    sandbox_mount_map,
)
from cater.agent_v2.synthetic_p2 import (
    build_machine_normal,
    build_machine_unfamiliar_layout,
    build_parts_care_kit_boundary,
    build_parts_normal,
    build_parts_unfamiliar_layout,
)
from cater.agent_v2.template_readback import (
    MACHINE_COMM_SPEC,
    MACHINE_MATERIALS_SPEC,
    verify_delivery_manifest,
)
from cater.core.api import OUTPUT_NAMES

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "cater" / "agent_v2" / "skills"
HEADINGS = ("触发条件", "步骤", "例外", "自检")


class _Stdin:
    def __init__(self):
        self.data = bytearray()

    def write(self, data: bytes) -> int:
        self.data.extend(data)
        return len(data)

    def close(self) -> None:
        return None


class _Reader:
    def __init__(self, data: bytes = b""):
        self._data = data
        self._index = 0

    def read(self, count: int) -> bytes:
        chunk = self._data[self._index:self._index + count]
        self._index += len(chunk)
        return chunk


class _Proc:
    def __init__(self, stdout: bytes = b"ok\n", stderr: bytes = b"", returncode: int = 0):
        self.stdin = _Stdin()
        self.stdout = _Reader(stdout)
        self.stderr = _Reader(stderr)
        self.returncode = None
        self.pid = 0
        self._returncode = returncode

    def wait(self, timeout=None):
        self.returncode = self._returncode
        return self._returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


def _mounts(command: list[str]) -> list[str]:
    return [command[index + 1] for index, token in enumerate(command) if token == "--mount"]


def _targets(command: list[str]) -> list[str]:
    found = []
    for mount in _mounts(command):
        target = mount.split("target=", 1)[1].split(",", 1)[0]
        found.append(target)
    return found


def _patch_docker(monkeypatch, popen):
    monkeypatch.setattr(sandbox.subprocess, "Popen", popen)
    monkeypatch.setattr(sandbox, "_remove_container", lambda name: None)


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return workspace


def _review_digest(declaration_digest: str) -> str:
    return hashlib.sha256(f"syn-review:{declaration_digest}".encode("utf-8")).hexdigest()


def _verified(bundle: dict, *, approved_rules=()):
    declaration = bundle["expected_declaration"]
    report = validate_declaration(
        declaration,
        bundle["manifest"],
        references=bundle["references"],
        confirmations=bundle["confirmations"],
        approved_rules=approved_rules,
    )
    assert report.ok, report.to_dict()
    if declaration["business_type"] == "parts":
        standard = declaration_to_parts_standard(
            declaration,
            bundle["manifest"],
            references=bundle["references"],
            confirmations=bundle["confirmations"],
            approved_rules=approved_rules,
        )
        mail_rows = ()
    else:
        standard, mail_rows = declaration_to_machine_standard(
            declaration,
            bundle["manifest"],
            references=bundle["references"],
            confirmations=bundle["confirmations"],
            approved_rules=approved_rules,
        )
    assert standard.issues == []
    dest = declaration["destination"]
    return SimpleNamespace(
        business_type=declaration["business_type"],
        ticket_id=bundle["ticket_id"],
        input_revision=bundle["input_revision"],
        manifest=list(bundle["manifest"]),
        declaration_digest=report.declaration_digest,
        destination={"alpha3": dest["value"], "name": dest.get("name") or dest["value"]},
        standard=standard,
        mail_rows=mail_rows,
        references=bundle["references"],
    )


def _xlsx(dest: Path) -> list[Path]:
    if not dest.exists():
        return []
    return [path for path in dest.rglob("*.xlsx") if path.is_file()]


def _publish(bundle: dict, dest: Path, **kwargs):
    approved = kwargs.pop("approved_rules", ())
    verified = _verified(bundle, approved_rules=approved)
    review = kwargs.pop("review_digest", None) or _review_digest(verified.declaration_digest)
    if "expected_totals" not in kwargs and kwargs.get("expected_rows") is None:
        kwargs["expected_totals"] = bundle["expected_totals"]
    result = write_and_verify(verified, dest, review_digest=review, **kwargs)
    return verified, review, result


def test_sandbox_mount_map_sanitizes_and_refuses_bad_manifests():
    mapped = sandbox_mount_map([
        {"file_id": "m1", "path": "/tmp/synthetic/note.html", "filename": "note.html"},
        {"file_id": "f1", "path": Path("/tmp/synthetic/a b.xlsx"), "filename": "a b.xlsx"},
        {"file_id": "f2", "path": "/tmp/synthetic/报价(1).xls"},
    ])
    assert list(mapped) == ["m1_note.html", "f1_a_b.xlsx", "f2____1_.xls"]
    assert mapped["f1_a_b.xlsx"] == Path("/tmp/synthetic/a b.xlsx")
    assert mapped["f2____1_.xls"] == Path("/tmp/synthetic/报价(1).xls")

    with pytest.raises(SandboxError, match="manifest is empty"):
        sandbox_mount_map([])
    with pytest.raises(SandboxError, match="manifest is invalid"):
        sandbox_mount_map("f1")  # type: ignore[arg-type]
    with pytest.raises(SandboxError, match="file_id and path"):
        sandbox_mount_map([{"file_id": "f1"}])
    with pytest.raises(SandboxError, match="file_id is not safe"):
        sandbox_mount_map([{"file_id": "../f1", "path": "/tmp/a.xlsx"}])
    with pytest.raises(SandboxError, match="file_id is not safe"):
        sandbox_mount_map([{"file_id": "a..b", "path": "/tmp/a.xlsx"}])
    with pytest.raises(SandboxError, match="duplicate mount key"):
        sandbox_mount_map([
            {"file_id": "f1", "path": "/tmp/1.xlsx", "filename": "a b.xlsx"},
            {"file_id": "f1", "path": "/tmp/2.xlsx", "filename": "a_b.xlsx"},
        ])
    with pytest.raises(SandboxError, match="mount key is not safe"):
        sandbox_mount_map([{"file_id": "f1", "path": "/tmp/a.xlsx", "filename": ".."}])


def test_multi_source_command_mounts_readonly_in_sorted_order(tmp_path: Path):
    workspace = _workspace(tmp_path)
    book = tmp_path / "book.xlsx"
    mail = tmp_path / "note.html"
    shipment = tmp_path / "shipment.xlsx"
    book.write_bytes(b"book")
    mail.write_bytes(b"mail")
    shipment.write_bytes(b"ship")
    sources = sandbox_mount_map([
        {"file_id": "m1", "path": mail, "filename": "note.html"},
        {"file_id": "f1", "path": book, "filename": "book.xlsx"},
    ])
    command = Sandbox(None, workspace, sources=sources).docker_run_command(
        "cater-agent-v2-multi")
    assert ("--network", "none") in list(zip(command, command[1:]))
    assert "--read-only" in command
    assert ("--cap-drop", "ALL") in list(zip(command, command[1:]))
    assert "--privileged" not in command
    mounts = _mounts(command)
    assert len(mounts) == 2
    assert _targets(command) == ["/input/f1_book.xlsx", "/input/m1_note.html"]
    for mount in mounts:
        assert mount.startswith("type=bind,source=")
        assert "bind-propagation=rprivate,readonly" in mount
        assert mount.endswith(",readonly")
    assert workspace.as_posix() not in "\n".join(command)
    assert SOURCE_TARGET not in _targets(command)

    paired = Sandbox(shipment, workspace, sources=sources).docker_run_command(
        "cater-agent-v2-multi")
    assert _targets(paired) == [
        "/input/f1_book.xlsx",
        "/input/m1_note.html",
        SOURCE_TARGET,
    ]
    assert all("readonly" in mount for mount in _mounts(paired))


def test_single_source_command_matches_p0(tmp_path: Path):
    workspace = _workspace(tmp_path)
    source = tmp_path / "shipment.xlsx"
    candidate = tmp_path / "result.json"
    source.write_bytes(b"ship")
    candidate.write_text("{}", encoding="utf-8")
    name = "cater-agent-v2-same"
    left = Sandbox(source, workspace, candidate).docker_run_command(name)
    right = Sandbox(source, workspace, candidate, sources=None).docker_run_command(name)
    assert left == right
    assert _targets(left) == [SOURCE_TARGET, "/candidate/result.json"]
    assert left[-6:] == ["cater-agent-v2:p0", "python", "-I", "-B", "-u", "-"]


def test_multi_source_refuses_linked_mount(tmp_path: Path, portable_symlink):
    workspace = _workspace(tmp_path)
    other = tmp_path / "other.xlsx"
    other.write_bytes(b"other")
    linked = tmp_path / "linked.xlsx"
    portable_symlink(linked, other)
    with pytest.raises(SandboxError, match="symlink refused"):
        Sandbox(None, workspace, sources={"f1_linked.xlsx": linked}).docker_run_command(
            "cater-agent-v2-refuse"
        )


def test_multi_source_refuses_unsafe_mounts(tmp_path: Path):
    workspace = _workspace(tmp_path)
    source = tmp_path / "shipment.xlsx"
    other = tmp_path / "other.xlsx"
    source.write_bytes(b"ship")
    other.write_bytes(b"other")
    name = "cater-agent-v2-refuse"

    dotted = other.parent / ".." / other.parent.name / other.name
    with pytest.raises(SandboxError, match=r"path contains \.\."):
        Sandbox(None, workspace, sources={"f1_other.xlsx": dotted}).docker_run_command(name)

    inside = workspace / "inside.xlsx"
    inside.write_bytes(b"inside")
    with pytest.raises(SandboxError, match="source is inside workspace"):
        Sandbox(None, workspace, sources={"f1_inside.xlsx": inside}).docker_run_command(name)

    for key in ("a/b.xlsx", "..", "a..b", "has,comma", " bad", ""):
        with pytest.raises(SandboxError, match="not safe"):
            Sandbox(None, workspace, sources={key: other}).docker_run_command(name)

    comma = tmp_path / "a,b.xlsx"
    comma.write_bytes(b"comma")
    with pytest.raises(SandboxError, match="mount delimiter"):
        Sandbox(None, workspace, sources={"f1_ab.xlsx": comma}).docker_run_command(name)

    with pytest.raises(SandboxError, match="duplicate mount target"):
        Sandbox(source, workspace, sources={"shipment.xlsx": other}).docker_run_command(name)

    with pytest.raises(SandboxError, match="same file"):
        Sandbox(source, workspace, other, sources={"f1_other.xlsx": other}).docker_run_command(name)

    with pytest.raises(SandboxError, match="source is required"):
        Sandbox(None, workspace, sources={}).docker_run_command(name)


def test_mutation_of_any_mounted_source_is_refused(tmp_path: Path, monkeypatch):
    workspace = _workspace(tmp_path)
    shipment = tmp_path / "shipment.xlsx"
    extra = tmp_path / "extra.html"
    shipment.write_bytes(b"ship")
    extra.write_bytes(b"extra")
    sources = {"m1_extra.html": extra}

    def tamper_extra(command, **kwargs):
        extra.write_bytes(b"extra-tampered")
        return _Proc()

    _patch_docker(monkeypatch, tamper_extra)
    result = Sandbox(shipment, workspace, sources=sources).run("print(1)")
    assert result["ok"] is False
    assert result["error"] == "source mutated"

    extra.write_bytes(b"extra")

    def tamper_primary(command, **kwargs):
        shipment.write_bytes(b"ship-tampered")
        return _Proc()

    _patch_docker(monkeypatch, tamper_primary)
    result = Sandbox(shipment, workspace, sources=sources).run("print(1)")
    assert result["error"] == "source mutated"

    shipment.write_bytes(b"ship")
    untouched = {"calls": 0}

    def succeed(command, **kwargs):
        untouched["calls"] += 1
        return _Proc(stdout=b"ok\n")

    _patch_docker(monkeypatch, succeed)
    clean = Sandbox(shipment, workspace).run("print(1)")
    assert clean == {"ok": True, "output": "ok\n", "error": ""}
    assert untouched["calls"] == 1


def test_template_digests_follow_business_type():
    parts = template_digests("parts")
    machine = template_digests("machine")
    assert set(parts) == {"parts_ledger"}
    assert parts["parts_ledger"] == parts_template_sha256()
    assert set(machine) == {"machine_materials", "machine_comm"}
    assert len(machine["machine_materials"]) == 64
    assert machine["machine_materials"] != machine["machine_comm"]
    with pytest.raises(ValueError, match="unsupported business_type"):
        template_digests("other")


def test_parts_happy_paths_publish_one_ledger(tmp_path: Path):
    normal = tmp_path / "normal"
    unfamiliar = tmp_path / "unfamiliar"
    care = tmp_path / "care"
    for path in (normal, unfamiliar, care):
        path.mkdir()
    cases = [
        ("normal", build_parts_normal(normal), ()),
        ("unfamiliar", build_parts_unfamiliar_layout(unfamiliar), ()),
        ("care", build_parts_care_kit_boundary(care, residual_cents=5), {CARE_KIT_RULE_ID}),
    ]
    for name, bundle, approved in cases:
        dest = tmp_path / f"out-{name}"
        verified, review, result = _publish(bundle, dest, approved_rules=approved)
        assert result["business_type"] == "parts"
        output = Path(result["primary_output"])
        assert output.name == OUTPUT_NAMES["parts_ledger"]
        assert output.is_file()
        assert set(result["outputs"]) == {"parts_ledger"}
        assert result["template_digests"] == template_digests("parts")
        assert result["readback_reports"]["parts_ledger"]["ok"] is True
        assert verify_delivery_manifest(
            result["delivery_manifest"],
            expected_declaration_digest=verified.declaration_digest,
            expected_review_digest=review,
        ) == []
        assert _xlsx(dest) == [output]


def test_machine_happy_paths_publish_both_workbooks(tmp_path: Path):
    normal_root = tmp_path / "normal"
    normal_root.mkdir()
    normal = build_machine_normal(normal_root)
    dest = tmp_path / "out-normal"
    verified, review, result = _publish(normal, dest)
    assert set(result["outputs"]) == {"machine_materials", "machine_comm"}
    materials = Path(result["outputs"]["machine_materials"])
    comm = Path(result["outputs"]["machine_comm"])
    assert materials.name == OUTPUT_NAMES["machine_materials"]
    assert comm.name == OUTPUT_NAMES["machine_comm"]
    assert Path(result["primary_output"]) == comm
    assert result["readback_reports"]["machine_materials"]["ok"] is True
    assert result["readback_reports"]["machine_comm"]["ok"] is True
    assert result["readback_reports"]["machine_comm"]["row_count"] == 3
    assert verify_delivery_manifest(
        result["delivery_manifest"],
        expected_declaration_digest=verified.declaration_digest,
        expected_review_digest=review,
    ) == []
    assert {path.name for path in _xlsx(dest)} == {
        OUTPUT_NAMES["machine_materials"], OUTPUT_NAMES["machine_comm"],
    }

    book = openpyxl.load_workbook(comm)
    try:
        sheet = book[MACHINE_COMM_SPEC.sheet_name]
        assert sheet["F3"].value == "0620186623"
        assert sheet["F3"].data_type in ("s", "inlineStr")
    finally:
        book.close()
    materials_book = openpyxl.load_workbook(materials)
    try:
        sheet = materials_book[MACHINE_MATERIALS_SPEC.sheet_name]
        assert "123KW" in str(sheet["D6"].value)
    finally:
        materials_book.close()

    unfamiliar_root = tmp_path / "unfamiliar"
    unfamiliar_root.mkdir()
    unfamiliar = build_machine_unfamiliar_layout(unfamiliar_root)
    other = tmp_path / "out-unfamiliar"
    _verified_unfamiliar, _review, unfamiliar_result = _publish(unfamiliar, other)
    assert unfamiliar_result["readback_reports"]["machine_materials"]["row_count"] == 2
    assert unfamiliar_result["readback_reports"]["machine_comm"]["row_count"] == 2
    assert len(_xlsx(other)) == 2


def test_publication_blocks_leave_zero_files(tmp_path: Path):
    source = tmp_path / "src"
    source.mkdir()
    bundle = build_parts_normal(source)
    verified = _verified(bundle)
    review = _review_digest(verified.declaration_digest)

    tampered = tmp_path / "tampered"
    verified.manifest = [dict(entry) for entry in verified.manifest]
    verified.manifest[0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="source changed before workbook publication"):
        write_and_verify(verified, tampered, review_digest=review)
    assert _xlsx(tampered) == []

    fresh = _verified(bundle)
    bad_review = tmp_path / "bad-review"
    with pytest.raises(ValueError, match="review_digest"):
        write_and_verify(fresh, bad_review, review_digest="not-a-digest")
    with pytest.raises(ValueError, match="review_digest"):
        write_and_verify(fresh, bad_review, review_digest=None)  # type: ignore[arg-type]
    assert _xlsx(bad_review) == []

    bad_rows = tmp_path / "bad-rows"
    with pytest.raises(ValueError, match="template readback blocked"):
        write_and_verify(
            fresh, bad_rows, review_digest=review,
            expected_rows=[{"part_code": "WRONG-PART"}],
        )
    assert _xlsx(bad_rows) == []

    bad_totals = tmp_path / "bad-totals"
    with pytest.raises(ValueError, match="TOTAL_MISMATCH"):
        write_and_verify(
            fresh, bad_totals, review_digest=review,
            expected_totals={"declared_total": "999999"},
        )
    assert _xlsx(bad_totals) == []

    machine_root = tmp_path / "machine"
    machine_root.mkdir()
    machine = _verified(build_machine_normal(machine_root))
    machine_dest = tmp_path / "bad-machine"
    with pytest.raises(ValueError, match="template readback blocked"):
        write_and_verify(
            machine,
            machine_dest,
            review_digest=_review_digest(machine.declaration_digest),
            expected_rows={
                "machine_materials": [{"part_code": "NOT-A-MACHINE"}],
                "machine_comm": [{"mso": "NOT-A-MACHINE"}],
            },
        )
    assert _xlsx(machine_dest) == []


def test_manifest_symlink_is_not_published(tmp_path: Path, portable_symlink):
    source = tmp_path / "src"
    source.mkdir()
    bundle = build_parts_normal(source)
    verified = _verified(bundle)
    link = tmp_path / "linked.xlsx"
    portable_symlink(link, verified.manifest[0]["path"])
    verified.manifest = [dict(verified.manifest[0], path=str(link))]
    dest = tmp_path / "out"
    with pytest.raises(ValueError, match="source changed before workbook publication"):
        write_and_verify(
            verified, dest, review_digest=_review_digest(verified.declaration_digest))
    assert _xlsx(dest) == []


def test_second_machine_publish_failure_removes_the_first(tmp_path: Path, monkeypatch):
    source = tmp_path / "src"
    source.mkdir()
    verified = _verified(build_machine_normal(source))
    dest = tmp_path / "out"
    real_replace = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise OSError("synthetic publish failure")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    with pytest.raises(OSError, match="synthetic publish failure"):
        write_and_verify(
            verified, dest, review_digest=_review_digest(verified.declaration_digest))
    assert calls["n"] >= 2
    assert _xlsx(dest) == []


def _git_env():
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_AUTHOR_NAME": "Synthetic",
        "GIT_AUTHOR_EMAIL": "agent@cater.local",
        "GIT_COMMITTER_NAME": "Synthetic",
        "GIT_COMMITTER_EMAIL": "agent@cater.local",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    })
    return env


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-c", "safe.directory=*", "-c", "commit.gpgsign=false",
         "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
        check=False, capture_output=True, env=_git_env(),
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace")
        raise AssertionError(f"git {' '.join(args)} failed: {detail}")
    return completed.stdout.decode("utf-8")


def test_p2_skill_queries_hit_the_expected_documents(tmp_path: Path):
    for path in sorted(PACKAGE.glob("*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        for heading in HEADINGS:
            assert heading in text
    source = (PACKAGE / "source-evidence" / "SKILL.md").read_text(encoding="utf-8")
    declaration = (PACKAGE / "declaration" / "SKILL.md").read_text(encoding="utf-8")
    review = (PACKAGE / "independent-review" / "SKILL.md").read_text(encoding="utf-8")
    assert source.split("summary: ", 1)[1].startswith("从本票单个 xlsx")
    assert "extract_text" in source and "blockquote" in source and "[start, end)" in source
    assert "1433" not in source and "盲审" not in source
    assert "0.05" in declaration and "0.06" in declaration and "915F" in declaration
    assert "weight_groups" in declaration and "1433" in declaration
    assert "waiting_business" in review and "tech_blocked" in review and "session_id" in review
    assert "declaration" not in review.split("---", 2)[-1]

    repo = tmp_path / "knowledge"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "README").write_text("synthetic\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    for path in sorted(PACKAGE.glob("*/SKILL.md")):
        target = repo / "src" / "cater" / "agent_v2" / "skills" / path.parent.name / "SKILL.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "skills")
    revision = _git(repo, "rev-parse", "HEAD").strip()

    def names(role: str, query: str) -> list[str]:
        return [item["name"] for item in search_skills(repo, revision, role, query)]

    assert names("generator", "machine declaration") == ["原件取证", "申报处理"]
    assert names("reviewer", "machine declaration") == ["原件取证"]
    assert names("reviewer", "L2 review") == ["独立审核"]
    assert names("generator", "L2 review") == []
    assert names("generator", "parts declaration workbook evidence") == ["原件取证", "申报处理"]
    assert names("reviewer", "parts independent blind review comparison") == ["原件取证", "独立审核"]
