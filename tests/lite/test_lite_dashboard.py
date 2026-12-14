"""Dashboard integration tests against synthetic on-disk task state.

Uses FastAPI's TestClient with a loopback base URL and the same CSRF flow a
browser performs (signed session cookie + hidden token), mirroring the old
local admin UI's security tests. No daemon or network involved.
"""
import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cater.app.web.security import COOKIE_NAME, CSRF_FIELD
from cater.lite.dashboard.app import create_app

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lite_ops import make_group, ready_subtask, waiting_subtask  # noqa: E402

BASE_URL = "http://127.0.0.1:8780"


@pytest.fixture()
def root(tmp_path):
    directory = tmp_path / "intake"
    directory.mkdir()
    (directory / "daemon-heartbeat.json").write_text(json.dumps(
        {"state": "running", "pid": 4321, "beat_at": "2026-12-07T00:00:00+00:00",
         "phase": "idle", "cycles": 12, "consecutive_errors": 0,
         "log": {"file": str(directory / "daemon.log"), "keep_days": 30},
         "sources": {"feishu": {"connected": True, "last_scan_at": "t", "last_result": "ok"},
                     "mail": {"connected": False, "note": "未找到邮箱配置"},
                     "local": {"connected": True, "last_result": "ok"}}}), encoding="utf-8")
    (directory / "lite-context.json").write_text(json.dumps(
        {"reference": str(tmp_path / "hs.xlsx"), "references_loaded": True,
         "reference_version": "mtime=1 size=2"}), encoding="utf-8")
    return directory


@pytest.fixture()
def client(root):
    with TestClient(create_app(root), base_url=BASE_URL) as client:
        yield client


def csrf(client) -> str:
    cookie = client.cookies.get(COOKIE_NAME)
    assert cookie
    session = client.app.state.session_signer.load(cookie)
    return str(session["csrf"])


def test_default_testserver_host_is_rejected(root):
    from fastapi.testclient import TestClient as TC
    response = TC(create_app(root)).get("/")
    assert response.status_code == 400


def test_index_renders_daemon_status_tasks_and_reference(root, client):
    group = make_group(root, subtasks=("t1", "t2"))
    ready_subtask(group, "t1", "T-READY")
    waiting_subtask(group, "t2")
    response = client.get("/")
    assert response.status_code == 200
    text = response.text
    assert "PID 4321" in text and "未找到邮箱配置" in text
    assert "badge partially_cancelled" not in text  # t2 待答复、t1 完成 → 组等待答复
    assert "T-READY" in text
    assert "hs.xlsx" in text and "已加载" in text
    assert "badge cancelled" not in text  # 筛选下拉里有该选项，但无已取消任务

    response = client.get("/?state=waiting_reply")
    assert "mail-" in response.text


def test_overdue_filter_and_threshold(root, client):
    group = make_group(root)
    waiting_subtask(group, "t1")  # 发问时间 5 天前
    assert "badge overdue" in client.get("/?overdue=1").text
    client.app.state.overdue_days = 7
    assert "badge overdue" not in client.get("/?overdue=1").text


def test_state_change_requires_csrf(root, client):
    client.get("/")  # 建立签名会话，浏览器也是这样先有页面再提交
    group = make_group(root)
    denied = client.post(f"/task/{group.name}/cancel", data={"subtask": "t1"},
                         follow_redirects=False)
    assert denied.status_code == 403

    accepted = client.post(
        f"/task/{group.name}/cancel",
        data={CSRF_FIELD: csrf(client), "subtask": "t1"}, follow_redirects=False)
    assert accepted.status_code == 303
    assert (group / "subtasks" / "t1" / "cancelled.json").exists()


def test_cancelled_subtask_visible_and_restore_endpoint(root, client):
    client.get("/")
    group = make_group(root)
    client.post(f"/task/{group.name}/cancel",
                data={CSRF_FIELD: csrf(client), "subtask": "t1"})
    text = client.get("/").text
    assert "部分取消" in text
    response = client.post(
        f"/task/{group.name}/restore",
        data={CSRF_FIELD: csrf(client), "subtask": "t1"}, follow_redirects=False)
    assert response.status_code == 303
    assert not (group / "subtasks" / "t1" / "cancelled.json").exists()


def test_delete_requires_double_confirm_and_supports_whole_tasks(root, client):
    client.get("/")
    multi = make_group(root, name="mail-multi9", subtasks=("t1", "t2"))
    ok = client.post(f"/task/{multi.name}/delete",
                     data={CSRF_FIELD: csrf(client), "confirm": multi.name},
                     follow_redirects=False)
    assert ok.status_code == 303 and not multi.exists()  # 多票父邮件允许整组永久删除

    single = make_group(root, name="mail-single9")
    wrong = client.post(f"/task/{single.name}/delete",
                        data={CSRF_FIELD: csrf(client), "confirm": "不对"},
                        follow_redirects=False)
    assert wrong.status_code == 409 and single.exists()
    with_subtask = client.post(f"/task/{single.name}/delete",
                               data={CSRF_FIELD: csrf(client), "confirm": single.name,
                                     "subtask": "t1"}, follow_redirects=False)
    assert with_subtask.status_code == 409 and single.exists()  # 子票不可删除
    feishu = root / "om_del1"
    (feishu / "input").mkdir(parents=True)
    non_mail = client.post(f"/task/{feishu.name}/delete",
                           data={CSRF_FIELD: csrf(client), "confirm": feishu.name},
                           follow_redirects=False)
    assert non_mail.status_code == 303 and not feishu.exists()  # 飞书票现支持确认后删除
    ok = client.post(f"/task/{single.name}/delete",
                     data={CSRF_FIELD: csrf(client), "confirm": single.name},
                     follow_redirects=False)
    assert ok.status_code == 303
    assert not single.exists()


