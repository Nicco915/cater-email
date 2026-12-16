import json

import pytest

from cater.agent_v2.p0 import run_stage


@pytest.fixture
def root(tmp_path):
    for ticket in ("a", "b"):
        (tmp_path / ticket).mkdir()
    return tmp_path


def test_wait_resume_and_roles(root):
    calls = []

    def runner(cwd, prompt, resume, stage):
        calls.append((cwd, resume, stage))
        return {
            "session_id": resume or f"{cwd.parts[-3]}-{cwd.name}",
            "text": json.dumps({"destination": "COD" if stage == "resume" else "刚果"}),
            "observed_responses": 1,
            "usage": {"input_tokens": 10, "output_tokens": 1},
        }

    run_stage(root, "a", "extract", runner)
    for _ in range(3):
        assert run_stage(root, "a", "resume", runner) == {"status": "waiting"}
    assert len(calls) == 1
    run_stage(root, "b", "extract", runner)
    run_stage(root, "a", "resume", runner, answer="COD")
    assert calls[-1][1] == "a-generator"
    assert run_stage(root, "b", "resume", runner) == {"status": "waiting"}
    assert run_stage(root, "a", "compare", runner)["reason"] == "missing_blind"
    run_stage(root, "a", "blind", runner)
    assert calls[-1][1] is None
    run_stage(root, "a", "compare", runner)
    assert calls[-1][1] == "a-reviewer"


@pytest.mark.parametrize(("limits", "reason"), [
    ((1, 100), "response_budget"),
    ((100, 3), "cost_budget"),
])
def test_limits_persist_across_roles(root, limits, reason):
    def runner(*_):
        return {"session_id": "gen", "text": '{"destination":"刚果"}',
                "observed_responses": 1, "usage": {"input_tokens": 10, "output_tokens": 1}}

    def unexpected(*_):
        pytest.fail("budget admitted a new SDK run")

    run_stage(root, "a", "extract", runner, limits=limits)
    assert run_stage(root, "a", "blind", unexpected)["reason"] == reason
    assert run_stage(root, "a", "resume", unexpected, answer="COD")["reason"] == reason
    state = json.loads((root / "a" / "workflow.json").read_text())
    assert state["sdk_launches"] == 1


def test_interrupted_run_blocks_restart(root):
    def interrupted(*_):
        raise TimeoutError

    with pytest.raises(TimeoutError):
        run_stage(root, "a", "extract", interrupted)
    assert run_stage(root, "a", "blind", interrupted)["reason"] == "unreconciled_run"
    state = json.loads((root / "a" / "workflow.json").read_text())
    assert state["sdk_launches"] == 1
    assert state["pending"]["stage"] == "extract"


def _stage_result(stage, resume):
    destination = "COD" if stage == "resume" else "刚果"
    return {
        "session_id": resume or f"{stage}-session",
        "text": json.dumps({"destination": destination}),
        "observed_responses": 1,
        "usage": {"input_tokens": 10, "output_tokens": 1},
    }


def test_launch_cap_is_shared_and_waiting_consumes_nothing(root):
    calls = []

    def runner(cwd, prompt, resume, stage):
        calls.append((stage, resume))
        return _stage_result(stage, resume)

    assert run_stage(root, "a", "extract", runner, launch_limit=1)["status"] == "complete"
    for _ in range(3):
        assert run_stage(root, "a", "resume", runner) == {"status": "waiting"}
    state = json.loads((root / "a" / "workflow.json").read_text())
    assert state["sdk_launches"] == 1
    assert calls == [("extract", None)]
    resume = run_stage(root, "a", "resume", runner, answer="COD")
    review = run_stage(root, "a", "blind", runner)
    assert resume["reason"] == review["reason"] == "launch_cap"
    assert resume["detail"] == "SDK launch cap of 1 reached"
    assert calls == [("extract", None)]
    assert run_stage(root, "b", "extract", runner, launch_limit=1)["status"] == "complete"
    assert [stage for stage, _resume in calls] == ["extract", "extract"]


@pytest.mark.parametrize("reason", ["timeout", "network", "turn_cap"])
def test_settled_stop_reason_survives_restart_without_another_launch(root, reason):
    from cater.agent_v2.agent import SdkRunError

    calls = []

    def runner(*_):
        calls.append(reason)
        raise SdkRunError(
            f"Claude Agent SDK stopped: {reason}",
            reason=reason,
            result={"observed_responses": 1, "usage": {"output_tokens": 1}},
        )

    first = run_stage(root, "a", "extract", runner, launch_limit=3)
    assert first == {"status": "blocked", "reason": reason, "detail": f"Claude Agent SDK stopped: {reason}"}
    assert run_stage(root, "a", "blind", runner) == first
    assert run_stage(root, "a", "resume", runner, answer="COD") == first
    state = json.loads((root / "a" / "workflow.json").read_text())
    assert state["sdk_launches"] == 1
    assert state["pending"]["stop_reason"] == reason
    assert calls == [reason]


def test_launch_limit_rejects_negative(root):
    with pytest.raises(ValueError, match="Launch limit"):
        run_stage(root, "a", "extract", lambda *_: None, launch_limit=-1)
