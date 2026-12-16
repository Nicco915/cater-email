"""One-shot offline Docker sandbox for agent Python.

Each call starts ``cater-agent-v2:p0`` with no network, a read-only root,
and no host credentials. P0/P1 mounts the shipment workbook read-only at
``/input/shipment.xlsx``. P2 may instead, or additionally, mount a manifest
of read-only files at ``/input/<key>``. When a candidate is supplied it is
mounted at ``/candidate/result.json`` (read-only). ``/work`` is an isolated tmpfs of
fixed size, so agent writes are not stored on the host. The host role
directory is checked and then left unmounted. The container is removed when
the call ends. A timeout or output cap reports cleanup failure when removal
does not succeed. A missing Docker daemon or image returns an error and does
not execute the code on the host.

Build the fixed image once, from the repository root::

    docker build -t cater-agent-v2:p0 docker/agent-v2
"""

from __future__ import annotations

import hashlib
import os
import re
import signal
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

IMAGE = "cater-agent-v2:p0"
TIMEOUT_SECONDS = 30
MEMORY = "256m"
CPUS = "1"
PIDS_LIMIT = "64"
OUTPUT_LIMIT_BYTES = 1_048_576
CODE_LIMIT_BYTES = 256 * 1024
TMPFS_SIZE = "64m"
FILE_SIZE_LIMIT_BYTES = 32 * 1024 * 1024
CONTAINER_PREFIX = "cater-agent-v2-"
SOURCE_TARGET = "/input/shipment.xlsx"
CANDIDATE_TARGET = "/candidate/result.json"
WORK_TARGET = "/work"

# macOS ships these three as symlinks. Every other link is refused.
_SYSTEM_TOP_SYMLINKS = frozenset({"/tmp", "/var", "/etc"})
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
_MOUNT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9_.-]")
_UNAVAILABLE_TEXT = (
    "cannot connect to the docker daemon",
    "unable to find image",
    "pull access denied",
    "error response from daemon",
    "no such image",
    "executable file not found",
    "permission denied while trying to connect",
)


class SandboxError(ValueError):
    """The host refused to start a container."""


def _is_safe_mount_key(key: object) -> bool:
    """A mount key is one filename: no slash, dot-dot, comma, or space."""
    if not isinstance(key, str) or _MOUNT_KEY_RE.fullmatch(key) is None:
        return False
    return ".." not in key


def _safe_mount_key(key: object) -> str:
    if not _is_safe_mount_key(key):
        raise SandboxError("mount key is not safe")
    return str(key)


def sandbox_mount_map(manifest: Sequence[Mapping[str, Any]]) -> dict[str, Path]:
    """Map a non-empty source manifest to ``/input`` filenames.

    Each key is ``{file_id}_{safe_filename}``. Characters outside
    ``[A-Za-z0-9_.-]`` in the filename become ``_``. ``file_id`` must already
    be a safe mount key. Duplicate keys are refused.
    """
    if isinstance(manifest, (str, bytes)) or not isinstance(manifest, Sequence):
        raise SandboxError("manifest is invalid")
    if len(manifest) == 0:
        raise SandboxError("manifest is empty")
    mounted: dict[str, Path] = {}
    for entry in manifest:
        if not isinstance(entry, Mapping) or "file_id" not in entry or "path" not in entry:
            raise SandboxError("manifest entry requires file_id and path")
        file_id = entry["file_id"]
        raw_path = entry["path"]
        if not isinstance(file_id, str) or not _is_safe_mount_key(file_id):
            raise SandboxError("file_id is not safe")
        if isinstance(raw_path, bool) or not isinstance(raw_path, (str, Path)):
            raise SandboxError("manifest entry requires file_id and path")
        if isinstance(raw_path, str) and not raw_path.strip():
            raise SandboxError("manifest entry requires file_id and path")
        filename = entry.get("filename")
        if filename is None:
            filename = Path(str(raw_path)).name
        if not isinstance(filename, str) or not filename.strip():
            raise SandboxError("filename is not safe")
        safe_name = _UNSAFE_FILENAME.sub("_", filename)
        if not safe_name:
            raise SandboxError("filename is not safe")
        key = _safe_mount_key(f"{file_id}_{safe_name}")
        if key in mounted:
            raise SandboxError("duplicate mount key")
        mounted[key] = Path(raw_path)
    return mounted


