"""Isolated synthetic-ticket acceptance driver for P0."""
import argparse
import asyncio
import json
import os
from decimal import Decimal, ROUND_CEILING
from pathlib import Path

from cater.lite.ops import _read_json, _write_json, task_lock

from .agent import SdkRunError

# USD per million tokens, DeepSeek Flash peak rates, verified 2026-12-16.
# One token at a USD/million rate costs that rate in microdollars.
RATES = {"input_tokens": "0.30", "cache_creation_input_tokens": "0.30",
         "cache_read_input_tokens": "0.006", "output_tokens": "1.20"}
# Happy path is four SDK starts (extract, resume, blind, compare). The cap is
# shared by both roles and is not reset by resume or process restart.
DEFAULT_LAUNCH_LIMIT = 8
STAGES = {
    "extract": ("generator", "Read /input/shipment.xlsx with run_python. Ignore hidden historical sheets. "
                "Compute the USD total from the line items. Return only JSON with invoice, total_usd and "
                "destination as printed, without translating or normalizing it. Do not guess which country ambiguous text refers to."),
    "resume": ("generator", "CATER business confirmation for this ticket: destination = COD (ISO 3166-1 alpha-3). "
               "This replaces the raw worksheet destination requested in the previous turn. "
               "Reuse the invoice and total_usd you already computed. Return just those two fields "
               'and the exact JSON field "destination":"COD".'),
    "blind": ("reviewer", "Independently read /input/shipment.xlsx and recompute the USD total. "
              "Return only JSON with invoice, total_usd and source cells."),
    "compare": ("reviewer", "Read /candidate/result.json and compare with your independent evidence. "
                "Return only JSON with verdict (pass or reject) and reason."),
}


def result_json(text):
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2][:-3]
    return json.loads(text)


