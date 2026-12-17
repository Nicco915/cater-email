"""P3 daemon heartbeat, secret redaction, dashboard reuse, and rollback."""
import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cater.agent_v2.channels import V2DeliveryPolicy, load_v2_policy
from cater.agent_v2.daemon import (
    CONSUMER_LOCK,
    INTAKE_LEDGER,
    INTAKE_LOCK,
    P0_LOCK,
    IntakeCollector,
    assert_p0_locked,
    create_v2_dashboard_app,
    execute_rollback_handoff,
    main,
    redact_secrets,
    run_daemon_cycle,
    stop_and_reconcile,
    write_control,
)
from cater.app.web.security import COOKIE_NAME, CSRF_FIELD
from cater.lite import events, ops

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "config" / "v2-trial.example.toml"


def _dump(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def csrf(client) -> str:
    cookie = client.cookies.get(COOKIE_NAME)
    assert cookie
    session = client.app.state.session_signer.load(cookie)
    return str(session["csrf"])


def _five_bucket_root(root: Path) -> Path:
    """One ticket in each rollback bucket, plus the cursors Lite must inherit."""
    root.mkdir(parents=True)
    archive = root / "archive"
    archive.mkdir()
    (archive / "index.jsonl").write_text(json.dumps({
        "task": "local-sent",
        "kind": "local",
        "tickets": ["BEE-SENT"],
        "source_id": "local-sent",
        "location": "archive/local-sent",
        "archived_at": "2026-12-16T00:00:00+00:00",
    }) + "\n", encoding="utf-8")

    unknown = root / "local-unknown"
    (unknown / "input").mkdir(parents=True)
    (unknown / "input" / "a.xlsx").write_bytes(b"unknown-original")
    _dump(unknown / "output" / "delivery.json", {
        "mail_unknown": {"message_id": "<unknown@local>", "recipient": "operator@example.com"},
    })

    waiting = root / "local-waiting"
    (waiting / "input").mkdir(parents=True)
    (waiting / "input" / "a.xlsx").write_bytes(b"WAITING-ORIGINAL")
    _dump(waiting / "workflow.json", {
        "stage": "waiting_business",
        "sessions": {"extractor": {"id": "session-1"}},
    })
    _dump(waiting / "output" / "feishu-answers.json", {
        "entries": [
            {"question_id": "QANSWERED01", "answer": "ok", "context": "done"},
            {"question_id": "QABCDEF1234", "answer": "", "context": "申报"},
        ],
    })

    fresh = root / "local-fresh"
    (fresh / "input").mkdir(parents=True)
    (fresh / "input" / "a.xlsx").write_bytes(b"FRESH-ORIGINAL")

    _dump(root / "local-review" / "workflow.json", {
        "stage": "blind_frozen",
        "sessions": {"reviewer": {"id": "session-2"}},
    })
    _dump(root / "mail-state.json", {"acct|INBOX": {"last_uid": 42, "uid_validity": 7}})
    _dump(root / "feishu-cursor.json", {"cursor": "om_9"})
    _dump(root / "local-state.json", {"files": {}})
    return root


def test_second_consumer_is_refused(tmp_path, capsys):
    root = tmp_path / "root"
    root.mkdir()
    with ops.task_lock(root, CONSUMER_LOCK):
        result = run_daemon_cycle(root)
        assert result["exit_code"] == 1 and result["status"] == "consumer_busy"
        code = main(["--root", str(root), "--once"])
        assert code == 1
    error = capsys.readouterr().err
    assert "already has a consumer" in error
    assert not (root / "daemon-heartbeat.json").exists()


def test_heartbeat_reports_queue_role_and_last_event(tmp_path):
    root = tmp_path / "root"

    def schedule(_root):
        return {
            "queue_depth": 3,
            "active_ticket": "local-demo",
            "active_role": "reviewer",
            "last_event": "scheduled",
        }

    result = run_daemon_cycle(root, schedule=schedule)
    assert result["exit_code"] == 0
    heartbeat = _read(root / "daemon-heartbeat.json")
    assert heartbeat["runtime"] == "agent_v2"
    assert heartbeat["queue_depth"] == 3
    assert heartbeat["active_ticket"] == "local-demo"
    assert heartbeat["active_role"] == "reviewer"
    assert heartbeat["last_event"] == "scheduled"
    assert heartbeat["state"] == "running" and heartbeat["phase"] == "idle"
    assert heartbeat["log"]["keep_days"] == 30
    assert heartbeat["log"]["file"].endswith("daemon.log")
    assert set(heartbeat["sources"]) == {"local", "mail", "feishu"}
    assert heartbeat["collector"]["last_result"] == "ok"
    assert heartbeat["consecutive_errors"] == 0
    assert heartbeat["pid"] and heartbeat["cycles"] == 1
    assert _read(root / "daemon-tasks.json")["tasks"] == []


def test_secrets_are_stripped_from_log_and_heartbeat(monkeypatch, tmp_path):
    root = tmp_path / "root"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseekSECRETvalue")
    monkeypatch.setenv("CATER_IMAP_PASSWORD", "imapPASSvalue99")
    monkeypatch.setenv("CATER_SMTP_PASSWORD", "smtpPASSvalue99")
    monkeypatch.setenv("CATER_FEISHU_APP_SECRET", "feishuSECRETvalue")

    def schedule(_root):
        return {"last_event": (
            "DEEPSEEK_API_KEY=sk-deepseekSECRETvalue "
            "imapPASSvalue99 Bearer bearerTOKENvalue99 sk-otherSECRETvalue "
            "CATER_SMTP_PASSWORD=smtpPASSvalue99 feishuSECRETvalue"
        )}

    run_daemon_cycle(root, schedule=schedule)
    leaked = (
        "sk-deepseekSECRETvalue",
        "imapPASSvalue99",
        "smtpPASSvalue99",
        "feishuSECRETvalue",
        "bearerTOKENvalue99",
        "sk-otherSECRETvalue",
    )
    for path in (root / "daemon.log", root / "daemon-heartbeat.json"):
        text = path.read_text(encoding="utf-8")
        for secret in leaked:
            assert secret not in text, path.name
    assert redact_secrets("Bearer bearerTOKENvalue99").endswith("[REDACTED]")


def test_control_file_skips_intake_and_forces_sending_off(tmp_path):
    root = tmp_path / "root"
    calls = []

    def collect(_root):
        calls.append("collect")

    write_control(root, intake_enabled=False, sending_enabled=True, reason="pause")
    run_daemon_cycle(root, collect_local=collect, collect_mail=collect, collect_feishu=collect)
    assert calls == []
    assert "intake skipped" in (root / "daemon.log").read_text(encoding="utf-8")
    assert _read(root / "daemon-heartbeat.json")["sources"]["mail"]["last_result"] == "skipped"

    seen = []

    def deliver(_root, policy):
        seen.append(policy.sending_enabled)

    live = V2DeliveryPolicy(
        fixed_mail_recipient="operator@example.com", sending_enabled=True, dry_run=False)
    write_control(root, intake_enabled=True, sending_enabled=False, reason="no send")
    run_daemon_cycle(root, policy=live, deliver=deliver)
    assert seen == [False]
    quiet = V2DeliveryPolicy(
        fixed_mail_recipient="operator@example.com", sending_enabled=False, dry_run=True)
    write_control(root, intake_enabled=True, sending_enabled=True, reason="allow")
    run_daemon_cycle(root, policy=quiet, deliver=deliver)
    assert seen == [False, False]


def test_reused_dashboard_renders_v2_tasks_events_and_locks(tmp_path):
    root = tmp_path / "root"
    ticket = root / "local-demo"
    (ticket / "input").mkdir(parents=True)
    (ticket / "input" / "a.xlsx").write_bytes(b"book")
    events.record(ticket, "local_staged", task="local-demo", files=["a.xlsx"])
    run_daemon_cycle(root)
    app = create_v2_dashboard_app(root, overdue_days=3)
    assert TestClient(app).get("/").status_code == 400
    with TestClient(app, base_url="http://127.0.0.1:8781") as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "CATER Lite 看板" in page.text
        assert "local-demo" in page.text
        assert "保留 30 天" in page.text
        detail = client.get("/task/local-demo")
        assert detail.status_code == 200
        assert "local_staged" in detail.text
        with ops.task_lock(root, "local-demo"):
            response = client.post(
                "/task/local-demo/cancel",
                data={CSRF_FIELD: csrf(client)},
                follow_redirects=False,
            )
        assert response.status_code == 409
    assert not (ticket / "cancelled.json").exists()


def test_stop_and_reconcile_classifies_every_bucket(tmp_path):
    root = _five_bucket_root(tmp_path / "root")
    report = stop_and_reconcile(root, reason="operator stop", operator="operator")
    assert report["control"]["intake_enabled"] is False
    assert report["control"]["sending_enabled"] is False
    assert report["cursors"]["mail-state.json"]["acct|INBOX"]["last_uid"] == 42
    assert report["cursors"]["feishu-cursor.json"]["cursor"] == "om_9"
    assert set(report["buckets"]["delivered"]) == {"local-sent"}
    assert set(report["buckets"]["send_unknown"]) == {"local-unknown"}
    assert set(report["buckets"]["waiting_business"]) == {"local-waiting"}
    assert set(report["buckets"]["not_started"]) == {"local-fresh"}
    assert set(report["buckets"]["in_flight_unmappable"]) == {"local-review"}
    by_name = {item["name"]: item for item in report["tickets"]}
    waiting = by_name["local-waiting"]
    assert waiting["question_id"] == "QABCDEF1234"
    assert waiting["role"] == "申报"
    assert waiting["has_v2_session"] is True
    assert by_name["local-fresh"]["has_v2_session"] is False
    assert by_name["local-review"]["role"] == "reviewer"
    assert by_name["local-review"]["has_v2_session"] is True
    assert by_name["local-sent"]["bucket"] == "delivered"
    stored = _read(root / "rollback-reconciliation.json")
    assert stored["buckets"] == report["buckets"]


def test_handoff_copies_only_released_undelivered_tickets(tmp_path):
    root = _five_bucket_root(tmp_path / "v2")
    lite = tmp_path / "lite"
    refused = tmp_path / "refused"
    with pytest.raises(ValueError, match="delivered"):
        execute_rollback_handoff(root, refused, ticket_names=["local-sent"])
    with pytest.raises(ValueError, match="send_unknown"):
        execute_rollback_handoff(root, refused, ticket_names=["local-unknown"])
    with pytest.raises(ValueError, match="unmappable"):
        execute_rollback_handoff(root, refused, ticket_names=["local-review"])
    assert not refused.exists()

    locked = tmp_path / "locked"
    with ops.task_lock(root, CONSUMER_LOCK):
        with pytest.raises(ops.OpRefused, match="consumer"):
            execute_rollback_handoff(root, locked, reason="still running")
    assert not locked.exists()

    report = execute_rollback_handoff(
        root, lite, operator="operator", reason="operator stop")
    assert report["reason"] == "operator stop"
    assert "Delivered and send-unknown" in report["basis"]
    owners = {item["name"]: item["owner"] for item in report["tickets"]}
    assert owners == {
        "local-fresh": "lite",
        "local-waiting": "lite",
        "local-sent": "v2",
        "local-unknown": "v2",
        "local-review": "v2",
    }
    assert (lite / "local-fresh" / "input" / "a.xlsx").read_bytes() == b"FRESH-ORIGINAL"
    answers = (lite / "local-waiting" / "output" / "feishu-answers.json").read_text(encoding="utf-8")
    assert "QABCDEF1234" in answers
    assert (lite / "local-waiting" / "input" / "a.xlsx").read_bytes() == b"WAITING-ORIGINAL"
    assert not (lite / "local-sent").exists()
    assert not (lite / "local-unknown").exists()
    assert not (lite / "local-review").exists()
    assert _read(lite / "mail-state.json")["acct|INBOX"]["last_uid"] == 42
    assert _read(lite / "feishu-cursor.json")["cursor"] == "om_9"
    assert (root / "local-fresh" / "v2-ownership-released.json").is_file()
    assert (root / "local-waiting" / "v2-ownership-released.json").is_file()
    assert not (root / "local-unknown" / "v2-ownership-released.json").exists()
    assert not (root / "local-review" / "v2-ownership-released.json").exists()
    stored = _read(root / "rollback-handoff-report.json")
    assert {item["name"] for item in stored["tickets"] if item["owner"] == "lite"} == {
        "local-fresh", "local-waiting",
    }


def test_handoff_does_not_overwrite_an_existing_lite_cursor(tmp_path):
    root = tmp_path / "v2"
    (root / "local-fresh" / "input").mkdir(parents=True)
    (root / "local-fresh" / "input" / "a.xlsx").write_bytes(b"fresh")
    _dump(root / "mail-state.json", {"acct|INBOX": {"last_uid": 9}})
    lite = tmp_path / "lite"
    _dump(lite / "mail-state.json", {"acct|INBOX": {"last_uid": 1}})
    execute_rollback_handoff(root, lite, ticket_names=["local-fresh"], reason="cursor keep")
    assert _read(lite / "mail-state.json")["acct|INBOX"]["last_uid"] == 1
    assert (lite / "local-fresh" / "input" / "a.xlsx").read_bytes() == b"fresh"


def test_trial_config_locks_p0_and_stays_dry(tmp_path, capsys):
    policy = load_v2_policy(EXAMPLE)
    assert policy.fixed_mail_recipient == "operator@example.com"
    assert policy.sending_enabled is False and policy.dry_run is True
    assert policy.feishu_delivery_target is None
    assert policy.allowlist is not None and policy.allowlist.contains("operator@example.com")
    assert_p0_locked(EXAMPLE)
    text = EXAMPLE.read_text(encoding="utf-8")
    assert 'dir = "runtime/v2-trial"' in text
    assert "port = 8781" in text
    for key, expected in P0_LOCK.items():
        assert f'{key} = "{expected}"' in text
    root = tmp_path / "root"
    assert main(["--root", str(root), "--config", str(EXAMPLE), "--once"]) == 0
    assert _read(root / "daemon-heartbeat.json")["runtime"] == "agent_v2"
    drifted = tmp_path / "drift.toml"
    drifted.write_text(text.replace("0.2.195", "0.2.196"), encoding="utf-8")
    with pytest.raises(ValueError, match="p0_sdk_version"):
        assert_p0_locked(drifted)
    assert main(["--root", str(root), "--config", str(drifted), "--once"]) == 2
    assert "P0 lock mismatch" in capsys.readouterr().err


def test_trial_scripts_target_v2_root_port_and_mutex():
    daemon = (REPO / "scripts" / "v2-daemon.py").read_text(encoding="utf-8")
    dashboard = (REPO / "scripts" / "v2-dashboard.py").read_text(encoding="utf-8")
    ps1 = (REPO / "scripts" / "start-v2-trial.ps1").read_text(encoding="utf-8")
    bat = (REPO / "start-v2-trial.bat").read_text(encoding="utf-8")
    assert "cater.agent_v2.daemon import main" in daemon
    assert "create_v2_dashboard_app" in dashboard
    assert 'default="127.0.0.1"' in dashboard and "default=8781" in dashboard
    assert "8780 is reserved" in dashboard
    assert "CATER-V2-Start-Trial" in ps1
    assert "runtime\\v2-trial" in ps1
    assert "config\\v2-trial.local.toml" in ps1
    assert "cater-agent-v2:p0" in ps1
    assert "docker image inspect" in ps1
    assert "Start-ScheduledTask" not in ps1 and "Stop-ScheduledTask" not in ps1
    assert "v2-dashboard.py" in ps1
    assert 'Escape("lite-dashboard.py")' in ps1
    assert "start-v2-trial.ps1" in bat
    assert "8781" in bat
    assert "Start-ScheduledTask" not in bat and "Stop-ScheduledTask" not in bat


def test_intake_channel_error_does_not_drop_the_other_channel(tmp_path):
    root = tmp_path / "root"
    root.mkdir()

    def collect_mail(_task_root):
        raise ConnectionResetError("simulated nic drop")

    def collect_local(task_root):
        (Path(task_root) / "local-landed").mkdir()
        return []

    collector = IntakeCollector(
        root, [("mail", collect_mail), ("local", collect_local)], logger=None,
    )
    outcome = collector.collect_once()
    assert outcome["errors"] == 1
    assert outcome["sources"]["mail"]["last_result"] == "error"
    assert outcome["sources"]["local"]["last_result"] == "ok"
    assert (root / "local-landed").is_dir()
    assert collector.errors == 1
    ledger = (root / INTAKE_LEDGER).read_text(encoding="utf-8")
    assert '"source": "mail"' in ledger and '"status": "error"' in ledger
    assert '"source": "local"' in ledger and '"status": "ok"' in ledger


def test_intake_busy_lock_does_not_call_callbacks(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    called = []
    collector = IntakeCollector(root, [("local", lambda _task_root: called.append("local"))])
    with ops.task_lock(root, INTAKE_LOCK):
        outcome = collector.collect_once()
    assert outcome["busy"] is True
    assert outcome["errors"] == 0
    assert called == []


def test_intake_stop_waits_for_the_in_flight_pass(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    inside = threading.Event()
    release = threading.Event()
    calls = []
    marker = root / "landed.txt"

    def callback(_task_root):
        calls.append("local")
        inside.set()
        assert release.wait(5)
        marker.write_text("landed", encoding="utf-8")
        return []

    collector = IntakeCollector(root, [("local", callback)], interval=0.05)
    collector.start()
    assert inside.wait(5)
    stopped = threading.Event()

    def stopper():
        collector.stop(final=False)
        stopped.set()

    thread = threading.Thread(target=stopper)
    thread.start()
    time.sleep(0.2)
    assert not stopped.is_set()
    release.set()
    assert stopped.wait(5)
    thread.join(5)
    assert calls == ["local"]
    time.sleep(0.3)
    assert calls == ["local"]
    assert marker.read_text(encoding="utf-8") == "landed"


def test_portable_symlink_creates_file_link(tmp_path, portable_symlink):
    target = tmp_path / "target.txt"
    target.write_text("ok", encoding="utf-8")
    link = tmp_path / "link.txt"
    assert portable_symlink(link, target) == "symlink"
    assert link.read_text(encoding="utf-8") == "ok"


def test_portable_symlink_skips_only_the_windows_privilege_error(tmp_path, portable_symlink, monkeypatch):
    target = tmp_path / "target.txt"
    target.write_text("ok", encoding="utf-8")

    def refuse(self, target, target_is_directory=False):
        error = OSError(13, "A required privilege is not held by the client")
        error.winerror = 1314
        raise error

    monkeypatch.setattr(Path, "symlink_to", refuse)
    with pytest.raises(pytest.skip.Exception, match="1314"):
        portable_symlink(tmp_path / "file-link", target)

    def disk_full(self, target, target_is_directory=False):
        raise OSError(28, "disk full")

    monkeypatch.setattr(Path, "symlink_to", disk_full)
    with pytest.raises(OSError, match="disk full"):
        portable_symlink(tmp_path / "full", target)
