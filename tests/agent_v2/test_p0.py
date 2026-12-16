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


def test_interrupted_run_blocks_restart(root):
    def interrupted(*_):
        raise TimeoutError

    with pytest.raises(TimeoutError):
        run_stage(root, "a", "extract", interrupted)
    assert run_stage(root, "a", "blind", interrupted)["reason"] == "unreconciled_run"
