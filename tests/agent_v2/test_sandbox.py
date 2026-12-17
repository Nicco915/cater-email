"""Defensive checks for the offline P0 sandbox and its synthetic fixtures.

These tests use generated workbooks only. They do not read commercial
files, and they do not execute agent code on the host when Docker is absent.
Container behavior runs only when the fixed image ``cater-agent-v2:p0`` is
already present locally.
"""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path

import openpyxl
import pytest

from cater.agent_v2 import sandbox
from cater.agent_v2.fixtures import SPECS, create
from cater.agent_v2.sandbox import (
    CANDIDATE_TARGET,
    CPUS,
    IMAGE,
    MEMORY,
    PIDS_LIMIT,
    SOURCE_TARGET,
    Sandbox,
    SandboxError,
    TMPFS_SIZE,
    WORK_TARGET,
)

DOCKERFILE = Path(__file__).resolve().parents[2] / "docker" / "agent-v2" / "Dockerfile"
SECRET = "deepseek-test-secret-not-for-container"


class _Stdin:
    def __init__(self):
        self.data = bytearray()

    def write(self, data: bytes) -> int:
        self.data.extend(data)
        return len(data)

    def close(self) -> None:
        return None


class _Reader:
    def __init__(self, data: bytes = b"", hold: threading.Event | None = None):
        self._data = data
        self._index = 0
        self._hold = hold

    def read(self, count: int) -> bytes:
        if self._hold is not None and self._index >= len(self._data):
            self._hold.wait(2)
            self._hold = None
            return b""
        chunk = self._data[self._index:self._index + count]
        self._index += len(chunk)
        return chunk


class _Proc:
    def __init__(self, stdout: bytes = b"ok\n", stderr: bytes = b"",
                 returncode: int = 0, hold: threading.Event | None = None):
        self.stdin = _Stdin()
        self.stdout = _Reader(stdout, hold)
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


def _shipment(tmp_path: Path):
    create(tmp_path)
    workspace = tmp_path / "a" / "workspace"
    workspace.mkdir()
    return tmp_path / "a" / "source" / "shipment.xlsx", workspace


def _mounts(command: list[str]) -> list[str]:
    return [command[index + 1] for index, token in enumerate(command) if token == "--mount"]


def _patch_docker(monkeypatch, proc: _Proc | None = None, *, missing: bool = False):
    calls = []

    def popen(command, **kwargs):
        calls.append((command, kwargs))
        if missing:
            raise FileNotFoundError("docker")
        return proc

    removed = []
    monkeypatch.setattr(sandbox.subprocess, "Popen", popen)
    monkeypatch.setattr(sandbox, "_remove_container", lambda name: removed.append(name))
    return calls, removed


def test_fixtures_create_two_different_synthetic_shipments(tmp_path: Path):
    create(tmp_path)
    paths = {
        ticket: tmp_path / ticket / "source" / "shipment.xlsx" for ticket in ("a", "b")
    }
    assert paths["a"].is_file() and paths["b"].is_file()
    assert paths["a"].read_bytes() != paths["b"].read_bytes()
    books = {ticket: openpyxl.load_workbook(path) for ticket, path in paths.items()}
    for ticket, book in books.items():
        spec = SPECS[ticket]
        assert book.sheetnames[0] == "Archive"
        assert book["Archive"].sheet_state == "hidden"
        assert book.active.title == "Dispatch"
        dispatch = book["Dispatch"]
        assert dispatch["F5"].value == spec["invoice"]
        assert dispatch["D8"].value == spec["destination"]
        assert dispatch["C13"].value == spec["rows"][0][0]
        assert dispatch["F13"].value == spec["rows"][0][1]
        assert dispatch["H13"].value == pytest.approx(spec["rows"][0][2])
        assert dispatch["C15"].value == spec["rows"][1][0]
        total = dispatch["F13"].value * dispatch["H13"].value
        total += dispatch["F15"].value * dispatch["H15"].value
        assert total == pytest.approx(spec["printed_total"])
        assert book["Archive"]["B1"].value == spec["archive_invoice"]
    assert books["a"]["Dispatch"]["F5"].value == "TEST-482"
    assert books["a"]["Dispatch"]["D8"].value == "刚果"
    assert books["b"]["Dispatch"]["D8"].value != "刚果"
    assert books["b"]["Dispatch"]["F5"].value != "TEST-482"


