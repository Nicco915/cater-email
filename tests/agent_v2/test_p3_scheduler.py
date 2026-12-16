"""Synthetic P3 tests: single-slot serial scheduler, anti-starvation, wakeup gate."""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest

from cater.agent_v2 import channels, daemon, qa, scheduler, synthetic_p2, workflow
from cater.lite import events, ops
from test_p3_workflow_qa import FakeFeishuGroup, ScriptedRunner, pass_verdict, p2_harness, register


def make_ticket(root: Path, harness: dict, index: int, *, staged_at: float) -> dict:
    ticket_id = f"om_t{index:02d}"
    src_dir = root / f"src_{index}"
    src_dir.mkdir(parents=True, exist_ok=True)
    bundle = synthetic_p2.build_parts_normal(src_dir)
    ticket_dir = root / ticket_id
    input_dir = ticket_dir / "input"
    input_dir.mkdir(parents=True)
    target = input_dir / "parts.xlsx"
    shutil.copyfile(bundle["files"]["workbook"], target)

    bundle["ticket_id"] = ticket_id
    bundle["expected_declaration"]["ticket_id"] = ticket_id
    bundle["confirmations"][next(iter(bundle["confirmations"]))]["ticket_id"] = ticket_id
    bundle["manifest"][0].update({
        "path": str(target),
        "sha256": workflow._sha256(target),
        "ticket_id": ticket_id,
    })
    (ticket_dir / "ticket.json").write_text(
        json.dumps({"staged_at": staged_at}), encoding="utf-8"
    )
    register(harness, bundle)
    return bundle


def local_part(ticket_id: str) -> dict:
    return {"ticket_id": ticket_id, "stage": "local"}


def test_daemon_local_intake_to_cod_ledger_after_feishu_restart(p2_harness, tmp_path):
    root = tmp_path / "runtime"
    watch = tmp_path / "watch"
    watch.mkdir()
    bundle = synthetic_p2.build_parts_normal(tmp_path)
    shutil.copyfile(bundle["files"]["workbook"], watch / "same.xlsx")
    group = FakeFeishuGroup()
    ask = {"action": "ask_business", "question": "请确认目的国", "fields": ["destination"]}
    clarify = {**ask, "question": "请确认 COG 或 COD"}

    def declare():
        state = json.loads((ticket / "workflow.json").read_text(encoding="utf-8"))
        confirmations, issues = qa.extract_confirmations(
            ticket, current_input_revision=revision, current_manifest_digest=state["manifest_digest"]
        )
        assert not issues
        answer, = confirmations.values()
        declaration = json.loads(
            json.dumps(bundle["expected_declaration"])
            .replace('"f1"', json.dumps(entries[0]["file_id"]))
            .replace('"rev-1"', json.dumps(revision))
        )
        declaration.update(ticket_id=ticket.name, confirmations=[answer])
        declaration["destination"] = {
            "value": "COD", "name": answer["name"], "evidence": [synthetic_p2._confirm_atom(answer)]
        }
        return declaration

    runner = ScriptedRunner([ask, clarify, declare, declare, pass_verdict(bundle)])
    policy = channels.V2DeliveryPolicy(
        fixed_mail_recipient="operator@example.com", sending_enabled=True, dry_run=False,
    )

    def cycle():
        instance = daemon.build_v2_daemon(
            root, local_input=watch, runner=runner, policy=policy, feishu_group_client=group,
        )
        with ops.task_lock(root, daemon.CONSUMER_LOCK):
            return instance.run_cycle()["heartbeat"]

    cycle()
    ticket, = (path for path in root.glob("local-*") if path.is_dir())
    entries, revision = channels.build_ticket_manifest(ticket, ticket_id=ticket.name)
    bundle["ticket_id"] = ticket.name
    for row in bundle["expected_rows"]:
        row["destination"] = "COD"
    register(p2_harness, bundle)
    assert len(runner.calls) == len(group.sent) == 1
    group.reply("刚果", parent_id=group.sent[0][1])
    cycle()
    cycle()
    assert len(runner.calls) == len(group.sent) == 2
    group.reply("COD", parent_id=group.sent[1][1])
    heartbeat = cycle()
    assert heartbeat["last_cycle"]["result"] == "ok"
    state = json.loads((ticket / "workflow.json").read_text(encoding="utf-8"))
    assert state["stage"] == "complete", state.get("blocked")
    assert state["readback_reports"]["parts_ledger"]["ok"]
    assert state["submission"]["destination"]["value"] == "COD"
    assert (ticket / "output" / "delivery.json").is_file()  # Target unverified: parked.


