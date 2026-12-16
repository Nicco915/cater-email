"""Approved skill lookup and the per-ticket candidate archive.

Approval boundary
-----------------
``search_skills`` reads Markdown only from the tree of one full Git commit.
The caller supplies that commit from trusted configuration (``repo`` plus
``revision``). The revision is a 40-character commit SHA, not a branch, tag,
or ``HEAD``. Rollback and disable are the same call with an older SHA: new
work no longer sees a skill that the pinned commit does not contain. This
module does not commit, push, change the pin, or record an approver. The
operator approves by reviewing and selecting a specific commit in trusted
configuration. A tree that contains a symlink, gitlink, or unreadable
skill fails closed for that pin. In-flight tickets are not paused here; the
workflow treats a changed pin as its own gate.

The read path is ``git cat-file`` / ``git ls-tree`` / ``git rev-parse``.
Those commands do not open the work tree, the index, or a ``candidates``
directory. Uncommitted edits, untracked files, and ticket archives are
invisible.

Candidate archive
-----------------
``submit_candidate`` writes one pending JSON document at
``<root>/<ticket_id>/candidates/skills/<id>/candidate.json``. The workflow's
frozen declaration file ``candidates/submission.json`` is a different object
and is never created or overwritten here. The archive is ticket-local:
identifiers cannot address another ticket, and symlink directories are
refused. Delivery does not delete or publish a candidate. There is no
approve or delete function. Pending text stays out of ``search_skills``
until an operator copies the sanitized Markdown into the approved skill
tree and commits it.

Interface
---------
``search_skills(repo, revision, role, query="") -> list[dict]``
    ``role`` is ``generator`` or ``reviewer``. Each item has exactly
    ``name``, ``summary``, ``content``, and ``revision``. A blank query
    returns every skill for that role. Other queries keep a skill only when
    every whitespace-separated token appears in its name, summary, tags, or
    body. ``revision`` on each item is the pinned commit SHA.

``submit_candidate(root, ticket_id, payload) -> dict``
    Closed payload keys: ``name``, ``summary``, ``content``, ``purpose``,
    ``boundary``, ``dependencies``, ``sample``, ``tests``. Extra keys are
    refused. Absolute paths, contact addresses, secrets, session records,
    and source-file names are refused. The return value is a pending record
    and does not include a Git revision.

``list_candidates`` and ``read_candidate`` read only that ticket's archive.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from .sandbox import hierarchy_symlink

_ROLES = frozenset({"generator", "reviewer"})
_SKILL_PREFIX = "src/cater/agent_v2/skills"
_SKILL_PATH = re.compile(
    r"^src/cater/agent_v2/skills/([A-Za-z0-9][A-Za-z0-9-]{0,40})/SKILL\.md$"
)
_SHA = re.compile(r"^[0-9a-f]{40}$")
_TICKET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
_CANDIDATE_ID = re.compile(r"^[0-9a-f]{64}$")
_DEPENDENCY = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,40}$")
_FRONTMATTER_KEYS = frozenset({"name", "summary", "roles", "tags"})
_LIST_KEYS = frozenset({"roles", "tags"})
_PAYLOAD_KEYS = (
    "name", "summary", "content", "purpose", "boundary",
    "dependencies", "sample", "tests",
)
_SCALAR_LIMITS = {
    "name": 80,
    "summary": 240,
    "purpose": 2000,
    "boundary": 2000,
    "sample": 4000,
    "tests": 4000,
}
_MAX_CONTENT = 20_000
_MAX_DEPENDENCIES = 16
_MAX_SKILL_BYTES = 64 * 1024
_MAX_QUERY = 500
_ARCHIVE_DIR = "skills"
_FILE_NAME = "candidate.json"

_ABS_PATH = re.compile(
    r"(?:^|[\s\"'`=(])~?/+[^/\s\"'`]+"
    r"|(?:^|[\s\"'`=(])[A-Za-z]:[\\/]"
    r"|\\\\[A-Za-z0-9_.$-]+\\"
    r"|(?:^|[\s\"'`=(])\.\./"
    r"|\.\.\\"
)
_EMAIL = re.compile(r"(?i)(?<![\w.+-])[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}(?![\w.-])")
_CONTACT = re.compile(r"(?i)联系人\s*[:：]|contact\s*[:=]")
_SECRET = re.compile(
    r"(?i)(?:api[_-]?key|secret|password|passwd|token|authorization|bearer)"
    r"\s*[:=]\s*\S+"
    r"|sk-[A-Za-z0-9]{8,}"
    r"|BEGIN [A-Z ]*PRIVATE KEY"
    r"|DEEPSEEK_API_KEY"
    r"|[a-z][a-z0-9+.-]*://[^\s/]*:[^\s/]*@"
)
_SESSION = re.compile(
    r"(?i)conversation\.json|agent-state\.json|session_id"
)
_SOURCE_FILE = re.compile(
    r"(?i)(?:^|[\s\"'`\\/])[^\\/\s\"'`]+\.(?:xlsx|xls|xlsm|xlsb|eml|msg|pdf)"
    r"(?=$|[\s\"'`])"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class KnowledgeError(ValueError):
    """The host refused a skill read or a candidate write."""


def search_skills(repo, revision, role, query=""):
    """Return approved skills for ``role`` from the pinned commit only.

    ``revision`` must be the full lowercase commit SHA named by trusted
    configuration. The work tree and ticket candidates are not opened.
    """
    if role not in _ROLES:
        raise KnowledgeError("role must be generator or reviewer")
    if not isinstance(query, str) or len(query) > _MAX_QUERY or _CONTROL.search(query):
        raise KnowledgeError("query is invalid")
    root = _git_repo(repo)
    sha = _commit_sha(root, revision)
    skills = []
    seen = set()
    for path in _skill_paths(root, sha):
        parsed = _parse_skill(_blob_text(root, sha, path), path)
        if parsed["name"] in seen:
            raise KnowledgeError("duplicate skill name")
        seen.add(parsed["name"])
        if role not in parsed["roles"]:
            continue
        if not _matches(parsed, query):
            continue
        skills.append({
            "name": parsed["name"],
            "summary": parsed["summary"],
            "content": parsed["content"],
            "revision": sha,
        })
    skills.sort(key=lambda item: item["name"])
    return skills


def submit_candidate(root, ticket_id, payload):
    """Archive one pending skill candidate inside ``ticket_id`` only.

    Does not commit, approve, or make the text searchable. Repeating the
    same payload returns the existing pending record.
    """
    fields = _payload(payload)
    canonical = json.dumps(
        fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    candidate_id = hashlib.sha256(canonical).hexdigest()
    archive = _archive_dir(root, ticket_id, create=True)
    directory = archive / candidate_id
    document = directory / _FILE_NAME
    record = {"id": candidate_id, "status": "pending", "ticket_id": ticket_id, **fields}
    _refuse_link(directory)
    if document.exists() or document.is_symlink():
        existing = _load_record(document, ticket_id, candidate_id)
        if existing["fields"] != fields:
            raise KnowledgeError("candidate archive is invalid")
        return _public_record(existing["record"])
    _mkdir(directory)
    _contained(Path(root), directory)
    raw = json.dumps(
        record, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8") + b"\n"
    _write_new(document, raw)
    return _public_record(record)


def list_candidates(root, ticket_id):
    """Return pending metadata for one ticket, sorted by candidate id."""
    archive = _archive_dir(root, ticket_id, create=False)
    if archive is None:
        return []
    found = []
    for entry in archive.iterdir():
        if entry.name.startswith("."):
            continue
        if _CANDIDATE_ID.fullmatch(entry.name) is None:
            if entry.is_symlink():
                raise KnowledgeError("symlink refused")
            continue
        _refuse_link(entry)
        if not entry.is_dir():
            raise KnowledgeError("candidate archive is invalid")
        document = entry / _FILE_NAME
        if not document.exists() and not document.is_symlink():
            continue
        loaded = _load_record(document, ticket_id, entry.name)
        found.append(_public_record(loaded["record"]))
    found.sort(key=lambda item: item["id"])
    return found


def read_candidate(root, ticket_id, candidate_id):
    """Return one pending candidate stored under ``ticket_id``."""
    if not isinstance(candidate_id, str) or _CANDIDATE_ID.fullmatch(candidate_id) is None:
        raise KnowledgeError("candidate not found")
    archive = _archive_dir(root, ticket_id, create=False)
    if archive is None:
        raise KnowledgeError("candidate not found")
    directory = archive / candidate_id
    if not directory.exists():
        raise KnowledgeError("candidate not found")
    _refuse_link(directory)
    if not directory.is_dir():
        raise KnowledgeError("candidate archive is invalid")
    loaded = _load_record(directory / _FILE_NAME, ticket_id, candidate_id)
    return dict(loaded["record"])


def _matches(parsed, query):
    needles = query.split()
    if not needles:
        return True
    haystack = "\n".join((
        parsed["name"], parsed["summary"], *parsed["tags"], parsed["content"],
    )).casefold()
    return all(needle.casefold() in haystack for needle in needles)


def _git_repo(repo):
    if not isinstance(repo, (str, Path)):
        raise KnowledgeError("repo must be a path")
    path = Path(repo)
    if ".." in path.parts:
        raise KnowledgeError("repo path contains ..")
    absolute = path if path.is_absolute() else path.absolute()
    _refuse_link(absolute)
    if not absolute.is_dir():
        raise KnowledgeError("repo is not a directory")
    return absolute


def _commit_sha(repo, revision):
    if not isinstance(revision, str) or _SHA.fullmatch(revision) is None:
        raise KnowledgeError("revision must be a full commit sha")
    output = _git(repo, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}")
    sha = output.decode("ascii").strip()
    if sha != revision:
        raise KnowledgeError("revision must be a full commit sha")
    return sha


def _skill_paths(repo, sha):
    raw = _git(repo, "ls-tree", "-r", "-z", "--full-tree", sha, "--", _SKILL_PREFIX)
    paths = []
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        meta, separator, path_bytes = entry.partition(b"\t")
        if not separator:
            raise KnowledgeError("git tree entry is malformed")
        parts = meta.split(b" ")
        if len(parts) != 3:
            raise KnowledgeError("git tree entry is malformed")
        mode, kind, _oid = parts
        try:
            path = path_bytes.decode("utf-8")
        except UnicodeError as exc:
            raise KnowledgeError("skill path is not utf-8") from exc
        if kind != b"blob" or mode not in {b"100644", b"100755"}:
            raise KnowledgeError("refused non-file skill entry")
        if _SKILL_PATH.fullmatch(path):
            paths.append(path)
    paths.sort()
    return paths


def _blob_text(repo, sha, path):
    blob = _git(repo, "cat-file", "-p", f"{sha}:{path}")
    if len(blob) > _MAX_SKILL_BYTES:
        raise KnowledgeError("skill exceeds size limit")
    try:
        return blob.decode("utf-8")
    except UnicodeError as exc:
        raise KnowledgeError("skill is not utf-8") from exc


def _parse_skill(text, path):
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if "\0" in text:
        raise KnowledgeError("skill contains NUL")
    if not text.startswith("---\n"):
        raise KnowledgeError(f"missing frontmatter: {path}")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise KnowledgeError(f"unclosed frontmatter: {path}")
    fields = _frontmatter(text[4:end])
    content = text[end + 5:].strip()
    if not content:
        raise KnowledgeError("skill body is empty")
    name = _skill_line(fields.get("name"), 80, "skill name")
    summary = _skill_line(fields.get("summary"), 240, "skill summary")
    roles = fields.get("roles")
    if not isinstance(roles, list) or not roles:
        raise KnowledgeError("skill roles are empty")
    if len(roles) != len(set(roles)) or any(role not in _ROLES for role in roles):
        raise KnowledgeError("skill role is invalid")
    tags = fields.get("tags", [])
    if any(not isinstance(tag, str) or tag != tag.strip() or not tag for tag in tags):
        raise KnowledgeError("skill tag is invalid")
    if len(tags) != len(set(tags)):
        raise KnowledgeError("skill tags are duplicated")
    return {
        "name": name,
        "summary": summary,
        "content": content,
        "roles": tuple(roles),
        "tags": tuple(tags),
    }


def _skill_line(value, limit, label):
    if not isinstance(value, str) or value != value.strip() or not value or len(value) > limit:
        raise KnowledgeError(f"{label} is invalid")
    if any(char in value for char in "/\\\n\r"):
        raise KnowledgeError(f"{label} is invalid")
    return value


def _frontmatter(header):
    if "\t" in header or "---" in header:
        raise KnowledgeError("frontmatter is malformed")
    fields = {}
    lines = header.split("\n")
    index = 0
    while index < len(lines):
        line = lines[index]
        if line == "":
            index += 1
            continue
        if line[0] == " ":
            raise KnowledgeError("frontmatter is malformed")
        key, separator, raw_value = line.partition(":")
        if not separator or _FRONTMATTER_KEYS.isdisjoint({key}) or key in fields:
            raise KnowledgeError("frontmatter is malformed")
        value = raw_value.strip()
        index += 1
        if value == "":
            items = []
            while index < len(lines) and lines[index].startswith("  - "):
                item = lines[index][4:].strip()
                if not item:
                    raise KnowledgeError("frontmatter list item is empty")
                items.append(item)
                index += 1
            if key not in _LIST_KEYS:
                raise KnowledgeError("frontmatter is malformed")
            fields[key] = items
            continue
        if key in _LIST_KEYS:
            raise KnowledgeError("frontmatter is malformed")
        fields[key] = value
    if not {"name", "summary", "roles"} <= set(fields):
        raise KnowledgeError("frontmatter is incomplete")
    return fields


def _git(repo, *args):
    command = ["git", "--no-replace-objects", "-C", str(repo), *args]
    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            timeout=30,
            env=_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise KnowledgeError("git read failed") from exc
    if completed.returncode != 0:
        raise KnowledgeError("git read failed")
    return completed.stdout


def _git_env():
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    return env


def _payload(payload):
    if not isinstance(payload, dict) or set(payload) != set(_PAYLOAD_KEYS):
        raise KnowledgeError("candidate fields are not the closed set")
    fields = {}
    for key, limit in _SCALAR_LIMITS.items():
        fields[key] = _bounded_text(payload[key], limit, key, multiline=False)
    fields["content"] = _bounded_text(payload["content"], _MAX_CONTENT, "content", multiline=True)
    dependencies = payload["dependencies"]
    if type(dependencies) is not list or len(dependencies) > _MAX_DEPENDENCIES:
        raise KnowledgeError("dependency is invalid")
    clean = []
    for item in dependencies:
        if not isinstance(item, str) or _DEPENDENCY.fullmatch(item) is None:
            raise KnowledgeError("dependency is invalid")
        _scan(item)
        clean.append(item)
    if len(clean) != len(set(clean)):
        raise KnowledgeError("dependency is invalid")
    fields["dependencies"] = clean
    return fields


def _bounded_text(value, limit, label, *, multiline):
    if not isinstance(value, str):
        raise KnowledgeError(f"{label} must be a string")
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text or len(text) > limit:
        raise KnowledgeError(f"{label} is empty or too long")
    if not multiline and "\n" in text:
        raise KnowledgeError(f"{label} must be a single line")
    if label == "name" and any(char in text for char in "/\\"):
        raise KnowledgeError(f"{label} contains a path")
    _scan(text)
    return text


def _scan(value):
    if _CONTROL.search(value):
        raise KnowledgeError("candidate contains control characters")
    if _ABS_PATH.search(value):
        raise KnowledgeError("candidate contains an absolute path")
    if _EMAIL.search(value) or _CONTACT.search(value):
        raise KnowledgeError("candidate contains contact data")
    if _SECRET.search(value):
        raise KnowledgeError("candidate contains a secret")
    if _SESSION.search(value):
        raise KnowledgeError("candidate contains a session record")
    if _SOURCE_FILE.search(value):
        raise KnowledgeError("candidate contains a source file")


def _archive_dir(root, ticket_id, *, create):
    if not isinstance(ticket_id, str) or _TICKET.fullmatch(ticket_id) is None:
        raise KnowledgeError("ticket id refused")
    if not isinstance(root, (str, Path)):
        raise KnowledgeError("ticket root must be a path")
    base = Path(root)
    if ".." in base.parts:
        raise KnowledgeError("ticket root contains ..")
    if not base.is_absolute():
        base = base.absolute()
    _refuse_link(base)
    if not base.is_dir():
        raise KnowledgeError("ticket root is not a directory")
    current = base
    for part in (ticket_id, "candidates", _ARCHIVE_DIR):
        current = current / part
        if current.exists() or current.is_symlink():
            _refuse_link(current)
            if not current.is_dir():
                raise KnowledgeError("candidate archive is not a directory")
        elif create:
            _mkdir(current)
        else:
            return None
        _contained(base, current)
    return current


def _mkdir(path):
    path.mkdir(mode=0o700, exist_ok=True)
    _refuse_link(path)
    if not path.is_dir():
        raise KnowledgeError("candidate archive is not a directory")


def _contained(root, path):
    root_real = Path(os.path.realpath(root))
    path_real = Path(os.path.realpath(path))
    if path_real != root_real and root_real not in path_real.parents:
        raise KnowledgeError("path escapes the ticket root")


def _load_record(path, ticket_id, candidate_id):
    _refuse_link(path)
    if not path.is_file():
        raise KnowledgeError("candidate archive is invalid")
    try:
        record = json.loads(_read_nofollow(path).decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise KnowledgeError("candidate archive is invalid") from exc
    if not isinstance(record, dict):
        raise KnowledgeError("candidate archive is invalid")
    if record.get("id") != candidate_id or record.get("ticket_id") != ticket_id:
        raise KnowledgeError("candidate archive is invalid")
    if record.get("status") != "pending":
        raise KnowledgeError("candidate is not pending")
    expected = {"id", "status", "ticket_id", *_PAYLOAD_KEYS}
    if set(record) != expected:
        raise KnowledgeError("candidate archive is invalid")
    fields = _payload({key: record[key] for key in _PAYLOAD_KEYS})
    if hashlib.sha256(json.dumps(
        fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest() != candidate_id:
        raise KnowledgeError("candidate archive is invalid")
    if {key: record[key] for key in _PAYLOAD_KEYS} != fields:
        raise KnowledgeError("candidate archive is invalid")
    return {"record": record, "fields": fields}


def _public_record(record):
    return {
        "id": record["id"],
        "ticket_id": record["ticket_id"],
        "status": "pending",
        "name": record["name"],
        "summary": record["summary"],
    }


def _write_new(path, raw):
    fd, name = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        _refuse_link(path)
        # Concurrent submissions for the same digest contain identical bytes.
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_nofollow(path):
    flags = os.O_RDONLY
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if nofollow:
        flags |= nofollow
    cap = 256 * 1024
    with os.fdopen(os.open(path, flags), "rb") as handle:
        data = handle.read(cap + 1)
    if len(data) > cap:
        raise KnowledgeError("candidate archive is invalid")
    return data


def _refuse_link(path):
    if hierarchy_symlink(path) is not None:
        raise KnowledgeError("symlink refused")