class _Bound(Exception):
    def __init__(self, output: bytes, error: bytes):
        self.output = output
        self.error = error


class _TimedOut(_Bound):
    pass


class _Capped(_Bound):
    pass


def hierarchy_symlink(path: Path) -> str | None:
    """Return the first symlink component, or ``..`` if the path has one.

    ``os.path.abspath`` folds ``..`` before the walk and hides a link the
    kernel would follow. Components are checked as given. Only the macOS
    top-level symlinks ``/tmp``, ``/var`` and ``/etc`` are exempt.
    """
    raw = Path(str(path))
    if ".." in raw.parts:
        return ".."
    if raw.is_absolute():
        current = Path(raw.anchor or "/")
        parts = raw.parts[1:]
    else:
        cwd = Path(os.getcwd())
        if ".." in cwd.parts:
            return ".."
        current = Path(cwd.anchor or "/")
        for part in cwd.parts[1:]:
            current = current / part
            if str(current) in _SYSTEM_TOP_SYMLINKS:
                continue
            if os.path.islink(current):
                return str(current)
        parts = raw.parts
    for part in parts:
        current = current / part
        if str(current) in _SYSTEM_TOP_SYMLINKS:
            continue
        if os.path.islink(current) or _is_reparse_point(current):
            return str(current)
    return None


def assert_existing_dir(path: Path) -> Path:
    """Return the absolute directory, refusing links and missing paths."""
    absolute = _absolute(path)
    link = hierarchy_symlink(absolute)
    if link is not None:
        raise SandboxError(f"symlink refused: {link}")
    if not os.path.isdir(absolute) or os.path.islink(absolute):
        raise SandboxError(f"not a directory: {absolute}")
    return absolute


def ensure_real_dir(path: Path) -> Path:
    """Create a directory chain that never follows a symlink."""
    absolute = _absolute(path)
    if ".." in absolute.parts:
        raise SandboxError("path contains ..")
    current = Path(absolute.anchor or "/")
    for part in absolute.parts[1:]:
        current = current / part
        if str(current) in _SYSTEM_TOP_SYMLINKS:
            continue
        if os.path.islink(current) or _is_reparse_point(current):
            raise SandboxError(f"symlink refused: {current}")
        if current.exists():
            if not os.path.isdir(current):
                raise SandboxError(f"not a directory: {current}")
            continue
        os.mkdir(current, 0o700)
        if os.path.islink(current) or _is_reparse_point(current):
            raise SandboxError(f"symlink refused: {current}")
    return absolute