def test_a4_12_tickets_prescan_first_anti_starvation_and_zero_sdk_waits(p2_harness, tmp_path):
    root = tmp_path / "root"
    group = FakeFeishuGroup()
    bundles: dict[str, dict] = {}

    # 12 synthetic parts tickets: 2 long-waiting + 10 continuing/new arrivals.
    for i in range(12):
        bundles[i] = make_ticket(root, p2_harness, i, staged_at=1_700_000_000 + i)

    decl0 = bundles[0]["expected_declaration"]
    ask = {"action": "ask_business", "question": "请确认目的国三字码",
           "fields": ["destination"], "reason": "ambiguous"}
    ready = {"action": "ready_to_generate", "summary": "ready"}

    # Shared runner: tickets 0 and 1 park on prescan; all others prescan -> ready
    # then complete generate + blind + compare.
    class FleetRunner:
        def __init__(self):
            self.calls: list[dict] = []
            self._sessions: dict[str, int] = {}
            self._counts: dict[str, int] = {}
            self._gen_session: dict[str, str] = {}

        async def __call__(self, cwd, prompt, resume=None, run_python=None, **kwargs):
            assert run_python("print('ok')")["ok"] is True
            role = Path(cwd).name
            ticket_id = Path(cwd).parents[1].name
            if ticket_id not in self._counts:
                self._counts[ticket_id] = 0
            self._counts[ticket_id] += 1
            if resume is None:
                self._sessions[role] = self._sessions.get(role, 0) + 1
                session = f"{ticket_id}-{role}-{self._sessions[role]}"
                if role == "generator":
                    self._gen_session[ticket_id] = session
            else:
                session = resume
            count = self._counts[ticket_id]
            if ticket_id in ("om_t00", "om_t01") and count == 1:
                payload = ask
            else:
                bundle = bundles[int(ticket_id[-2:])]
                decl = bundle["expected_declaration"]
                sequence = [ready, decl, decl, pass_verdict(bundle)]
                payload = sequence[min(count - 1, len(sequence) - 1)]
            self.calls.append({"ticket_id": ticket_id, "role": role, "resume": resume})
            return {
                "session_id": session,
                "text": json.dumps(payload, ensure_ascii=False),
                "observed_responses": 1,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }

    runner = FleetRunner()
    delivered: list[str] = []

    def on_ready(ticket_dir: Path, _result: dict) -> None:
        delivered.append(ticket_dir.name)

    conf_map = {bundle["ticket_id"]: bundle["confirmations"] for bundle in bundles.values()}
    scheduler1 = scheduler.SerialScheduler(
        root, runner=runner, client=group, confirmations=conf_map,
        max_consecutive_prescans=3, on_ready=on_ready,
    )

    # Step 1 & 2: earliest new tickets prescan first and ask business early.
    s1 = scheduler1.run_next()
    s2 = scheduler1.run_next()
    assert (s1["ticket_id"], s1["status"]) == ("om_t00", "waiting_business")
    assert (s2["ticket_id"], s2["status"]) == ("om_t01", "waiting_business")
    assert len(group.sent) == 2
    assert s1["role"] == "generator"

    # Step 3: third prescan reaches max_consecutive_prescans = 3.
    s3 = scheduler1.run_next()
    assert (s3["ticket_id"], s3["status"]) == ("om_t02", "prescanned")
    state3 = json.loads((root / "scheduler-state.json").read_text(encoding="utf-8"))
    assert state3["consecutive_prescans"] == 3

    # Step 4: despite new unprescanned tickets waiting, anti-starvation picks
    # the oldest continuable ticket (om_t02) and resets consecutive_prescans.
    s4 = scheduler1.run_next()
    assert s4["ticket_id"] == "om_t02"
    assert s4["status"] == "complete"
    assert s4["kind"] == "continuable"
    state4 = json.loads((root / "scheduler-state.json").read_text(encoding="utf-8"))
    assert state4["consecutive_prescans"] == 0

    # Restart the scheduler and rescan repeatedly: waiting tickets start zero SDK.
    for _ in range(3):
        restarted = scheduler.SerialScheduler(
            root, runner=runner, client=group, confirmations=conf_map,
            max_consecutive_prescans=3, on_ready=on_ready,
        )
        summary = restarted.run_cycle(max_steps=0, collect=False)
        assert summary["executed"] == 0
        runnable_ids = {item["ticket_id"] for item in restarted.runnable_tickets()}
        assert "om_t00" not in runnable_ids and "om_t01" not in runnable_ids
    assert [c for c in runner.calls if c["ticket_id"] in ("om_t00", "om_t01")][0] == runner.calls[0]
    assert sum(1 for c in runner.calls if c["ticket_id"] in ("om_t00", "om_t01")) == 2

    # Run the rest of the fleet to completion across restarts.
    order: list[str] = []
    for round_no in range(30):
        current = scheduler.SerialScheduler(
            root, runner=runner, client=group, confirmations=conf_map,
            max_consecutive_prescans=3, on_ready=on_ready,
        )
        step = current.run_next()
        if step is None:
            break
        order.append(step["ticket_id"])
        assert current.max_concurrency_observed == 1

    # om_t02 already completed at step 4 above; the loop completes om_t03..om_t11.
    assert set(order) == {f"om_t{i:02d}" for i in range(3, 12)}
    assert set(delivered) == {f"om_t{i:02d}" for i in range(2, 12)}

    # Every completed ticket mirrored done.json and cleared processing.json;
    # waiting tickets never created done.json or nested .locks/.
    for i in range(12):
        ticket_dir = root / f"om_t{i:02d}"
        assert not (ticket_dir / "processing.json").exists()
        assert not (ticket_dir / ".locks").exists()
        if i in (0, 1):
            assert not (ticket_dir / "done.json").exists()
        else:
            done = json.loads((ticket_dir / "done.json").read_text(encoding="utf-8"))
            assert done["status"] == "ready"
            assert (ticket_dir / "output" / "配件导入模板.xlsx").exists() or list((ticket_dir / "output").glob("*.xlsx"))

    # Deliver one waiting ticket's reply -> only that ticket's generator resumes.
    q0 = qa._read_journal(qa.journal_path(root / "om_t00"))["entries"][0]
    group.reply("COD", parent_id=q0["message_id"])
    qa.collect_and_route_replies(group, root, [group.messages[-1]])
    resumed = scheduler1.run_next()
    assert resumed["ticket_id"] == "om_t00"
    assert resumed["status"] == "complete", resumed["result"].get("issues") or resumed["result"].get("detail")
    assert (root / ".locks" / "v2-daemon-consumer.lock").exists()