def test_unarchive_and_batch_delete_endpoints(root, client):
    from cater.lite.archive import archive_task, find

    client.get("/")
    token = csrf(client)
    feishu = root / "om_ud1"
    (feishu / "input").mkdir(parents=True)
    (feishu / "done.json").write_text(json.dumps(
        {"status": "ready", "business_identity": "T-UD1", "artifacts": []}), encoding="utf-8")
    archive_task(root, "om_ud1", {"kind": "feishu", "tickets": ["T-UD1"], "source_id": "om_ud1"})
    denied = client.post("/task/om_ud1/unarchive", follow_redirects=False)
    assert denied.status_code == 403  # 无 CSRF 拒绝

    ok = client.post("/task/om_ud1/unarchive",
                     data={CSRF_FIELD: token}, follow_redirects=False)
    assert ok.status_code == 303
    assert feishu.is_dir() and not find(root, task="om_ud1")
    text = client.get("/task/om_ud1").text
    assert "取消归档 / 恢复整票" in text

    # 首页批量删除：同时删除活跃飞书票与另一邮件组
    group = make_group(root, name="mail-bd1")
    denied = client.post("/tasks/batch-delete",
                         data={CSRF_FIELD: token, "task": ["om_ud1", "mail-bd1"],
                               "confirm": "no"}, follow_redirects=False)
    assert denied.status_code == 409 and feishu.exists() and group.exists()
    ok = client.post("/tasks/batch-delete",
                     data={CSRF_FIELD: token, "task": ["om_ud1", "mail-bd1"],
                           "confirm": "DELETE"}, follow_redirects=False)
    assert ok.status_code == 303
    assert not feishu.exists() and not group.exists()


def test_detail_shows_unarchive_and_delete_for_archived_and_feishu(root, client):
    from cater.lite.archive import archive_task

    feishu_dir = root / "om_view1"
    (feishu_dir / "input").mkdir(parents=True)
    (feishu_dir / "output").mkdir()
    (feishu_dir / "output" / "feishu-question.json").write_text(json.dumps(
        {"pending": {"ticket": "T-D1"}, "question_id": "QDIFF9",
         "start_time": int(time.time())}), encoding="utf-8")
    text = client.get(f"/task/{feishu_dir.name}").text
    assert "永久删除" in text  # 飞书整票同样提供确认删除入口
    assert "question_published" in text and "QDIFF9" in text  # 差额确认问题同样进时间线
    assert "lite-logs.ps1" in text  # 无日志文件时如实给出替代入口

    (feishu_dir / "done.json").write_text(json.dumps(
        {"status": "ready", "business_identity": "T-D1", "artifacts": []}), encoding="utf-8")
    archive_task(root, "om_view1", {"kind": "feishu", "tickets": ["T-D1"], "source_id": "om_view1"})
    archived_text = client.get("/task/om_view1").text
    assert "取消归档（移回活跃区）" in archived_text


def test_detail_renders_readonly_ticket_log(root, client):
    log_file = root / "daemon.log"
    log_file.write_text("2026-12-07 daemon start\n2026-12-07 ticket T-LOG1 processed ok\n",
                        encoding="utf-8")
    heartbeat = json.loads((root / "daemon-heartbeat.json").read_text(encoding="utf-8"))
    heartbeat["log"]["file"] = str(log_file)
    (root / "daemon-heartbeat.json").write_text(json.dumps(heartbeat), encoding="utf-8")
    group = make_group(root, name="mail-log1")
    ready_subtask(group, "t1", "T-LOG1")
    text = client.get(f"/task/{group.name}").text
    assert "ticket T-LOG1 processed ok" in text
    assert "daemon start" not in text  # 只显示与本票相关的行


def test_detail_timeline_shows_events_and_ops(root, client):
    group = make_group(root)
    waiting_subtask(group, "t1")
    (group / "events.jsonl").write_text(
        json.dumps({"at": "2026-12-07T00:00:00+00:00", "type": "mail_staged",
                    "subject": "测试"}) + "\n", encoding="utf-8")
    response = client.get(f"/task/{group.name}")
    assert response.status_code == 200
    assert "mail_staged" in response.text and "QOLD123456" in response.text
    assert "永久删除" in response.text

    response = client.get(f"/task/{group.name}../x")
    assert response.status_code in (404, 400)


def test_hostile_origin_rejected(root, client):
    client.get("/")
    group = make_group(root)
    response = client.post(
        f"/task/{group.name}/cancel",
        data={CSRF_FIELD: csrf(client), "subtask": "t1"},
        headers={"Origin": "http://evil.example"}, follow_redirects=False)
    assert response.status_code == 403