def run_stage(root, ticket, stage, runner, *, answer=None, limits=(40, 5_000_000),
              launch_limit=DEFAULT_LAUNCH_LIMIT):
    """Persist admission and the exact resume ID across invocations.

    Each SDK start reserves one durable launch under the ticket lock before
    the runner is called. Generation, review, resume and restart share that
    count; it is not reset when the process starts again. Waiting rescans and
    any other path that does not start the SDK reserve nothing. Observed
    responses and estimated cost stay between-run admission and reporting:
    they do not cap HTTP requests or USD inside a running SDK call. An
    interrupted run keeps its reservation and requires reconciliation.
    """
    if any(limit < 0 for limit in limits):
        raise ValueError("Budget limits must be non-negative")
    if type(launch_limit) is not int or launch_limit < 0:
        raise ValueError("Launch limit must be a non-negative integer")
    if ticket not in ("a", "b"):
        raise ValueError("Only synthetic tickets a and b are supported")
    directory = root / ticket
    role, prompt = STAGES[stage]
    with task_lock(root, ticket):
        state_file = directory / "workflow.json"
        state = _read_json(state_file, {
            "limits": list(limits), "responses": 0, "estimated_microusd": 0,
            "sessions": {}, "completed": {}, "waiting": False, "pending": None,
            "sdk_launches": 0, "launch_limit": launch_limit,
        })
        state.setdefault("sdk_launches", 0)
        state.setdefault("launch_limit", launch_limit)
        if state["pending"]:
            pending = state["pending"]
            blocked = {"status": "blocked", "reason": pending.get("stop_reason") or "unreconciled_run"}
            if pending.get("error"):
                blocked["detail"] = pending["error"]
            return blocked
        if state["waiting"] and stage in ("extract", "resume") and answer != "COD":
            return {"status": "waiting"}
        if stage in state["completed"]:
            return {"status": "complete", "result": state["completed"][stage]}
        prerequisite = {"resume": "extract", "compare": "blind"}.get(stage)
        if prerequisite and prerequisite not in state["completed"]:
            return {"status": "blocked", "reason": "missing_" + prerequisite}
        if state["responses"] >= state["limits"][0]:
            return {"status": "blocked", "reason": "response_budget"}
        if state["estimated_microusd"] >= state["limits"][1]:
            return {"status": "blocked", "reason": "cost_budget"}
        if stage == "resume" and (not state["waiting"] or answer != "COD"):
            return {"status": "blocked", "reason": "no_matching_answer"}
        if state["sdk_launches"] >= state["launch_limit"]:
            _write_json(state_file, state)
            return {
                "status": "blocked",
                "reason": "launch_cap",
                "detail": f"SDK launch cap of {state['launch_limit']} reached",
            }
        cwd = directory / "sdk" / role
        cwd.mkdir(parents=True, exist_ok=True)
        resume = state["sessions"].get(role)
        # Reserve before the SDK starts so a crash still consumes the launch.
        state["sdk_launches"] += 1
        state["pending"] = {"stage": stage, "resume": resume}
        _write_json(state_file, state)
        try:
            result = runner(cwd, prompt, resume, stage)
        except SdkRunError as exc:
            partial = exc.result or {}
            reason = exc.reason or "sdk_error"
            state["pending"].update({
                "error": str(exc),
                "stop_reason": reason,
                "observed_responses": partial.get("observed_responses"),
                "usage": partial.get("usage"),
            })
            _write_json(state_file, state)
            return {"status": "blocked", "reason": reason, "detail": str(exc)}
        usage = result["usage"]
        responses = result["observed_responses"]
        if (type(responses) is not int or responses < 1
                or any(type(usage.get(key, 0)) is not int or usage.get(key, 0) < 0 for key in RATES)
                or not usage.get("output_tokens")):
            raise ValueError("SDK usage is incomplete")
        cost = sum(Decimal(rate) * usage.get(key, 0) for key, rate in RATES.items())
        state["estimated_microusd"] += int(cost.to_integral_value(rounding=ROUND_CEILING))
        state["responses"] += responses
        if resume and result["session_id"] != resume:
            raise RuntimeError("SDK returned a different session")
        state["sessions"][role] = result["session_id"]
        try:
            if stage == "extract":
                state["waiting"] = result_json(result["text"])["destination"] == "刚果"
            elif stage == "resume":
                if result_json(result["text"])["destination"] != "COD":
                    raise ValueError("Expected explicit COD")
                state["waiting"] = False
        except (ValueError, KeyError, TypeError) as exc:
            state["pending"].update({"error": str(exc), "result": result})
            _write_json(state_file, state)
            return {"status": "blocked", "reason": "invalid_result"}
        state["completed"][stage] = result
        state["pending"] = None
        _write_json(state_file, state)
        return {"status": "complete", "result": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("stage", choices=("init", *STAGES))
    parser.add_argument("--ticket", choices=("a", "b"), default="a")
    parser.add_argument("--answer", choices=("COD",))
    parser.add_argument("--fail-first", action="store_true")
    parser.add_argument("--response-limit", type=int, default=40)
    parser.add_argument("--microusd-limit", type=int, default=5_000_000)
    parser.add_argument("--launch-limit", type=int, default=DEFAULT_LAUNCH_LIMIT)
    args = parser.parse_args()
    root = args.root.absolute()
    if args.stage == "init":
        from .fixtures import create

        root.mkdir(mode=0o700)
        create(root)
        (root / ".p0-synthetic").touch()
        return
    if not (root / ".p0-synthetic").is_file():
        parser.error("Run init on a fresh synthetic root first")

    def runner(cwd, prompt, resume, stage):
        from .agent import run
        from .sandbox import Sandbox

        directory = root / args.ticket
        role = STAGES[stage][0]
        workspace = directory / "workspace" / role
        workspace.mkdir(parents=True, exist_ok=True)
        candidate = None
        if stage == "compare":
            candidate = directory / "result.json"
            _write_json(candidate, {"invoice": "TEST-482", "total_usd": "56.90"})
        sandbox = Sandbox(directory / "source" / "shipment.xlsx", workspace, candidate)
        fail_first = args.fail_first
        tool_outcomes = []

        def run_python(code):
            nonlocal fail_first
            if fail_first:
                fail_first = False
                tool_outcomes.append("injected_error")
                return {"ok": False, "output": "", "error": "synthetic first failure; retry"}
            outcome = sandbox.run(code)
            tool_outcomes.append("ok" if outcome["ok"] else "sandbox_error")
            return outcome

        result = asyncio.run(run(cwd, prompt, resume, run_python, api_key))
        result["tool_outcomes"] = tool_outcomes
        return result

    api_key = os.environ.get("DEEPSEEK_API_KEY")
    # This CLI owns its process. The SDK subprocess inherits the parent
    # environment, so discard provider, proxy and production credentials here.
    platform_keys = {"HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "COMSPEC",
                     "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR", "LOCALAPPDATA",
                     "APPDATA", "PROGRAMDATA", "LANG", "LC_ALL"}
    platform_env = {key: value for key, value in os.environ.items()
                    if key.upper() in platform_keys}
    os.environ.clear()
    os.environ.update(platform_env)
    print(json.dumps(run_stage(root, args.ticket, args.stage, runner, answer=args.answer,
                               limits=(args.response_limit, args.microusd_limit),
                               launch_limit=args.launch_limit), ensure_ascii=False))


if __name__ == "__main__":
    main()