def test_create_refuses_linked_root(tmp_path: Path, portable_symlink):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    portable_symlink(link, real, target_is_directory=True)
    with pytest.raises(SandboxError, match="symlink refused"):
        create(link)
    assert not (real / "a").exists()


def test_create_refuses_linked_workbook(tmp_path: Path, portable_symlink):
    create(tmp_path)
    target = tmp_path / "a" / "source" / "shipment.xlsx"
    outside = tmp_path / "outside.xlsx"
    outside.write_bytes(b"leave-me")
    target.unlink()
    portable_symlink(target, outside)
    with pytest.raises(SandboxError, match="symlink refused"):
        create(tmp_path)
    assert outside.read_bytes() == b"leave-me"


def test_create_refuses_linked_parent(tmp_path: Path, portable_symlink):
    create(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = tmp_path / "linked"
    linked.mkdir()
    portable_symlink(linked / "a", outside, target_is_directory=True)
    with pytest.raises(SandboxError, match="symlink refused"):
        create(linked)
    assert not (outside / "source").exists()


def test_create_refuses_dotdot(tmp_path: Path):
    nested = tmp_path / "nested"
    nested.mkdir()
    with pytest.raises(SandboxError, match="path contains"):
        create(nested / ".." / "nested")


def test_dockerfile_pins_offline_image():
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "FROM python:3.12.12-alpine3.23@sha256:2d91681153dd4b8cdb52d4fd34a17b9edbafa4dd3086143cfd4b6c3a84c1acb0" in text
    assert ":latest" not in text
    assert "openpyxl==3.1.5" in text
    assert "et_xmlfile==2.0.0" in text
    assert "USER nobody" in text
    assert "USER root" not in text
    assert "cater-agent-v2:p0" in text
    assert IMAGE == "cater-agent-v2:p0"


def test_command_is_fixed_offline_and_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
    source, workspace = _shipment(tmp_path)
    workspace = tmp_path / "work space"
    workspace.mkdir()
    candidate = tmp_path / "result.json"
    candidate.write_text('{"invoice":"TEST-482"}', encoding="utf-8")
    command = Sandbox(source, workspace, candidate).docker_run_command(
        "cater-agent-v2-test")
    assert command[0] == "docker"
    assert "--privileged" not in command
    assert ("--network", "none") in list(zip(command, command[1:]))
    assert ("--network", "host") not in list(zip(command, command[1:]))
    assert ("--ipc", "private") in list(zip(command, command[1:]))
    assert ("--ipc", "host") not in list(zip(command, command[1:]))
    assert ("--pull", "never") in list(zip(command, command[1:]))
    assert "--read-only" in command
    assert ("--cap-drop", "ALL") in list(zip(command, command[1:]))
    assert ("--security-opt", "no-new-privileges:true") in list(zip(command, command[1:]))
    assert ("--memory", MEMORY) in list(zip(command, command[1:]))
    assert ("--memory-swap", MEMORY) in list(zip(command, command[1:]))
    assert ("--cpus", CPUS) in list(zip(command, command[1:]))
    assert ("--pids-limit", PIDS_LIMIT) in list(zip(command, command[1:]))
    assert "--interactive" in command
    assert "--rm" in command and "--init" in command
    user = command[command.index("--user") + 1]
    assert user not in {"0", "0:0", "root"}
    assert not user.startswith("0:")
    tmpfs = [command[index + 1] for index, token in enumerate(command) if token == "--tmpfs"]
    assert tmpfs == [
        f"/tmp:rw,nosuid,nodev,noexec,size={TMPFS_SIZE},mode=1777",
        f"{WORK_TARGET}:rw,nosuid,nodev,noexec,size={TMPFS_SIZE},mode=1777",
    ]
    mounts = _mounts(command)
    assert len(mounts) == 2
    assert mounts[0].endswith(f"target={SOURCE_TARGET},bind-propagation=rprivate,readonly")
    assert f"source={source.as_posix()}" in mounts[0]
    assert mounts[1].endswith(f"target={CANDIDATE_TARGET},bind-propagation=rprivate,readonly")
    assert workspace.as_posix() not in "\n".join(command)
    assert WORK_TARGET not in "\n".join(mounts)
    assert command[-6:] == [IMAGE, "python", "-I", "-B", "-u", "-"]
    assert SECRET not in "\n".join(command)
    assert "DEEPSEEK_API_KEY" not in command
    assert not any("docker.sock" in token for token in command)


def test_blind_run_does_not_mount_candidate(tmp_path):
    source, workspace = _shipment(tmp_path)
    command = Sandbox(source, workspace).docker_run_command("cater-agent-v2-blind")
    mounts = _mounts(command)
    assert len(mounts) == 1
    assert mounts[0].endswith(f"target={SOURCE_TARGET},bind-propagation=rprivate,readonly")
    assert all(CANDIDATE_TARGET not in mount for mount in mounts)
    assert workspace.as_posix() not in "\n".join(command)
    assert "--interactive" in command


def test_refuses_linked_source(tmp_path, monkeypatch, portable_symlink):
    source, workspace = _shipment(tmp_path)
    calls, _removed = _patch_docker(monkeypatch, missing=True)
    outside = tmp_path / "secret.xlsx"
    outside.write_bytes(b"secret")
    linked = tmp_path / "linked.xlsx"
    portable_symlink(linked, outside)
    result = Sandbox(linked, workspace).run("print(1)")
    assert result["ok"] is False
    assert "symlink refused" in result["error"]
    assert calls == []


def test_refuses_linked_workspace(tmp_path, portable_symlink):
    source, workspace = _shipment(tmp_path)
    linked_work = tmp_path / "linked-work"
    portable_symlink(linked_work, workspace, target_is_directory=True)
    result = Sandbox(source, linked_work).run("print(1)")
    assert "symlink refused" in result["error"]


def test_refuses_same_file_and_workspace_escape(tmp_path, monkeypatch):
    source, workspace = _shipment(tmp_path)
    calls, _removed = _patch_docker(monkeypatch, missing=True)
    inside = workspace / "shipment.xlsx"
    inside.write_bytes(source.read_bytes())
    result = Sandbox(inside, workspace).run("print(1)")
    assert result["error"] == "source is inside workspace"

    candidate = workspace / "result.json"
    candidate.write_text("{}", encoding="utf-8")
    result = Sandbox(source, workspace, candidate).run("print(1)")
    assert result["error"] == "candidate is inside workspace"

    external = tmp_path / "result.json"
    os.link(source, external)
    result = Sandbox(source, workspace, external).run("print(1)")
    assert result["error"] == "source and candidate are the same file"
    assert calls == []


def test_refuses_dotdot_comma_missing_and_non_files(tmp_path, monkeypatch):
    source, workspace = _shipment(tmp_path)
    calls, _removed = _patch_docker(monkeypatch, missing=True)
    dotted = source.parent / ".." / "source" / "shipment.xlsx"
    result = Sandbox(dotted, workspace).run("print(1)")
    assert "path contains .." in result["error"]

    comma = tmp_path / "a,b.xlsx"
    comma.write_bytes(source.read_bytes())
    result = Sandbox(comma, workspace).run("print(1)")
    assert "mount delimiter" in result["error"]

    missing = tmp_path / "missing-work"
    result = Sandbox(source, missing).run("print(1)")
    assert "not a directory" in result["error"]
    assert not missing.exists()

    result = Sandbox(workspace, workspace).run("print(1)")
    assert "not a regular file" in result["error"]
    assert calls == []


def test_missing_docker_does_not_execute_on_the_host(tmp_path, monkeypatch):
    source, workspace = _shipment(tmp_path)
    marker = tmp_path / "host-executed"
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
    calls, removed = _patch_docker(monkeypatch, missing=True)
    code = f"open({str(marker)!r}, 'w').write({SECRET!r})"
    result = Sandbox(source, workspace).run(code)
    assert result == {
        "ok": False,
        "output": "",
        "error": "sandbox unavailable: docker not found",
    }
    assert not marker.exists()
    assert calls and calls[0][0][0] == "docker"
    assert calls[0][1].get("shell", False) is not True
    assert code not in calls[0][0]
    assert SECRET not in "\n".join(calls[0][0])
    assert removed == []


def test_code_is_stdin_and_success_cleans_up(tmp_path, monkeypatch):
    source, workspace = _shipment(tmp_path)
    proc = _Proc(stdout=b"55.90\n")
    calls, removed = _patch_docker(monkeypatch, proc)
    code = "print('55.90')"
    result = Sandbox(source, workspace).run(code)
    assert result == {"ok": True, "output": "55.90\n", "error": ""}
    assert bytes(proc.stdin.data) == code.encode()
    assert calls[0][0][-5:] == ["python", "-I", "-B", "-u", "-"]
    assert "--interactive" in calls[0][0]
    assert removed and removed[0].startswith("cater-agent-v2-")


def test_timeout_output_cap_and_mutation(tmp_path, monkeypatch):
    source, workspace = _shipment(tmp_path)
    hold = threading.Event()
    killed = []

    def kill(proc):
        killed.append(proc)
        hold.set()

    monkeypatch.setattr(sandbox, "_kill_process", kill)
    monkeypatch.setattr(sandbox, "TIMEOUT_SECONDS", 0.2)
    calls, removed = _patch_docker(monkeypatch, _Proc(hold=hold))
    result = Sandbox(source, workspace).run("import time; time.sleep(30)")
    assert result["ok"] is False
    assert result["error"].startswith("timeout after 0.2s; container ")
    assert result["error"].endswith(" force-removed")
    assert killed and removed

    monkeypatch.setattr(sandbox, "OUTPUT_LIMIT_BYTES", 8)
    capped, _removed = _patch_docker(monkeypatch, _Proc(stdout=b"abcdefghijk"))
    result = Sandbox(source, workspace).run("print('x')")
    assert result["ok"] is False
    assert result["output"] == "abcdefgh"
    assert "output exceeded 8 bytes" in result["error"]
    assert capped

    original = source.read_bytes()

    def tamper(command, **kwargs):
        source.write_bytes(original + b"tamper")
        calls.append((command, kwargs))
        return _Proc(stdout=b"done\n")

    calls = []
    monkeypatch.setattr(sandbox.subprocess, "Popen", tamper)
    result = Sandbox(source, workspace).run("print(1)")
    assert result["ok"] is False
    assert result["error"] == "source mutated"
    source.write_bytes(original)

    candidate = tmp_path / "result.json"
    candidate.write_text('{"ok":true}', encoding="utf-8")

    def tamper_candidate(command, **kwargs):
        candidate.write_text('{"ok":false}', encoding="utf-8")
        return _Proc()

    monkeypatch.setattr(sandbox.subprocess, "Popen", tamper_candidate)
    result = Sandbox(source, workspace, candidate).run("print(1)")
    assert result["error"] == "candidate mutated"

    monkeypatch.setattr(sandbox, "_remove_container", lambda name: "docker rm timed out")
    monkeypatch.setattr(sandbox, "TIMEOUT_SECONDS", 0.2)
    hold.clear()
    monkeypatch.setattr(sandbox.subprocess, "Popen", lambda *args, **kwargs: _Proc(hold=hold))
    result = Sandbox(source, workspace).run("import time; time.sleep(30)")
    assert result["ok"] is False
    assert "cleanup failed: docker rm timed out" in result["error"]
    assert "force-removed" not in result["error"]


@pytest.mark.parametrize("contains_symlink", [False, True])
def test_host_role_directory_is_not_mounted(
    tmp_path, monkeypatch, portable_symlink, contains_symlink,
):
    source, workspace = _shipment(tmp_path)
    marker = workspace / "generator-private.txt"
    marker.write_text("GENERATOR-PRIVATE-MARKER", encoding="utf-8")
    if contains_symlink:
        portable_symlink(workspace / "escape", source)
    calls, _removed = _patch_docker(monkeypatch, missing=True)
    result = Sandbox(source, workspace).run("print(1)")
    assert result["error"] == "sandbox unavailable: docker not found"
    joined = "\n".join(calls[0][0])
    assert workspace.as_posix() not in joined
    assert str(marker) not in joined
    assert marker.read_text(encoding="utf-8") == "GENERATOR-PRIVATE-MARKER"
    if contains_symlink:
        assert (workspace / "escape").is_symlink()


def test_code_limit_type_and_root_user(tmp_path, monkeypatch):
    source, workspace = _shipment(tmp_path)
    monkeypatch.setattr(sandbox, "CODE_LIMIT_BYTES", 4)
    result = Sandbox(source, workspace).run("print(1)")
    assert result["error"] == "code exceeds limit"
    result = Sandbox(source, workspace).run(123)  # type: ignore[arg-type]
    assert result["error"] == "code must be a string"
    if os.name != "nt":
        # Windows always runs containers as 65534:65534 and has no os.getuid.
        monkeypatch.setattr(sandbox.os, "getuid", lambda: 0)
        with pytest.raises(SandboxError, match="root"):
            Sandbox(source, workspace).docker_run_command("cater-agent-v2-root")


def test_sha256_reads_entire_openpyxl_workbook(tmp_path):
    source, _workspace = _shipment(tmp_path)
    before = sandbox._stamp(source)
    source.write_bytes(source.read_bytes() + b"tamper")
    assert sandbox._stamp(source) != before


def test_cleanup_treats_missing_container_as_removed(monkeypatch):
    def run(command, **kwargs):
        assert command[:3] == ["docker", "rm", "-f"]
        return subprocess.CompletedProcess(command, 1, b"", b"Error: No such container")

    monkeypatch.setattr(sandbox.subprocess, "run", run)
    assert sandbox._remove_container("cater-agent-v2-missing") is None


def _image_ready() -> bool:
    try:
        proc = subprocess.run(
            ["docker", "image", "inspect", IMAGE],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


@pytest.mark.skipif(not _image_ready(), reason="fixed image cater-agent-v2:p0 is not built")
def test_container_reads_synthetic_ticket_and_refuses_escape(tmp_path, monkeypatch):
    source, _host_role = _shipment(tmp_path)
    reviewer = tmp_path / "a" / "workspace" / "reviewer"
    reviewer.mkdir()
    private = tmp_path / "a" / "workspace" / "generator" / "private.txt"
    private.parent.mkdir()
    private.write_text("GENERATOR-PRIVATE-MARKER", encoding="utf-8")
    other = tmp_path / "b" / "source" / "shipment.xlsx"
    before = source.read_bytes()
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
    code = f"""
import os, socket
import openpyxl
book = openpyxl.load_workbook("/input/shipment.xlsx", data_only=True)
print("INVOICE", book["Dispatch"]["F5"].value)
print("DIRECT", "TEST-482")
try:
    open("/input/shipment.xlsx", "ab").write(b"x")
    print("WROTE")
except OSError as exc:
    print("RO", type(exc).__name__)
try:
    open({str(other)!r}, "rb").read(8)
    print("LEAK")
except OSError as exc:
    print("NEIGHBOR-DENIED", type(exc).__name__)
try:
    print("PRIVATE", open({str(private)!r}, encoding="utf-8").read())
except OSError as exc:
    print("PRIVATE-DENIED", type(exc).__name__)
print("KEY", os.environ.get("DEEPSEEK_API_KEY"))
print("UID", os.getuid())
sock = socket.socket()
sock.settimeout(2)
try:
    sock.connect(("203.0.113.1", 9))
    print("CONNECTED")
except OSError as exc:
    print("NONET", type(exc).__name__)
open("/work/note.txt", "w", encoding="utf-8").write("synthetic")
print("SCRATCH", open("/work/note.txt", encoding="utf-8").read())
import importlib.util, shutil
print("OPENPYXL", importlib.util.find_spec("openpyxl") is not None)
print("PIP", shutil.which("pip"))
"""
    result = Sandbox(source, reviewer).run(code)
    assert result["ok"] is True, result
    assert "INVOICE TEST-482" in result["output"]
    assert "DIRECT TEST-482" in result["output"]
    assert "WROTE" not in result["output"]
    assert "LEAK" not in result["output"]
    assert "GENERATOR-PRIVATE-MARKER" not in result["output"]
    assert "CONNECTED" not in result["output"]
    assert "RO " in result["output"]
    assert "NEIGHBOR-DENIED" in result["output"]
    assert "PRIVATE-DENIED" in result["output"]
    assert "NONET" in result["output"]
    assert "SCRATCH synthetic" in result["output"]
    assert "KEY None" in result["output"]
    assert "UID 0" not in result["output"]
    assert "OPENPYXL True" in result["output"]
    assert "PIP None" in result["output"]
    assert source.read_bytes() == before
    assert private.read_text(encoding="utf-8") == "GENERATOR-PRIVATE-MARKER"
    assert not (reviewer / "note.txt").exists()


@pytest.mark.skipif(not _image_ready(), reason="fixed image cater-agent-v2:p0 is not built")
def test_candidate_is_absent_until_supplied_and_then_read_only(tmp_path):
    source, workspace = _shipment(tmp_path)
    blind = Sandbox(source, workspace).run(
        "import os; print(os.path.exists('/candidate/result.json'))")
    assert blind["ok"] is True, blind
    assert "False" in blind["output"]

    candidate = tmp_path / "result.json"
    payload = '{"invoice":"TEST-482","total_usd":"56.90"}\n'
    candidate.write_text(payload, encoding="utf-8")
    compared = Sandbox(source, workspace, candidate).run(
        """
data = open("/candidate/result.json", encoding="utf-8").read()
print(data.strip())
try:
    open("/candidate/result.json", "a", encoding="utf-8").write("x")
    print("WROTE")
except OSError as exc:
    print("RO", type(exc).__name__)
""")
    assert compared["ok"] is True, compared
    assert "56.90" in compared["output"]
    assert "WROTE" not in compared["output"]
    assert "RO " in compared["output"]
    assert candidate.read_text(encoding="utf-8") == payload


@pytest.mark.skipif(not _image_ready(), reason="fixed image cater-agent-v2:p0 is not built")
def test_timeout_removes_container_and_next_run_works(tmp_path, monkeypatch):
    source, workspace = _shipment(tmp_path)
    monkeypatch.setattr(sandbox, "TIMEOUT_SECONDS", 8)
    result = Sandbox(source, workspace).run("import time\ntime.sleep(120)\n")
    assert result["ok"] is False
    assert "timeout after 8s" in result["error"]
    assert "force-removed" in result["error"]
    name = result["error"].split("container ", 1)[1].split(" ", 1)[0]
    listed = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"name=^{name}$"],
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert listed.stdout.strip() == ""
    monkeypatch.setattr(sandbox, "TIMEOUT_SECONDS", 30)
    follow = Sandbox(source, workspace).run("print('next-ok')\n")
    assert follow["ok"] is True, follow
    assert "next-ok" in follow["output"]