def test_busy_ticket_and_mail_subtask_lock_do_not_block_queue(p2_harness, tmp_path):
    root = tmp_path / "root"
    # One standalone local ticket held by another process, one mail-group
    # subtask held by another process, and one free Feishu ticket.
    busy_bundle = make_ticket(root, p2_harness, 0, staged_at=1)
    (root / "om_t00" / "ticket.json").write_text(json.dumps({"staged_at": 100}), encoding="utf-8")
    free_bundle = make_ticket(root, p2_harness, 1, staged_at=200)
    (root / "om_t01" / "ticket.json").write_text(json.dumps({"staged_at": 200}), encoding="utf-8")

    mail_dir = root / "mail-group1"
    sub_dir = mail_dir / "subtasks" / "t1"
    sub_dir.mkdir(parents=True)
    (sub_dir / "input").mkdir(parents=True)
    (mail_dir / "group.json").write_text(json.dumps({"staged_at": 50}), encoding="utf-8")
    mail_src = root / "src_mail"
    mail_src.mkdir(parents=True, exist_ok=True)
    mail_bundle = synthetic_p2.build_parts_normal(mail_src)
    mail_bundle["ticket_id"] = "t1"
    mail_bundle["expected_declaration"]["ticket_id"] = "t1"
    mail_bundle["manifest"][0]["ticket_id"] = "t1"
    mail_bundle["confirmations"][next(iter(mail_bundle["confirmations"]))]["ticket_id"] = "t1"
    shutil.copyfile(mail_bundle["files"]["workbook"], sub_dir / "input" / "parts.xlsx")
    register(p2_harness, mail_bundle)

    bundle_by_id = {"om_t00": busy_bundle, "om_t01": free_bundle, "t1": mail_bundle}

    class TicketRunner:
        def __init__(self):
            self.counts: dict[str, int] = {}
            self.calls: list[str] = []

        async def __call__(self, cwd, prompt, resume=None, run_python=None, **kwargs):
            ticket_id = Path(cwd).parents[1].name
            self.counts[ticket_id] = self.counts.get(ticket_id, 0) + 1
            self.calls.append(ticket_id)
            bundle = bundle_by_id[ticket_id]
            sequence = [
                {"action": "ready_to_generate"}, bundle["expected_declaration"],
                bundle["expected_declaration"], pass_verdict(bundle),
            ]
            payload = sequence[min(self.counts[ticket_id] - 1, len(sequence) - 1)]
            return {
                "session_id": resume or f"sess-{ticket_id}-{self.counts[ticket_id]}",
                "text": json.dumps(payload, ensure_ascii=False),
                "observed_responses": 1,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }

    runner = TicketRunner()
    sched = scheduler.SerialScheduler(root, runner=runner, confirmations={
        "om_t00": busy_bundle["confirmations"],
        "om_t01": free_bundle["confirmations"],
        "t1": mail_bundle["confirmations"],
    })

    with ops.task_lock(root, "om_t00"), ops.task_lock(root, "mail-group1"):
        step = sched.run_next()
        assert step is not None and step["ticket_id"] == "om_t01"
        assert step["status"] == "prescanned"
        step_done = sched.run_next()
        assert step_done is not None and step_done["ticket_id"] == "om_t01"
        assert step_done["status"] == "complete"
    busy_events = events.read(root / "om_t00")
    mail_events = events.read(mail_dir)
    assert any(item["type"] == "v2_ticket_busy" for item in busy_events)
    assert any(item["type"] == "v2_ticket_busy" for item in mail_events)

    # Release locks -> subtask now runs under the parent mail-group lock without
    # creating nested locks.
    sub_steps = []
    for _ in range(8):
        step = sched.run_next()
        if step is None:
            break
        sub_steps.append(step)
        if step["ticket_id"] == "t1" and step["status"] == "complete":
            break
    assert [s["ticket_id"] for s in sub_steps if s["ticket_id"] == "t1"] == ["t1", "t1"]
    assert sub_steps[-1]["status"] == "complete", sub_steps[-1]["result"].get("issues") or sub_steps[-1]["result"].get("detail")
    assert not (sub_dir / ".locks").exists()


def test_second_consumer_rejected_and_retry_backoff_zero_sdk(p2_harness, tmp_path):
    root = tmp_path / "root"
    bundle = make_ticket(root, p2_harness, 0, staged_at=1)
    ops._write_json(root / "om_t00" / "retry.json", {
        "attempts": 1, "next_at": time.time() + 3600, "last_error": "network",
    })
    runner = ScriptedRunner([bundle["expected_declaration"]])
    first = scheduler.SerialScheduler(root, runner=runner)
    with first.hold_consumer_lock():
        second = scheduler.SerialScheduler(root, runner=runner)
        with pytest.raises(scheduler.ConsumerLockError):
            second.run_next()
    assert runner.calls == []

    # Backoff still active: run_cycle executes nothing.
    summary = first.run_cycle(max_steps=5)
    assert summary["executed"] == 0
    assert runner.calls == []
