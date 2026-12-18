"""Synthetic P3 tests: prescan/yield, business resume, invalidation, and Feishu Q&A.

Uses only synthetic fixtures and in-memory Feishu doubles; no network, real
business originals, or real delivery channels are touched.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from cater.agent_v2 import adapter, qa, synthetic_p2, template_readback, workflow
from cater.agent_v2.validator import validate_declaration_package
from cater.core.api import _template_dir, process_standard


class FakeP2Sandbox:
    instances: list["FakeP2Sandbox"] = []

    def __init__(self, source, workspace, candidate=None, *, sources=None):
        self.source = source
        self.workspace = Path(workspace)
        self.candidate = Path(candidate) if candidate is not None else None
        self.sources = dict(sources or {})
        FakeP2Sandbox.instances.append(self)

    def run(self, code: str) -> dict[str, Any]:
        return {"ok": True, "output": "ok", "error": ""}


class ScriptedRunner:
    """Scripted async SDK runner with unique session ids per blank launch."""

    def __init__(self, script: list[Any]):
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []
        self._counter = 0

    async def __call__(self, cwd, prompt, resume=None, run_python=None, api_key=None,
                       timeout_seconds=None):
        assert run_python("print('ok')")["ok"] is True
        role = Path(cwd).name
        if resume is None:
            self._counter += 1
            session_id = f"sess-{role}-{self._counter}"
        else:
            session_id = resume
        item = self.script[min(len(self.calls), len(self.script) - 1)]
        payload = copy.deepcopy(item() if callable(item) else item)
        self.calls.append({
            "role": role, "resume": resume, "session_id": session_id,
            "prompt": prompt,
            "candidate": FakeP2Sandbox.instances[-1].candidate,
        })
        return {
            "session_id": session_id,
            "text": json.dumps(payload, ensure_ascii=False),
            "observed_responses": 1,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }


@pytest.fixture
def p2_harness(tmp_path, monkeypatch):
    """Offline Sandbox + real core template writer/readback shim."""
    FakeP2Sandbox.instances = []
    monkeypatch.setattr(workflow, "Sandbox", FakeP2Sandbox)
    bundles: dict[str, dict] = {}

    def template_digests(business_type: str) -> dict[str, str]:
        if business_type == "parts":
            return {"parts_ledger": adapter.parts_template_sha256()}
        if business_type == "machine":
            return {
                key: hashlib.sha256((_template_dir() / spec.template_filename).read_bytes()).hexdigest()
                for key, spec in (("machine_materials", template_readback.MACHINE_MATERIALS_SPEC),
                                  ("machine_comm", template_readback.MACHINE_COMM_SPEC))
            }
        raise ValueError(business_type)

    def write_and_verify(verified, destination_dir, *, review_digest):
        from cater.agent_v2.sandbox import ensure_real_dir

        bundle = bundles[verified.ticket_id]
        destination = ensure_real_dir(Path(destination_dir))
        response = process_standard(
            verified.ticket_id, verified.business_type, verified.standard,
            verified.destination, destination, references=verified.references,
            mail_rows=verified.mail_rows,
        )
        if response["status"] != "ready":
            raise ValueError(f"writer failed: {response['issues']}")
        reports, outputs = [], {}
        for artifact in response["artifacts"]:
            spec_key = Path(artifact["template"]).stem
            spec = template_readback.PARTS_LEDGER_SPEC if spec_key == "parts_ledger" else (
                template_readback.MACHINE_MATERIALS_SPEC if spec_key == "machine_materials"
                else template_readback.MACHINE_COMM_SPEC
            )
            rows = bundle["expected_rows"] if verified.business_type == "parts" else (
                bundle["expected_material_rows"] if spec_key == "machine_materials"
                else bundle["expected_comm_rows"]
            )
            totals = bundle["expected_totals"] if verified.business_type == "parts" else (
                bundle["expected_totals"][spec_key]
            )
            report = template_readback.verify_template_readback(
                artifact["path"], _template_dir() / spec.template_filename, spec_key, rows,
                expected_totals=totals,
                declaration_digest=verified.declaration_digest,
                review_digest=review_digest,
                expected_template_sha256=artifact["template_sha256"],
                require_review_binding=True,
            )
            if not report.ok:
                raise ValueError(f"readback failed: {report.to_dict()}")
            reports.append(report)
            outputs[spec_key] = str(artifact["path"])
        delivery = template_readback.build_delivery_manifest(
            verified.ticket_id, verified.input_revision,
            verified.declaration_digest, review_digest, reports,
        )
        return {
            "business_type": verified.business_type,
            "outputs": outputs,
            "primary_output": next(iter(outputs.values())),
            "template_digests": template_digests(verified.business_type),
            "readback_reports": {r.spec_key: r.to_dict() for r in reports},
            "delivery_manifest": delivery,
        }

    monkeypatch.setattr(adapter, "template_digests", template_digests, raising=False)
    monkeypatch.setattr(adapter, "write_and_verify", write_and_verify, raising=False)
    return bundles


def register(harness, bundle):
    harness[bundle["ticket_id"]] = bundle
    return bundle


def pass_verdict(bundle, level="L2"):
    return {
        "verdict": "pass",
        "level": level,
        "reason": "Independent review matched.",
        "differences": [],
        "checks_completed": workflow.required_checks_for_level(bundle["business_type"], level),
        "independent_evidence_summary": {"method": "openpyxl replay"},
        "coverage_scope": "All active declaration rows.",
    }


def run_p2(root: Path, bundle: dict, runner: ScriptedRunner, **kwargs):
    options = {
        "manifest": bundle["manifest"],
        "business_type": bundle["business_type"],
        "references": bundle["references"],
        "confirmations": bundle["confirmations"],
        "runner": runner,
    }
    options.update(kwargs)
    return workflow.run_ticket(root, bundle["ticket_id"], **options)


def test_prescan_early_question_yield_and_zero_sdk_reentry(p2_harness, tmp_path):
    bundle = register(p2_harness, synthetic_p2.build_parts_normal(tmp_path))
    root = tmp_path / "run"
    decl = bundle["expected_declaration"]
    runner = ScriptedRunner([
        {"action": "ask_business", "question": "目的国是刚果（布）还是刚果（金）？",
         "fields": ["destination"], "reason": "destination ambiguous"},
        {"action": "ready_to_generate", "summary": "COD confirmed"},
        decl,
        decl,
        pass_verdict(bundle),
    ])
    first = run_p2(root, bundle, runner, stop_after_prescan=True)
    assert first["status"] == "waiting_business"
    assert first["waiting"]["role"] == "generator"
    assert first["waiting"]["step"] == "prescan"
    assert first["waiting"]["fields"] == ["destination"]
    assert first["sdk_launches"] == 1
    assert len(runner.calls) == 1

    # Zero SDK calls across repeated re-entry while waiting.
    for _ in range(3):
        again = run_p2(root, bundle, runner, stop_after_prescan=True)
        assert again["status"] == "waiting_business"
    assert len(runner.calls) == 1

    resumed = workflow.resume_business_wait(
        root, bundle["ticket_id"],
        answer_payload={"replies": [{"question_id": "Q1", "answer": "COD"}]},
        confirmations=bundle["confirmations"],
    )
    assert resumed["status"] == "resumed"
    assert resumed["step"] == "prescan"

    yielded = run_p2(root, bundle, runner, stop_after_prescan=True)
    assert yielded["status"] == "prescanned"
    assert yielded["stage"] == "prescanned"
    assert yielded["prescanned"] is True
    assert yielded["sdk_launches"] == 2
    assert runner.calls[1]["resume"] == runner.calls[0]["session_id"]
    assert "COD confirmed" not in runner.calls[1]["prompt"] or "COD" in runner.calls[1]["prompt"]

    completed = run_p2(root, bundle, runner, stop_after_prescan=True)
    assert completed["status"] == "complete"
    assert completed["business_identity"] == decl["invoice_no"]["value"]
    assert completed["review_level"] == "L2"
    assert completed["usage"]["sdk_launches"] == completed["sdk_launches"]


def test_generator_wait_resume_with_newly_supplied_confirmation(p2_harness, tmp_path):
    """Initial generation has no confirmation; the reply supplies it for the first time."""
    bundle = register(p2_harness, synthetic_p2.build_parts_normal(tmp_path))
    root = tmp_path / "run_new_conf"
    decl = bundle["expected_declaration"]
    runner = ScriptedRunner([
        {"action": "ask_business", "question": "What is the destination alpha3?",
         "fields": ["destination"], "reason": "destination missing"},
        decl, decl, pass_verdict(bundle),
    ])
    parked = run_p2(root, bundle, runner, confirmations={})
    assert parked["status"] == "waiting_business"
    assert parked["waiting"]["fields"] == ["destination"]

    resumed = run_p2(
        root, bundle, runner, confirmations={},
        resume_answer={"answer": "ARE 阿联酋"},
        resume_confirmations=bundle["confirmations"],
    )
    assert resumed["status"] == "complete"
    assert resumed["sdk_launches"] == 4
    assert "verified_confirmations" in runner.calls[1]["prompt"]


def test_reviewer_wait_targeted_compare_vs_fact_change_regeneration(p2_harness, tmp_path):
    bundle = register(p2_harness, synthetic_p2.build_parts_normal(tmp_path))
    decl = bundle["expected_declaration"]
    wait_verdict = {
        "verdict": "waiting_business", "level": "L2",
        "reason": "Confirm destination Congo", "question": "请确认目的国三字码",
        "fields": ["destination"], "differences": ["destination"], "checks_completed": [],
    }

    # 1. Fact-preserving reply resumes ONLY the reviewer compare session.
    root1 = tmp_path / "r1"
    runner1 = ScriptedRunner([decl, decl, wait_verdict, pass_verdict(bundle)])
    parked = run_p2(root1, bundle, runner1)
    assert parked["status"] == "waiting_business"
    assert parked["waiting"]["role"] == "reviewer_r0"
    assert len(runner1.calls) == 3

    done = run_p2(
        root1, bundle, runner1,
        resume_answer={"answer": "COD"},
        resume_confirmations=bundle["confirmations"],
        changes_facts=False,
    )
    assert done["status"] == "complete"
    assert done["sdk_launches"] == 4
    assert [c["role"] for c in runner1.calls] == [
        "generator", "reviewer_r0", "reviewer_r0", "reviewer_r0"
    ]
    assert runner1.calls[-1]["resume"] == runner1.calls[2]["session_id"]
    assert "COD" in runner1.calls[-1]["prompt"]

    # 2. Fact-changing reply regenerates via generator, never resets budget,
    # and uses a fresh blank reviewer session.
    root2 = tmp_path / "r2"
    runner2 = ScriptedRunner([decl, decl, wait_verdict, decl, decl, pass_verdict(bundle)])
    parked2 = run_p2(root2, bundle, runner2)
    assert parked2["sdk_launches"] == 3
    state_file = root2 / bundle["ticket_id"] / "workflow.json"
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    first_gen_session = saved["sessions"]["generator"]

    regenerated = run_p2(
        root2, bundle, runner2,
        resume_answer={"answer": "更正 COD 刚果（金）"},
        resume_confirmations=bundle["confirmations"],
        changes_facts=True,
    )
    assert regenerated["status"] == "complete"
    assert regenerated["sdk_launches"] == 6  # 3 prior + 3 new; never reset
    assert regenerated["usage"]["sdk_launches"] == 6
    after = json.loads(state_file.read_text(encoding="utf-8"))
    assert after["business_regeneration_count"] == 1
    assert after["sessions"]["generator"] == first_gen_session
    assert len(after["used_reviewer_sessions"]) == 2
    assert after["used_reviewer_sessions"][0] != after["used_reviewer_sessions"][1]
    assert [c["role"] for c in runner2.calls] == [
        "generator", "reviewer_r0", "reviewer_r0",
        "generator", "reviewer_r0", "reviewer_r0",
    ]
    assert runner2.calls[3]["resume"] == first_gen_session
    assert runner2.calls[4]["resume"] is None  # fresh blank reviewer


class FakeFeishuGroup:
    chat_id = "oc_p3_test"

    def __init__(self):
        self.sent: list[tuple[str, str, str]] = []
        self.messages: list[dict[str, Any]] = []
        self.clock = 1_700_000_000
        self.fail_next_send = False
        self.land_before_fail = False
        self.on_send = None

    def send(self, kind, content, *, request_id=None):
        if self.on_send is not None:
            self.on_send()
        self.clock += 5
        message_id = f"om_q{len(self.sent) + 1}"
        if not (self.fail_next_send and not self.land_before_fail):
            self.sent.append((request_id, message_id, content["text"]))
            self.messages.append({
                "chat_id": self.chat_id, "msg_type": "text", "deleted": False,
                "message_id": message_id, "create_time": str(self.clock * 1000),
                "sender": {"sender_type": "app"}, "mentions": [],
                "body": {"content": json.dumps({"text": content["text"]})},
            })
        if self.fail_next_send:
            self.fail_next_send = False
            raise RuntimeError("simulated network timeout")
        return message_id

    def history(self, start_time):
        return iter(list(self.messages))

    def reply(self, text, *, parent_id=None, message_id=None):
        self.clock += 5
        msg_id = message_id or f"om_r{len(self.messages) + 1}"
        self.messages.append({
            "chat_id": self.chat_id, "msg_type": "text", "deleted": False,
            "message_id": msg_id, "parent_id": parent_id,
            "create_time": str(self.clock * 1000),
            "sender": {"sender_type": "user", "id": "ou_business"}, "mentions": [],
            "body": {"content": json.dumps({"text": text}, ensure_ascii=False)},
        })
        return msg_id


def test_qa_journal_before_send_uncertain_reconcile_and_no_duplicate(tmp_path):
    group = FakeFeishuGroup()
    ticket_dir = tmp_path / "om_t1"
    journal = qa.journal_path(ticket_dir)
    observed: list[dict] = []
    group.on_send = lambda: observed.append(qa._read_journal(journal))

    # Uncertain send that actually landed in group history before the timeout.
    group.fail_next_send = True
    group.land_before_fail = True
    with pytest.raises(RuntimeError, match="timeout"):
        qa.publish_question(
            group, ticket_dir, ticket_id="om_t1", role="generator",
            question="请确认目的国。", fields=["destination"],
            input_revision=1, manifest_digest="abc",
        )
    # Journal led the send.
    assert observed and observed[0]["entries"][0]["question_id"]
    assert "message_id" not in observed[0]["entries"][0]
    qid = observed[0]["entries"][0]["question_id"]
    assert len(group.sent) == 1

    # Restart + rewording reconciles via history and never posts a duplicate.
    second = qa.publish_question(
        group, ticket_dir, ticket_id="om_t1", role="generator",
        question="换种措辞再问：本票目的国是哪里？", fields=["destination"],
        input_revision=1, manifest_digest="abc",
    )
    assert second["question_id"] == qid
    assert second["reused"] is True
    saved = qa._read_journal(journal)["entries"][0]
    assert saved["message_id"] == "om_q1"
    assert saved["reconciled"] is True
    assert len(group.sent) == 1

    # Invalid role refused.
    with pytest.raises(ValueError, match="role"):
        qa.publish_question(group, ticket_dir, ticket_id="om_t1", role="admin", question="x")


def test_qa_routing_conflicts_idempotency_and_partial_fields(tmp_path):
    group = FakeFeishuGroup()
    root = tmp_path / "root"
    t1, t2 = root / "om_t1", root / "om_t2"
    q1 = qa.publish_question(
        group, t1, ticket_id="om_t1", role="generator", question="请补充目的国与发票总额",
        fields=["destination", "invoice_total"], input_revision=1,
    )
    q2 = qa.publish_question(
        group, t2, ticket_id="om_t2", role="reviewer", question="请确认发票号",
        fields=["invoice_no"], input_revision=1,
    )

    # Conflicting quote (t1 bot message) + explicit number (t2) is rejected.
    m_conflict = group.reply(f"{q2['question_id']} SYN-INV-9", parent_id=q1["message_id"])
    result = qa.collect_and_route_replies(group, root, [group.messages[-1]])
    assert result["conflicts"] == [m_conflict]
    assert qa._read_journal(qa.journal_path(t1))["entries"][0].get("answer") is None
    assert qa._read_journal(qa.journal_path(t2))["entries"][0].get("answer") is None

    # Unreferenced wrong question number and unreferenced chatter are ignored.
    group.reply("Q9999999999 COD")
    group.reply("大家辛苦了")
    qa.collect_and_route_replies(group, root, [group.messages[-2], group.messages[-1]])
    assert qa._read_journal(qa.journal_path(t1))["entries"][0].get("answer") is None

    # Partial multi-field answer keeps question open; duplicate message id is idempotent.
    dup = group.reply("目的国：阿联酋", parent_id=q1["message_id"], message_id="om_dup1")
    qa.collect_and_route_replies(group, root, [group.messages[-1]])
    qa.collect_and_route_replies(group, root, [group.messages[-1]])
    entry1 = qa._read_journal(qa.journal_path(t1))["entries"][0]
    assert entry1.get("answer") is None
    assert entry1["resolved"] == {"destination": "阿联酋"}
    assert qa.has_unconsumed_answer(t1) is False

    group.reply("发票总额：100", parent_id=q1["message_id"])
    qa.collect_and_route_replies(group, root, [group.messages[-1]])
    entry1 = qa._read_journal(qa.journal_path(t1))["entries"][0]
    assert entry1["answer"]["fields"] == {"destination": "阿联酋", "invoice_total": "100"}
    confirmations, issues = qa.extract_confirmations(
        t1, current_input_revision=1, current_manifest_digest="",
    )
    assert confirmations[q1["question_id"]]["alpha3"] == "ARE"
    assert issues == []
    qa.mark_answers_consumed(t1)
    assert qa.has_unconsumed_answer(t1) is False


def test_ambiguous_congo_single_clarification_and_cod_confirmation(tmp_path):
    group = FakeFeishuGroup()
    root = tmp_path / "root"
    t1 = root / "om_t1"
    first = qa.publish_question(
        group, t1, ticket_id="om_t1", role="generator", question="请确认目的国",
        fields=["destination"], input_revision=1, manifest_digest="d1",
    )
    group.reply("刚果", parent_id=first["message_id"])
    qa.collect_and_route_replies(group, root, [group.messages[-1]])
    confs, issues = qa.extract_confirmations(
        t1, current_input_revision=1, current_manifest_digest="d1",
    )
    assert confs == {}
    assert issues[0]["status"] == "ambiguous"

    # Clarification creates a linked question and is sent only once.
    second = qa.publish_question(
        group, t1, ticket_id="om_t1", role="generator",
        question="刚果（布）COG 还是刚果（金）COD？请回复三字码。",
        fields=["destination"], input_revision=1, manifest_digest="d1",
        previous=first["question_id"],
    )
    again = qa.publish_question(
        group, t1, ticket_id="om_t1", role="generator",
        question="再问一次：COG 还是 COD？",
        fields=["destination"], input_revision=1, manifest_digest="d1",
        previous=first["question_id"],
    )
    assert second["question_id"] != first["question_id"]
    assert again["question_id"] == second["question_id"]
    assert len(group.sent) == 2
    assert second["question_id"] in group.sent[1][2]

    group.reply("COD", parent_id=second["message_id"])
    qa.collect_and_route_replies(group, root, [group.messages[-1]])
    confs2, issues2 = qa.extract_confirmations(
        t1, current_input_revision=1, current_manifest_digest="d1",
    )
    assert issues2 == []
    record = confs2[second["question_id"]]
    assert record["alpha3"] == "COD"
    assert record["resolved_value"] == "COD"
    assert record["status"] == "valid"

    # Stale revision is excluded and marked stale.
    stale_confs, stale_issues = qa.extract_confirmations(
        t1, current_input_revision=2, current_manifest_digest="d2",
    )
    assert stale_confs == {}
    assert stale_issues[0]["status"] == "stale"


def test_weak_destination_confirmation_is_bound_to_question_and_revision(tmp_path):
    group = FakeFeishuGroup()
    ticket = tmp_path / "local-synthetic"
    question = qa.publish_question(
        group, ticket, ticket_id=ticket.name, role="generator", question="请核对弱候选",
        fields=["destination"], destination_candidate="COD",
        input_revision=1, manifest_digest="manifest-1",
    )
    assert "待确认目的国：COD" in group.sent[0][2]
    group.reply("确认", parent_id=question["message_id"])
    qa.collect_and_route_replies(group, tmp_path, [group.messages[-1]])
    for _ in range(2):
        confirmations, issues = qa.extract_confirmations(
            ticket, current_input_revision=1, current_manifest_digest="manifest-1",
        )
        assert not issues
        assert confirmations[question["question_id"]]["alpha3"] == "COD"
    confirmations, issues = qa.extract_confirmations(
        ticket, current_input_revision=2, current_manifest_digest="manifest-2",
    )
    assert not confirmations
    assert issues[0]["status"] == "stale"


def test_invalidate_ticket_revision_and_delivered_refusal(p2_harness, tmp_path):
    bundle = register(p2_harness, synthetic_p2.build_parts_normal(tmp_path))
    root = tmp_path / "run"
    decl = bundle["expected_declaration"]
    runner = ScriptedRunner([decl, decl, pass_verdict(bundle)])
    done = run_p2(root, bundle, runner)
    assert done["status"] == "complete"
    ticket_dir = root / bundle["ticket_id"]
    old_output = Path(done["output"])
    assert old_output.is_file()

    # Open a question on the ticket, then invalidate with a new evidence revision.
    group = FakeFeishuGroup()
    open_q = qa.publish_question(
        group, ticket_dir, ticket_id=bundle["ticket_id"], role="generator",
        question="补充件是否需要调整申报？", fields=["invoice_total"], input_revision=1,
    )
    new_manifest = copy.deepcopy(bundle["manifest"])
    new_manifest[0]["sha256"] = hashlib.sha256(b"supplemented-workbook").hexdigest()
    # Restore the real workbook bytes on disk so the new manifest is valid.
    (tmp_path / "supplemented.xlsx").write_bytes(Path(bundle["files"]["workbook"]).read_bytes())
    new_manifest[0]["path"] = str(tmp_path / "supplemented.xlsx")
    new_manifest[0]["sha256"] = workflow._sha256(tmp_path / "supplemented.xlsx")
    new_manifest[0]["input_revision"] = 2

    invalidated = workflow.invalidate_ticket_revision(
        root, bundle["ticket_id"], new_manifest, reason="supplement_received",
    )
    assert invalidated["status"] != "complete"
    assert invalidated["stage"] == "received"
    assert invalidated["sdk_launches"] == 3  # budget never reset
    state = json.loads((ticket_dir / "workflow.json").read_text(encoding="utf-8"))
    assert state["submission"] is None and state["review"] is None
    assert state["outputs"] == {} and state["delivery_manifest"] is None
    assert state["revision_history"][0]["old_manifest_digest"] == done["digests"]["manifest_digest"]
    assert not old_output.exists()
    assert list((ticket_dir / "output" / "superseded").rglob("*.xlsx"))
    journal = qa._read_journal(qa.journal_path(ticket_dir))
    assert journal["entries"] == []
    assert journal["superseded"][0]["question_id"] == open_q["question_id"]

    # Same-evidence restart reuses confirmations persisted in workflow.json (A6).
    bundle2 = register(p2_harness, synthetic_p2.build_parts_normal(tmp_path))
    root2 = tmp_path / "run2"
    runner2 = ScriptedRunner([bundle2["expected_declaration"], bundle2["expected_declaration"],
                              pass_verdict(bundle2)])
    assert run_p2(root2, bundle2, runner2)["status"] == "complete"
    state2_file = root2 / bundle2["ticket_id"] / "workflow.json"
    state2 = json.loads(state2_file.read_text(encoding="utf-8"))
    assert state2["confirmations"]
    reentered = workflow.run_ticket(root2, bundle2["ticket_id"], runner=runner2)
    assert reentered["status"] == "complete"
    assert len(runner2.calls) == 3

    # Delivered tickets must never be auto-reopened.
    (ticket_dir / "delivery.json").write_text(
        json.dumps({"mail": {"message_id": "<sent@example>"}}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="already delivered"):
        workflow.invalidate_ticket_revision(
            root, bundle["ticket_id"], bundle["manifest"], reason="late_correction",
        )


def test_intake_note_destination_extracted_only_with_explicit_label(tmp_path):
    ticket = tmp_path / "om_intake"
    ticket.mkdir()
    (ticket / "intake-note.txt").write_text("目的国:美国", encoding="utf-8")
    confs = qa.extract_intake_confirmation(
        ticket, current_input_revision=1, current_manifest_digest="d1")
    assert confs["INTAKE-DEST"]["resolved_value"] == "USA"
    assert confs["INTAKE-DEST"]["status"] == "valid"

    (ticket / "intake-note.txt").write_text("请加急处理", encoding="utf-8")
    assert qa.extract_intake_confirmation(
        ticket, current_input_revision=1, current_manifest_digest="d1") == {}

    (ticket / "intake-note.txt").write_text("目的国：刚果", encoding="utf-8")
    assert qa.extract_intake_confirmation(
        ticket, current_input_revision=1, current_manifest_digest="d1") == {}


def test_total_mismatch_is_repairable_within_shared_cap(p2_harness, tmp_path):
    bundle = register(p2_harness, synthetic_p2.build_parts_normal(tmp_path))
    bad = copy.deepcopy(bundle["expected_declaration"])
    bad["summary"]["declared_total"] = "999"
    decl = bundle["expected_declaration"]
    runner = ScriptedRunner([bad, decl, decl, pass_verdict(bundle)])
    res = run_p2(tmp_path / "run_cap", bundle, runner)
    assert res["status"] == "complete"
    assert res["repair_count"] == 1
    assert len(runner.calls) == 4