class Sandbox:
    """Run one Python program against a shipment workspace.

    P0/P1 passes one ``source`` workbook and leaves ``sources`` unset. P2
    passes ``sources`` (and may leave ``source`` unset) to mount every
    manifest file read-only under ``/input``.
    """

    def __init__(
        self,
        source: Path | None,
        workspace: Path,
        candidate: Path | None = None,
        *,
        sources: Mapping[str, Path | str] | None = None,
    ) -> None:
        self.source = None if source is None else Path(source)
        self.workspace = Path(workspace)
        self.candidate = None if candidate is None else Path(candidate)
        if sources is None:
            self.sources: dict[str, Path] | None = None
        else:
            if not isinstance(sources, Mapping):
                raise SandboxError("sources must be a mapping")
            self.sources = {key: Path(value) for key, value in sources.items()}
        self._extra: dict[str, Path] = {}

    def docker_run_command(self, name: str) -> list[str]:
        """Argv for the one-shot container. Raises ``SandboxError`` if refused."""
        self._validate()
        return self._command(name)

    def run(self, code: str) -> dict[str, object]:
        """Execute ``code`` in the fixed image. Always returns ok/output/error."""
        if not isinstance(code, str):
            return _result(False, "", "code must be a string")
        try:
            payload = code.encode("utf-8")
        except UnicodeError as exc:
            return _result(False, "", f"code is not utf-8: {exc}")
        if len(payload) > CODE_LIMIT_BYTES:
            return _result(False, "", "code exceeds limit")
        name = CONTAINER_PREFIX + uuid.uuid4().hex
        try:
            self._validate()
            command = self._command(name)
            before = self._stamps()
        except SandboxError as exc:
            return _result(False, "", str(exc))
        try:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except FileNotFoundError:
            return _result(False, "", "sandbox unavailable: docker not found")
        except OSError as exc:
            return _result(False, "", f"sandbox unavailable: {exc}")
        status = "done"
        out_b = b""
        err_b = b""
        try:
            out_b, err_b = _exchange(proc, payload)
        except _TimedOut as exc:
            status = "timeout"
            out_b, err_b = exc.output, exc.error
        except _Capped as exc:
            status = "capped"
            out_b, err_b = exc.output, exc.error
        finally:
            _reap(proc)
            _close_pipes(proc)
            cleanup_error = _remove_container(name)
        output = out_b.decode("utf-8", "replace")
        error = err_b.decode("utf-8", "replace")
        if status == "timeout":
            return _result(False, output, _limit_message(
                f"timeout after {TIMEOUT_SECONDS}s", name, cleanup_error))
        if status == "capped":
            return _result(False, output, _limit_message(
                f"output exceeded {OUTPUT_LIMIT_BYTES} bytes", name, cleanup_error))
        if cleanup_error:
            return _result(False, output, f"sandbox cleanup failed: {cleanup_error}")
        try:
            post = self._postcheck(before)
        except SandboxError as exc:
            return _result(False, output, str(exc))
        if post:
            return _result(False, output, post)
        if proc.returncode != 0:
            if _unavailable(proc.returncode, error):
                detail = error.strip() or f"exit {proc.returncode}"
                return _result(False, output, f"sandbox unavailable: {detail}")
            return _result(False, output, error.strip() or f"exit {proc.returncode}")
        return _result(True, output, "")

    def _validate(self) -> None:
        if self.sources is None:
            if self.source is None:
                raise SandboxError("source is required")
            self._validate_single()
            return
        self._validate_multi()

    def _validate_single(self) -> None:
        if self.source is None:
            raise SandboxError("source is required")
        source = _regular_file(self.source, "source")
        workspace = assert_existing_dir(self.workspace)
        candidate = None
        if self.candidate is not None:
            candidate = _regular_file(self.candidate, "candidate")
        if _inside(source, workspace):
            raise SandboxError("source is inside workspace")
        if candidate is not None and _inside(candidate, workspace):
            raise SandboxError("candidate is inside workspace")
        if candidate is not None and _same_file(source, candidate):
            raise SandboxError("source and candidate are the same file")
        for path in (source, candidate):
            if path is not None and "," in path.as_posix():
                raise SandboxError("path contains a mount delimiter")
        self._source = source
        self._workspace = workspace
        self._candidate = candidate
        self._extra = {}

    def _validate_multi(self) -> None:
        source = None
        if self.source is not None:
            source = _regular_file(self.source, "source")
        extra: dict[str, Path] = {}
        assert self.sources is not None
        for key, raw in self.sources.items():
            safe = _safe_mount_key(key)
            extra[safe] = _regular_file(raw, "source")
        if source is not None and "shipment.xlsx" in extra:
            raise SandboxError("duplicate mount target: shipment.xlsx")
        if source is None and not extra:
            raise SandboxError("source is required")
        workspace = assert_existing_dir(self.workspace)
        candidate = None
        if self.candidate is not None:
            candidate = _regular_file(self.candidate, "candidate")
        mounted = [path for path in (source, *extra.values()) if path is not None]
        for path in mounted:
            if _inside(path, workspace):
                raise SandboxError("source is inside workspace")
        if candidate is not None and _inside(candidate, workspace):
            raise SandboxError("candidate is inside workspace")
        if candidate is not None:
            for path in mounted:
                if _same_file(path, candidate):
                    raise SandboxError("source and candidate are the same file")
        for path in (*mounted, candidate):
            if path is not None and "," in path.as_posix():
                raise SandboxError("path contains a mount delimiter")
        self._source = source
        self._workspace = workspace
        self._candidate = candidate
        self._extra = extra

    def _command(self, name: str) -> list[str]:
        if not _NAME_RE.fullmatch(name):
            raise SandboxError("container name is not safe")
        command = [
            "docker", "run", "--interactive", "--rm", "--init", "--name", name,
            "--pull", "never",
            "--network", "none",
            "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true",
            "--pids-limit", PIDS_LIMIT,
            "--memory", MEMORY,
            "--memory-swap", MEMORY,
            "--cpus", CPUS,
            "--ulimit", f"nproc={PIDS_LIMIT}:{PIDS_LIMIT}",
            "--ulimit", "nofile=128:128",
            "--ulimit", f"fsize={FILE_SIZE_LIMIT_BYTES}:{FILE_SIZE_LIMIT_BYTES}",
            "--ipc", "private",
            "--user", _container_user(),
            "--tmpfs", _tmpfs("/tmp"),
            "--tmpfs", _tmpfs(WORK_TARGET),
        ]
        mounts: list[tuple[str, Path, str]] = []
        if self._source is not None:
            mounts.append(("shipment.xlsx", self._source, SOURCE_TARGET))
        for key, path in self._extra.items():
            mounts.append((key, path, f"/input/{key}"))
        for _key, path, target in sorted(mounts, key=lambda item: item[0]):
            command.extend(["--mount", _mount(path, target, readonly=True)])
        if self._candidate is not None:
            command.extend([
                "--mount",
                _mount(self._candidate, CANDIDATE_TARGET, readonly=True),
            ])
        command.extend([
            "--workdir", WORK_TARGET,
            "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-e", "PYTHONUNBUFFERED=1",
            "-e", "PYTHONIOENCODING=utf-8",
            "-e", "HOME=/tmp",
            "-e", "LANG=C.UTF-8",
            IMAGE,
            "python", "-I", "-B", "-u", "-",
        ])
        return command

    def _stamps(self) -> dict[str, tuple]:
        stamps: dict[str, tuple] = {}
        if self._source is not None:
            stamps["source"] = _stamp(self._source)
        for key in sorted(self._extra):
            stamps[f"source:{key}"] = _stamp(self._extra[key])
        if self._candidate is not None:
            stamps["candidate"] = _stamp(self._candidate)
        return stamps

    def _postcheck(self, before: dict[str, tuple]) -> str:
        self._validate()
        after = self._stamps()
        if "source" in before and after.get("source") != before["source"]:
            return "source mutated"
        for key, stamp in before.items():
            if key.startswith("source:") and after.get(key) != stamp:
                return "source mutated"
        if "candidate" in before and after.get("candidate") != before["candidate"]:
            return "candidate mutated"
        return ""


