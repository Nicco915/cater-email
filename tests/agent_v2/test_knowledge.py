"""Synthetic Git pins for approved skills and per-ticket candidate archives.

These tests build a temporary repository and temporary ticket roots. They do
not read commercial files, production configuration, or the checkout's own
Git history, and they do not commit or push this repository.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from cater.agent_v2.knowledge import (
    KnowledgeError,
    list_candidates,
    read_candidate,
    search_skills,
    submit_candidate,
)

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "cater" / "agent_v2" / "skills"
HEADINGS = ("触发条件", "步骤", "例外", "自检")
GENERATOR_QUERY = "parts declaration workbook evidence"
REVIEWER_QUERY = "parts independent blind review comparison"


class _Pins:
    def __init__(self, repo: Path, empty: str, approved: str):
        self.repo = repo
        self.empty = empty
        self.approved = approved


def _env():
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
        [
            "git", "-c", "safe.directory=*", "-c", "commit.gpgsign=false",
            "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args,
        ],
        check=False,
        capture_output=True,
        env=_env(),
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace")
        raise AssertionError(f"git {' '.join(args)} failed: {detail}")
    return completed.stdout.decode("utf-8")


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    if _git(repo, "status", "--porcelain").strip():
        _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD").strip()


def _payload(**overrides):
    data = {
        "name": "合成复算提示",
        "summary": "用数量乘单价复核一行合成明细。",
        "content": "只对合成单元格做乘法，不读取其他票。",
        "purpose": "复用已经核对过的乘法说明。",
        "boundary": "仅适用于单表直接取值的合成样例。",
        "dependencies": [],
        "sample": "工作表 Current，单元格 B4 文本 0012，数量 2，单价 1.5。",
        "tests": "更换票号、金额和工作表名后仍只做乘法。",
    }
    data.update(overrides)
    return data


def _skill_text(name, summary, roles, body):
    role_lines = "\n".join(f"  - {role}" for role in roles)
    return (
        "---\n"
        f"name: {name}\n"
        f"summary: {summary}\n"
        "roles:\n"
        f"{role_lines}\n"
        "tags:\n"
        "  - 合成\n"
        "---\n"
        f"# {name}\n\n"
        "## 触发条件\n\n合成样例需要复用这段说明。\n\n"
        "## 步骤\n\n"
        f"{body}\n\n"
        "## 例外\n\n不携带原件、联系人、密钥或绝对路径。\n\n"
        "## 自检\n\n结果仍只做声明过的运算。\n"
    )


@pytest.fixture
def pins(tmp_path: Path) -> _Pins:
    repo = tmp_path / "knowledge"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "README").write_text("synthetic knowledge pin\n", encoding="utf-8")
    empty = _commit(repo, "init")
    for source in sorted(PACKAGE.glob("*/SKILL.md")):
        target = repo / "src" / "cater" / "agent_v2" / "skills" / source.parent.name / "SKILL.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    notes = repo / "src" / "cater" / "agent_v2" / "skills" / "declaration" / "notes.md"
    notes.write_text("name: 不该入库的笔记\n", encoding="utf-8")
    nested = repo / "src" / "cater" / "agent_v2" / "skills" / "too" / "deep" / "SKILL.md"
    nested.parent.mkdir(parents=True)
    nested.write_text(
        "---\nname: 深层未批准\nsummary: 不应被检索。\nroles:\n  - generator\n"
        "tags:\n  - 深层\n---\n\n# 深层\n\n步骤\n",
        encoding="utf-8",
    )
    leaked = repo / "tickets" / "a" / "candidates" / "skills" / "note.md"
    leaked.parent.mkdir(parents=True)
    leaked.write_text("name: 票内候选\n", encoding="utf-8")
    approved = _commit(repo, "approve packaged skills")
    assert empty != approved
    assert len(approved) == 40
    return _Pins(repo, empty, approved)


def test_packaged_skills_are_three_role_scoped_documents():
    names = sorted(path.parent.name for path in PACKAGE.glob("*/SKILL.md"))
    assert names == ["declaration", "independent-review", "source-evidence"]


def test_search_returns_role_fields_from_the_pinned_commit(pins: _Pins):
    generator = search_skills(pins.repo, pins.approved, "generator")
    reviewer = search_skills(pins.repo, pins.approved, "reviewer")
    assert [item["name"] for item in generator] == ["原件取证", "申报处理"]
    assert [item["name"] for item in reviewer] == ["原件取证", "独立审核"]
    for item in generator + reviewer:
        assert set(item) == {"name", "summary", "content", "revision"}
        assert item["revision"] == pins.approved
        for heading in HEADINGS:
            assert heading in item["content"]
    assert search_skills(pins.repo, pins.empty, "generator") == []
    assert search_skills(pins.repo, pins.empty, "reviewer") == []


def test_workflow_queries_follow_role_and_do_not_cross(pins: _Pins):
    generator = search_skills(pins.repo, pins.approved, "generator", GENERATOR_QUERY)
    reviewer = search_skills(pins.repo, pins.approved, "reviewer", REVIEWER_QUERY)
    assert [item["name"] for item in generator] == ["原件取证", "申报处理"]
    assert [item["name"] for item in reviewer] == ["原件取证", "独立审核"]
    assert search_skills(pins.repo, pins.approved, "generator", "1433")[0]["name"] == "申报处理"
    assert search_skills(pins.repo, pins.approved, "reviewer", "1433") == []
    assert search_skills(pins.repo, pins.approved, "generator", "公式缓存")[0]["name"] == "原件取证"
    assert search_skills(pins.repo, pins.approved, "reviewer", "盲审")[0]["name"] == "独立审核"
    assert search_skills(pins.repo, pins.approved, "generator", "盲审") == []
    assert search_skills(pins.repo, pins.approved, "generator", "不该入库的笔记") == []
    assert search_skills(pins.repo, pins.approved, "generator", "深层未批准") == []
    assert search_skills(pins.repo, pins.approved, "generator", "票内候选") == []


def test_search_ignores_worktree_edits_and_untracked_skills(pins: _Pins):
    committed = search_skills(pins.repo, pins.approved, "generator", "公式缓存")
    assert committed[0]["summary"].startswith("从本票单个 xlsx")
    skill = pins.repo / "src" / "cater" / "agent_v2" / "skills" / "source-evidence" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8").replace("原件取证", "工作区篡改", 1), encoding="utf-8")
    draft = pins.repo / "src" / "cater" / "agent_v2" / "skills" / "draft" / "SKILL.md"
    draft.parent.mkdir()
    draft.write_text(_skill_text("未批准草稿", "工作区里的未提交技能。", ["generator"], "不要检索这份。"), encoding="utf-8")
    skill.unlink()
    again = search_skills(pins.repo, pins.approved, "generator")
    assert [item["name"] for item in again] == ["原件取证", "申报处理"]
    assert again[0]["summary"] == committed[0]["summary"]
    assert "未批准草稿" not in {item["name"] for item in again}


def test_search_rejects_moving_refs_bad_roles_and_broken_trees(pins: _Pins, tmp_path: Path):
    with pytest.raises(KnowledgeError, match="full commit sha"):
        search_skills(pins.repo, "HEAD", "generator")
    with pytest.raises(KnowledgeError, match="full commit sha"):
        search_skills(pins.repo, pins.approved.upper(), "generator")
    with pytest.raises(KnowledgeError, match="role must be"):
        search_skills(pins.repo, pins.approved, "admin")
    with pytest.raises(KnowledgeError, match="git read failed"):
        search_skills(pins.repo, "0" * 40, "generator")
    blob = _git(pins.repo, "rev-parse", "HEAD:README").strip()
    with pytest.raises(KnowledgeError, match="git read failed"):
        search_skills(pins.repo, blob, "generator")
    with pytest.raises(KnowledgeError, match="not a directory"):
        search_skills(tmp_path / "missing", pins.approved, "generator")

    broken = pins.repo / "src" / "cater" / "agent_v2" / "skills" / "broken" / "SKILL.md"
    broken.parent.mkdir()
    broken.write_text("this file has no frontmatter\n", encoding="utf-8")
    bad = _commit(pins.repo, "publish a broken skill")
    with pytest.raises(KnowledgeError, match="missing frontmatter"):
        search_skills(pins.repo, bad, "generator")
    assert search_skills(pins.repo, pins.approved, "generator")[1]["name"] == "申报处理"


def test_symlink_in_the_pinned_tree_is_refused(pins: _Pins, tmp_path: Path, portable_symlink):
    outside = tmp_path / "outside.md"
    outside.write_text("OUTSIDE-SKILL-MARKER\n", encoding="utf-8")
    link = pins.repo / "src" / "cater" / "agent_v2" / "skills" / "linked" / "SKILL.md"
    link.parent.mkdir()
    portable_symlink(link, outside)
    _git(pins.repo, "config", "core.symlinks", "true")
    pinned = _commit(pins.repo, "add a linked skill")
    listed = _git(pins.repo, "ls-tree", "-r", pinned, "--", "src/cater/agent_v2/skills/linked/SKILL.md")
    assert listed.startswith("120000")
    with pytest.raises(KnowledgeError, match="refused non-file"):
        search_skills(pins.repo, pinned, "reviewer")
    assert "OUTSIDE-SKILL-MARKER" not in search_skills(
        pins.repo, pins.approved, "reviewer", "公式缓存",
    )[0]["content"]


def test_candidates_stay_inside_one_ticket(tmp_path: Path):
    root = tmp_path / "tickets"
    root.mkdir()
    frozen = root / "ticket-a" / "candidates" / "submission.json"
    frozen.parent.mkdir(parents=True)
    frozen.write_text('{"frozen":true}\n', encoding="utf-8")
    before = frozen.read_bytes()
    first = submit_candidate(root, "ticket-a", _payload())
    second = submit_candidate(root, "ticket-b", _payload(name="另一票候选", summary="只属于另一张票。"))
    assert first["status"] == "pending" and "revision" not in first
    assert list_candidates(root, "ticket-a") == [first]
    assert list_candidates(root, "ticket-b") == [second]
    assert read_candidate(root, "ticket-a", first["id"])["content"].startswith("只对合成单元格")
    assert "approver" not in read_candidate(root, "ticket-a", first["id"])
    with pytest.raises(KnowledgeError, match="not found"):
        read_candidate(root, "ticket-b", first["id"])
    again = submit_candidate(root, "ticket-a", _payload())
    assert again == first
    stored = root / "ticket-a" / "candidates" / "skills" / first["id"] / "candidate.json"
    assert stored.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(stored.stat().st_mode) == 0o600
    assert frozen.read_bytes() == before
    assert list_candidates(root, "absent") == []
    with pytest.raises(KnowledgeError, match="not found"):
        read_candidate(root, "absent", "a" * 64)
    assert not (root / "absent").exists()


def test_candidate_paths_and_symlinks_cannot_cross_tickets(tmp_path: Path, portable_symlink):
    root = tmp_path / "tickets"
    root.mkdir()
    kept = submit_candidate(root, "ticket-a", _payload())
    escaped = root / "ticket-b" / "candidates"
    escaped.parent.mkdir()
    portable_symlink(escaped, root / "ticket-a" / "candidates", target_is_directory=True)
    with pytest.raises(KnowledgeError, match="symlink refused"):
        submit_candidate(root, "ticket-b", _payload(name="越票候选", summary="不应写进甲票。"))
    assert [item["id"] for item in list_candidates(root, "ticket-a")] == [kept["id"]]
    for ticket_id in ("../ticket-a", "ticket-a/../ticket-b", "", "..", "/tmp"):
        with pytest.raises(KnowledgeError, match="ticket id refused"):
            submit_candidate(root, ticket_id, _payload())


@pytest.mark.parametrize(("changes", "message"), [
    ({"content": "see /Users/hidden/source"}, "absolute path"),
    ({"sample": "open ~/.secrets"}, "absolute path"),
    ({"content": "C:\\data\\notes"}, "absolute path"),
    ({"sample": "write ops@example.com"}, "contact"),
    ({"purpose": "联系人: 张三"}, "contact"),
    ({"content": "api_key=abcd1234"}, "secret"),
    ({"tests": "open conversation.json"}, "session"),
    ({"content": "attach shipment.xlsx"}, "source file"),
    ({"dependencies": ["../pkg"]}, "dependency"),
    ({"dependencies": ["/tmp/pkg"]}, "dependency"),
])
def test_submit_rejects_closed_payload_leaks(tmp_path: Path, changes, message):
    with pytest.raises(KnowledgeError, match=message):
        submit_candidate(tmp_path, "ticket-a", _payload(**changes))
    assert not (tmp_path / "ticket-a").exists()


def test_submit_rejects_extra_fields_without_writing(tmp_path: Path):
    payload = _payload()
    payload["approver"] = "self"
    with pytest.raises(KnowledgeError, match="closed set"):
        submit_candidate(tmp_path, "ticket-a", payload)
    incomplete = _payload()
    del incomplete["tests"]
    with pytest.raises(KnowledgeError, match="closed set"):
        submit_candidate(tmp_path, "ticket-a", incomplete)
    assert not (tmp_path / "ticket-a").exists()


def test_submit_does_not_invoke_git(monkeypatch, tmp_path: Path):
    def explode(*_args, **_kwargs):
        raise AssertionError("git invoked")

    monkeypatch.setattr("cater.agent_v2.knowledge.subprocess.run", explode)
    record = submit_candidate(tmp_path, "ticket-a", _payload())
    assert record["status"] == "pending"
    assert "revision" not in record


def test_operator_commit_publishes_and_old_pin_rolls_back(pins: _Pins, tmp_path: Path):
    tickets = tmp_path / "tickets"
    tickets.mkdir()
    record = submit_candidate(tickets, "ticket-a", _payload())
    assert _git(pins.repo, "status", "--porcelain").strip() == ""
    assert search_skills(pins.repo, pins.approved, "generator", "合成复算") == []
    destination = pins.repo / "src" / "cater" / "agent_v2" / "skills" / "synthetic-recheck" / "SKILL.md"
    destination.parent.mkdir()
    destination.write_text(
        _skill_text(
            "合成复算提示",
            "用数量乘单价复核一行合成明细。",
            ["generator"],
            "只对合成单元格做乘法，不读取其他票。",
        ),
        encoding="utf-8",
    )
    published = _commit(pins.repo, "approve synthetic recheck")
    found = search_skills(pins.repo, published, "generator", "合成复算")
    assert [item["name"] for item in found] == ["合成复算提示"]
    assert found[0]["revision"] == published
    assert "只对合成单元格做乘法" in found[0]["content"]
    assert search_skills(pins.repo, pins.approved, "generator", "合成复算") == []
    assert search_skills(pins.repo, published, "reviewer", "合成复算") == []
    assert search_skills(pins.repo, pins.empty, "generator", "合成复算") == []
    stored = tickets / "ticket-a" / "candidates" / "skills" / record["id"] / "candidate.json"
    assert stored.is_file()
    assert read_candidate(tickets, "ticket-a", record["id"])["status"] == "pending"