def _result(ok: bool, output: str, error: str) -> dict[str, object]:
    return {"ok": ok, "output": output, "error": error}


def _limit_message(reason: str, name: str, cleanup_error: str | None) -> str:
    if cleanup_error:
        return f"{reason}; container {name} cleanup failed: {cleanup_error}"
    return f"{reason}; container {name} force-removed"


def _tmpfs(target: str) -> str:
    return f"{target}:rw,nosuid,nodev,noexec,size={TMPFS_SIZE},mode=1777"


def _absolute(path: Path) -> Path:
    raw = Path(str(path))
    if ".." in raw.parts:
        raise SandboxError("path contains ..")
    if raw.is_absolute():
        return raw
    return Path(os.getcwd()) / raw


def _regular_file(path: Path, label: str) -> Path:
    absolute = _absolute(path)
    link = hierarchy_symlink(absolute)
    if link is not None:
        raise SandboxError(f"symlink refused: {link}")
    if os.path.islink(absolute) or _is_reparse_point(absolute):
        raise SandboxError(f"symlink refused: {absolute}")
    try:
        st = os.lstat(absolute)
    except OSError as exc:
        raise SandboxError(f"{label} is not a regular file: {exc}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise SandboxError(f"{label} is not a regular file")
    return absolute


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return child != parent


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.samestat(os.lstat(left), os.lstat(right))
    except OSError:
        return str(left) == str(right)


def _mount(source: Path, target: str, *, readonly: bool) -> str:
    text = source.as_posix()
    if any(char in text for char in ",\n\r"):
        raise SandboxError("path contains a mount delimiter")
    spec = f"type=bind,source={text},target={target},bind-propagation=rprivate"
    if readonly:
        spec += ",readonly"
    return spec


def _container_user() -> str:
    if os.name == "nt":
        return "65534:65534"
    uid = os.getuid()
    gid = os.getgid()
    if uid == 0 or gid == 0:
        raise SandboxError("refusing to run sandbox as root")
    return f"{uid}:{gid}"


def _is_reparse_point(path: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    attributes = getattr(st, "st_file_attributes", 0)
    return bool(attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT


def _stamp(path: Path) -> tuple:
    st = os.lstat(path)
    return (st.st_dev, st.st_ino, _sha256(path))


def _sha256(path: Path) -> str:
    flags = os.O_RDONLY
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if nofollow:
        flags |= nofollow
    fd = os.open(path, flags)
    # Buffered reads handle short raw os.read results on Windows
    # (Python 3.13.0 can otherwise report premature EOF on xlsx files).
    with os.fdopen(fd, "rb") as stream:
        digest = hashlib.sha256()
        while True:
            chunk = stream.read(1 << 16)
            if not chunk:
                break
            digest.update(chunk)
        return digest.hexdigest()


def _exchange(proc: subprocess.Popen, payload: bytes) -> tuple[bytes, bytes]:
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    state = {"out": False, "err": False}

    def drain(pipe, chunks: list[bytes], key: str) -> None:
        total = 0
        while total < OUTPUT_LIMIT_BYTES:
            chunk = pipe.read(min(65536, OUTPUT_LIMIT_BYTES - total))
            if not chunk:
                return
            chunks.append(chunk)
            total += len(chunk)
        extra = pipe.read(1)
        if extra:
            state[key] = True

    def send() -> None:
        try:
            proc.stdin.write(payload)
            proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass

    threads = [
        threading.Thread(target=drain, args=(proc.stdout, out_chunks, "out"), daemon=True),
        threading.Thread(target=drain, args=(proc.stderr, err_chunks, "err"), daemon=True),
        threading.Thread(target=send, daemon=True),
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while any(thread.is_alive() for thread in threads):
        if state["out"] or state["err"]:
            _kill_process(proc)
            _join(threads)
            raise _Capped(b"".join(out_chunks), b"".join(err_chunks))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _kill_process(proc)
            _join(threads)
            raise _TimedOut(b"".join(out_chunks), b"".join(err_chunks))
        threads[0].join(min(0.1, remaining))
    if state["out"] or state["err"]:
        _kill_process(proc)
        raise _Capped(b"".join(out_chunks), b"".join(err_chunks))
    remaining = deadline - time.monotonic()
    try:
        proc.wait(timeout=max(0.1, remaining))
    except subprocess.TimeoutExpired as exc:
        _kill_process(proc)
        raise _TimedOut(b"".join(out_chunks), b"".join(err_chunks)) from exc
    return b"".join(out_chunks), b"".join(err_chunks)


def _join(threads: list[threading.Thread]) -> None:
    for thread in threads:
        thread.join(2)


def _reap(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    _kill_process(proc)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _close_pipes(proc: subprocess.Popen) -> None:
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is None:
            continue
        try:
            pipe.close()
        except (OSError, ValueError, AttributeError):
            pass


def _kill_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    # Fake processes used by tests, and a pid we do not own, must not be signalled.
    pid = getattr(proc, "pid", None)
    if not isinstance(pid, int) or pid <= 1:
        return
    if os.name != "nt":
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            return
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _remove_container(name: str) -> str | None:
    try:
        proc = subprocess.run(
            ["docker", "rm", "-f", name],
            capture_output=True,
            timeout=15,
            check=False,
        )
    except FileNotFoundError:
        return "docker not found"
    except subprocess.TimeoutExpired:
        return "docker rm timed out"
    except OSError as exc:
        return str(exc)
    if proc.returncode == 0:
        return None
    detail = (proc.stderr or b"").decode("utf-8", "replace")
    if "No such container" in detail or "no such container" in detail.lower():
        return None
    return detail.strip() or f"docker rm exited {proc.returncode}"


def _unavailable(code: int | None, error: str) -> bool:
    if code == 125:
        return True
    text = error.lower()
    return any(needle in text for needle in _UNAVAILABLE_TEXT)
