"""P1 local single-ticket workflow: generator, blind reviewer, and workbook writer.

The workflow drives one synthetic or local XLSX parts ticket through four
checkpoints persisted atomically in ``<root>/<ticket_id>/workflow.json``:

1. ``generate``: a generator SDK session reads ``/input/shipment.xlsx`` via the
   isolated ``run_python`` sandbox and returns the parts JSON contract. The
   host runs ``validator.validate_parts`` and freezes the submission digest.
2. ``blind``: a fresh reviewer SDK session (separate cwd, workspace and no
   resume ID) independently extracts the same contract from the read-only
   source. No candidate file exists on disk or in the container at this stage.
   The host freezes the blind digest.
3. ``compare``: the frozen submission is written to ``candidates/submission.json``
   and mounted read-only at ``/candidate/result.json`` for the *same* reviewer
   session. A ``pass`` verdict is still subject to the programmatic
   ``validator.compare_parts`` coordinate/value check.
4. ``write``: only after independent review and programmatic comparison pass,
   ``adapter.write_parts`` stages, reopens and atomically publishes the ledger.

Budget and isolation follow P0: both roles share a durable per-ticket launch
cap (default 8), observed-response limit and estimated DeepSeek micro-USD
limit. One launch is reserved under the ticket lock before every SDK start;
waiting, blocked and completed re-entries start nothing. Any validation,
comparison, review or SDK error blocks the ticket without publishing output.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections.abc import Awaitable, Callable, Mapping
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from typing import Any

from cater.lite.ops import _read_json, _write_json, task_lock

from .agent import DEFAULT_TIMEOUT_SECONDS, SdkRunError
from .sandbox import Sandbox, _regular_file, _sha256, ensure_real_dir

# DeepSeek Flash peak rates (USD per million tokens), same as P0.
RATES = {
    "input_tokens": "0.30",
    "cache_creation_input_tokens": "0.30",
    "cache_read_input_tokens": "0.006",
    "output_tokens": "1.20",
}
# Shared across generator, reviewer, resume and process restarts (P0 cap).
DEFAULT_LAUNCH_LIMIT = 8
DEFAULT_LIMITS = (40, 5_000_000)
MAX_SKILL_CHARS = 6000

Runner = Callable[..., Awaitable[dict[str, Any]]]

_CONTRACT = """Output contract (P1 single XLSX, USD/kg, direct cell values only):
Return ONLY a JSON object with exact top-level keys:
  invoice_no, destination, packages, gross_weight, quantity_total, net_total,
  amount_total, lines
Every summary field is an object {"value": ..., "evidence": {"file_id": "f1",
"sheet": "<sheet name>", "cell": "<A1 address>", "raw": <exact cell value>}}.
"lines" is a non-empty array; each item has exact keys:
  part_code, qty, unit_price, net_weight, coo, hs_code, product_name, spec
and every line field uses the same {"value": ..., "evidence": {...}} wrapper.
All fields of one line must come from the same worksheet row, and distinct
fields/lines must not reuse a cell. part_code and hs_code MUST be JSON strings
copied from text cells, preserving leading zeros (e.g. "000123"). Numeric
fields use decimal strings or JSON numbers. amount_total equals the sum of
qty * unit_price; quantity_total and net_total equal the line sums; no formula
cells or guessed values. Do not wrap the JSON in markdown fences."""

_GENERATOR_TEMPLATE = """You are the CATER P1 parts declaration generator for ticket {ticket_id}.
Inspect /input/shipment.xlsx (file_id "f1", sha256 {source_sha256}) using ONLY
the run_python tool. Identify the current declaration sheet from sheet names,
visibility and content; do not treat hidden archive/prior-copy sheets as the
current declaration. Extract the invoice, destination, packing totals and all
part lines, then recompute the totals in Python before answering.
{knowledge}
{contract}"""

_BLIND_TEMPLATE = """You are the independent CATER P1 parts reviewer (phase 1: blind extraction)
for ticket {ticket_id}. You have NOT been given any generator output.
Independently read /input/shipment.xlsx (file_id "f1", sha256 {source_sha256})
using ONLY the run_python tool. Locate the current declaration sheet, extract
every summary and line field with exact cell evidence, and independently
recompute quantity_total, net_total and amount_total in Python.
{knowledge}
{contract}"""

_COMPARE_TEMPLATE = """Phase 2 for CATER P1 ticket {ticket_id}: the host has frozen your independent
extraction (sha256 {blind_sha256}). The generator's frozen submission
(sha256 {submission_sha256}) is now mounted read-only at /candidate/result.json.
Use run_python to read /candidate/result.json and compare every field and
source coordinate against your own independent extraction from
/input/shipment.xlsx. Check for wrong sheets, missed or duplicate lines,
altered prices, totals or destinations. Do not change your earlier findings
to agree with the candidate. Return ONLY JSON:
{{"verdict": "pass" or "reject", "level": "L1" or "L2" or "L3",
  "reason": "<concise evidence-based reason>", "differences": [...]}}"""


def _extract_json(text: str) -> dict[str, Any]:
    """Extract a single JSON object from runner text, tolerating code fences."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("runner returned empty text")
    cleaned = text.strip()
    if cleaned.startswith("```") and cleaned.endswith("```"):
        cleaned = cleaned.partition("\n")[2]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3].strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("runner text did not contain a JSON object") from None
        try:
            parsed = json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"runner JSON is invalid: {exc.msg}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("runner JSON must be an object")
    return parsed


def _canonical_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _canonical_digest(payload: Mapping[str, Any]) -> str:
    import hashlib

    return hashlib.sha256(_canonical_bytes(payload)).hexdigest()


def _validate_source(source: str | Path) -> Path:
    path = _regular_file(Path(source), "source")
    if path.suffix.lower() != ".xlsx":
        raise ValueError("source must be a local XLSX file")
    return path


def _settle_usage(state: dict[str, Any], result: dict[str, Any], resume: str | None) -> None:
    session_id = result.get("session_id")
    usage = result.get("usage")
    responses = result.get("observed_responses")
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("SDK result is missing session_id")
    if resume and session_id != resume:
        raise ValueError("SDK returned a different session than requested")
    if not isinstance(usage, dict) or type(responses) is not int or responses < 1:
        raise ValueError("SDK usage is incomplete")
    for key in RATES:
        value = usage.get(key, 0)
        if type(value) is not int or value < 0:
            raise ValueError("SDK usage is incomplete")
    if not usage.get("output_tokens"):
        raise ValueError("SDK usage is incomplete")
    cost = sum(Decimal(rate) * usage.get(key, 0) for key, rate in RATES.items())
    state["responses"] += responses
    state["estimated_microusd"] += int(cost.to_integral_value(rounding=ROUND_CEILING))


def _item_field(item: Any, name: str, default: Any = "") -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _search_knowledge(
    knowledge_repo: Any, knowledge_revision: str | None, role: str, query: str
) -> tuple[list[dict[str, str]], str | None]:
    if knowledge_repo is None:
        return [], knowledge_revision
    from . import knowledge

    items = knowledge.search_skills(knowledge_repo, knowledge_revision, role, query=query)
    snippets: list[dict[str, str]] = []
    resolved_revision = knowledge_revision
    for item in items:
        name = str(_item_field(item, "name", "") or "")
        summary = str(_item_field(item, "summary", "") or "")
        content = str(_item_field(item, "content", "") or "")[:MAX_SKILL_CHARS]
        revision = str(_item_field(item, "revision", "") or "") or knowledge_revision
        resolved_revision = resolved_revision or revision
        if name:
            snippets.append({
                "name": name,
                "summary": summary,
                "content": content,
                "revision": str(revision or ""),
            })
    return snippets, resolved_revision


def _format_knowledge(snippets: list[dict[str, str]]) -> str:
    if not snippets:
        return "Approved skills: none."
    blocks = ["Approved skills (reference only; current workbook evidence takes precedence):"]
    for item in snippets:
        blocks.append(
            f"### {item['name']} (revision {item['revision']})\n"
            f"{item['summary']}\n{item['content']}".rstrip()
        )
    return "\n\n".join(blocks)


def _block(state_file: Path, state: dict[str, Any], reason: str, detail: str) -> dict[str, Any]:
    state["stage"] = "blocked"
    state["blocked"] = {"reason": reason, "detail": detail, "step": state.get("step")}
    _write_json(state_file, state)
    return _status(state)


def _status(state: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "complete" if state["stage"] == "complete" else "blocked",
        "ticket_id": state["ticket_id"],
        "stage": state["stage"],
        "sdk_launches": state["sdk_launches"],
        "observed_responses": state["responses"],
        "estimated_microusd": state["estimated_microusd"],
        "digests": dict(state["digests"]),
    }
    if state["stage"] == "complete":
        payload["output"] = state["output"]
        payload["review"] = state.get("review")
        payload["sessions"] = dict(state["sessions"])
    else:
        blocked = state.get("blocked") or {}
        payload["reason"] = blocked.get("reason", "blocked")
        payload["detail"] = blocked.get("detail", "")
        payload["step"] = blocked.get("step") or state.get("step")
    return payload


def _blocked_result(state: dict[str, Any], reason: str, detail: str) -> dict[str, Any]:
    payload = _status(state)
    for field in ("output", "review", "sessions"):
        payload.pop(field, None)
    payload.update(status="blocked", stage="blocked", reason=reason, detail=detail,
                   step=state["step"])
    return payload


def _initial_state(
    ticket_id: str,
    source: Path,
    source_sha256: str,
    knowledge_revision: str | None,
    template_sha256: str,
) -> dict[str, Any]:
    return {
        "version": 1,
        "ticket_id": ticket_id,
        "source": str(source),
        "source_sha256": source_sha256,
        "knowledge_revision": knowledge_revision,
        "stage": "received",
        "step": "generate",
        "limits": list(DEFAULT_LIMITS),
        "launch_limit": DEFAULT_LAUNCH_LIMIT,
        "sdk_launches": 0,
        "responses": 0,
        "estimated_microusd": 0,
        "sessions": {},
        "pending": None,
        "submission": None,
        "blind": None,
        "review": None,
        "output": None,
        "digests": {
            "input_sha256": source_sha256,
            "template_sha256": template_sha256,
        },
        "skills": {},
        "blocked": None,
    }


def _run_sdk_step(
    *,
    directory: Path,
    state_file: Path,
    state: dict[str, Any],
    runner: Runner,
    api_key: str | None,
    timeout_seconds: float,
    step: str,
    role: str,
    prompt: str,
    resume: str | None,
    source: Path,
    candidate: Path | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Reserve budget and run one sandboxed SDK step under the ticket lock."""
    limits = state["limits"]
    if state["responses"] >= limits[0]:
        return None, _block(state_file, state, "response_budget", "Observed response budget exhausted")
    if state["estimated_microusd"] >= limits[1]:
        return None, _block(state_file, state, "cost_budget", "Estimated cost budget exhausted")
    if state["sdk_launches"] >= state["launch_limit"]:
        return None, _block(
            state_file, state, "launch_cap",
            f"SDK launch cap of {state['launch_limit']} reached",
        )

    cwd = ensure_real_dir(directory / "sdk" / role)
    workspace = ensure_real_dir(directory / "workspace" / role)
    sandbox = Sandbox(source, workspace, candidate)
    state["step"] = step
    state["sdk_launches"] += 1
    state["pending"] = {"step": step, "role": role, "resume": resume}
    _write_json(state_file, state)
    try:
        result = asyncio.run(
            runner(
                cwd,
                prompt,
                resume=resume,
                run_python=sandbox.run,
                api_key=api_key,
                timeout_seconds=timeout_seconds,
            )
        )
    except SdkRunError as exc:
        partial = exc.result or {}
        state["pending"].update({
            "error": str(exc),
            "stop_reason": exc.reason or "sdk_error",
            "observed_responses": partial.get("observed_responses"),
            "usage": partial.get("usage"),
        })
        return None, _block(state_file, state, exc.reason or "sdk_error", str(exc))

    try:
        _settle_usage(state, result, resume)
    except ValueError as exc:
        state["pending"].update({"error": str(exc), "stop_reason": "invalid_usage"})
        return None, _block(state_file, state, "invalid_result", str(exc))
    state["sessions"][role] = result["session_id"]
    state["pending"] = None
    _write_json(state_file, state)
    return result, None


def run_ticket(
    root: str | Path,
    ticket_id: str,
    source: str | Path,
    *,
    runner: Runner | None = None,
    knowledge_repo: Any = None,
    knowledge_revision: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Run one local XLSX parts ticket end to end without real delivery.

    Args:
        root: Local run root; all ticket state and artifacts live under
            ``<root>/<ticket_id>/``.
        ticket_id: Safe single-directory ticket identity.
        source: Local ``.xlsx`` source workbook (read-only).
        runner: Async callable matching ``agent.run``'s signature and result.
            ``None`` uses the real Claude Agent SDK via DeepSeek.
        knowledge_repo: Optional approved Markdown knowledge repository.
        knowledge_revision: Approved Git revision; required with ``knowledge_repo``.
        timeout_seconds: Wall-clock deadline for each SDK call.

    Returns:
        ``{"status": "complete", "output": str, "digests": ..., ...}`` after
        independent review and workbook publication, or
        ``{"status": "blocked", "reason": str, "detail": str, ...}`` when a
        gate stops the ticket. Re-entering a complete or blocked ticket for
        the same source digest starts zero SDK runs.
    """
    if runner is None:
        from .agent import run as runner
        if not os.environ.get("DEEPSEEK_API_KEY", "").strip():
            raise ValueError("DEEPSEEK_API_KEY is required for the default SDK runner")
    if not callable(runner):
        raise ValueError("runner must be an async callable or None")
    if (knowledge_repo is None) != (knowledge_revision is None):
        raise ValueError("knowledge_repo and knowledge_revision must be supplied together")

    root_path = Path(root).absolute()
    source_path = _validate_source(source)
    source_sha256 = _sha256(source_path)
    api_key = os.environ.get("DEEPSEEK_API_KEY")

    with task_lock(root_path, ticket_id):
        from . import adapter, validator

        directory = ensure_real_dir(root_path / ticket_id)
        state_file = directory / "workflow.json"
        state = _read_json(state_file, None)
        template_sha256 = adapter.parts_template_sha256()
        if state is not None:
            # A ticket is permanently bound to its original source digest,
            # cumulative budget, pending reservation and approved skill version.
            if state.get("source_sha256") != source_sha256:
                return _blocked_result(
                    state, "source_changed",
                    "ticket is bound to a different source workbook digest",
                )
            if state.get("knowledge_revision") != knowledge_revision:
                return _blocked_result(
                    state, "knowledge_changed",
                    "ticket is bound to a different knowledge revision",
                )
            if state["digests"].get("template_sha256") != template_sha256:
                return _blocked_result(
                    state, "template_changed",
                    "parts ledger template differs from the ticket's bound digest",
                )
        else:
            state = _initial_state(
                ticket_id, source_path, source_sha256, knowledge_revision, template_sha256
            )
            _write_json(state_file, state)

        if state["stage"] == "complete":
            published = Path(state["output"])
            if (not published.is_file() or published.is_symlink()
                    or _sha256(published) != state["digests"].get("artifact_sha256")):
                return _block(
                    state_file, state, "artifact_changed",
                    "published workbook is missing or differs from the reviewed digest",
                )
            return _status(state)
        if state["stage"] == "blocked":
            return _status(state)
        if state["pending"] is not None:
            pending = state["pending"]
            reason = pending.get("stop_reason") or "unreconciled_run"
            detail = pending.get("error") or "previous SDK run did not settle"
            return _block(state_file, state, reason, detail)
        for key in ("submission", "blind"):
            if state[key] is not None and _canonical_digest(state[key]) != state["digests"].get(f"{key}_sha256"):
                return _block(
                    state_file, state, "checkpoint_mismatch",
                    f"frozen {key} no longer matches its recorded digest",
                )

        generator_skills, knowledge_revision = _search_knowledge(
            knowledge_repo, knowledge_revision, "generator",
            "parts declaration workbook evidence",
        )
        reviewer_skills, knowledge_revision = _search_knowledge(
            knowledge_repo, knowledge_revision, "reviewer",
            "parts independent blind review comparison",
        )
        state["knowledge_revision"] = knowledge_revision
        state["skills"] = {
            "generator": [{"name": s["name"], "revision": s["revision"]} for s in generator_skills],
            "reviewer": [{"name": s["name"], "revision": s["revision"]} for s in reviewer_skills],
        }
        _write_json(state_file, state)

        # 1. Generate and programmatically validate the submission.
        if state["submission"] is None:
            prompt = _GENERATOR_TEMPLATE.format(
                ticket_id=ticket_id,
                source_sha256=source_sha256,
                knowledge=_format_knowledge(generator_skills),
                contract=_CONTRACT,
            )
            result, stopped = _run_sdk_step(
                directory=directory, state_file=state_file, state=state,
                runner=runner, api_key=api_key, timeout_seconds=timeout_seconds,
                step="generate", role="generator", prompt=prompt, resume=None,
                source=source_path,
            )
            if stopped is not None:
                return stopped
            try:
                submission = _extract_json(result["text"])
                verified = validator.validate_parts(source_path, submission)
                if verified.source_sha256 != source_sha256:
                    raise ValueError("source changed during generation")
            except ValueError as exc:
                return _block(state_file, state, "validation_failed", str(exc))
            state["submission"] = json.loads(_canonical_bytes(submission))
            state["digests"]["submission_sha256"] = _canonical_digest(submission)
            state["stage"] = "generated"
            state["step"] = "blind"
            _write_json(state_file, state)

        verified = validator.validate_parts(source_path, state["submission"])
        if verified.source_sha256 != source_sha256:
            return _block(state_file, state, "source_changed", "source changed after generation")

        # 2. Independent blind review in a fresh session; candidate is absent.
        if state["blind"] is None:
            prompt = _BLIND_TEMPLATE.format(
                ticket_id=ticket_id,
                source_sha256=source_sha256,
                knowledge=_format_knowledge(reviewer_skills),
                contract=_CONTRACT,
            )
            result, stopped = _run_sdk_step(
                directory=directory, state_file=state_file, state=state,
                runner=runner, api_key=api_key, timeout_seconds=timeout_seconds,
                step="blind", role="reviewer", prompt=prompt, resume=None,
                source=source_path, candidate=None,
            )
            if stopped is not None:
                return stopped
            if result["session_id"] == state["sessions"].get("generator"):
                return _block(
                    state_file, state, "session_collision",
                    "reviewer and generator must use distinct top-level SDK sessions",
                )
            try:
                blind = _extract_json(result["text"])
                validator.validate_parts(source_path, blind)
            except ValueError as exc:
                return _block(state_file, state, "validation_failed", str(exc))
            state["blind"] = json.loads(_canonical_bytes(blind))
            state["digests"]["blind_sha256"] = _canonical_digest(blind)
            state["stage"] = "blind_frozen"
            state["step"] = "compare"
            _write_json(state_file, state)

        # 3. Resume the same reviewer session with the frozen candidate mounted.
        if state["review"] is None:
            candidate = directory / "candidates" / "submission.json"
            ensure_real_dir(candidate.parent)
            temporary = candidate.with_suffix(".json.tmp")
            temporary.write_bytes(_canonical_bytes(state["submission"]))
            temporary.replace(candidate)
            prompt = _COMPARE_TEMPLATE.format(
                ticket_id=ticket_id,
                blind_sha256=state["digests"]["blind_sha256"],
                submission_sha256=state["digests"]["submission_sha256"],
            )
            result, stopped = _run_sdk_step(
                directory=directory, state_file=state_file, state=state,
                runner=runner, api_key=api_key, timeout_seconds=timeout_seconds,
                step="compare", role="reviewer", prompt=prompt,
                resume=state["sessions"]["reviewer"],
                source=source_path, candidate=candidate,
            )
            if stopped is not None:
                return stopped
            try:
                verdict = _extract_json(result["text"])
            except ValueError as exc:
                return _block(state_file, state, "invalid_result", str(exc))
            decision = str(verdict.get("verdict", "")).strip().lower()
            if decision != "pass":
                detail = str(verdict.get("reason") or "independent reviewer rejected submission")
                return _block(state_file, state, "review_rejected", detail)
            level = verdict.get("level")
            reason = verdict.get("reason")
            differences = verdict.get("differences")
            if (level not in ("L1", "L2", "L3")
                    or not isinstance(reason, str) or not reason.strip()
                    or differences != []):
                return _block(
                    state_file, state, "invalid_review",
                    "pass requires level L1/L2/L3, a non-empty reason and empty differences",
                )
            try:
                validator.compare_parts(verified, state["blind"])
            except ValueError as exc:
                return _block(state_file, state, "comparison_mismatch", str(exc))
            state["review"] = {
                "verdict": "pass",
                "level": level,
                "reason": reason.strip(),
                "response_sha256": _canonical_digest(verdict),
            }
            state["stage"] = "approved"
            state["step"] = "write"
            _write_json(state_file, state)

        # 4. Publish the verified workbook only after independent review.
        if adapter.parts_template_sha256() != state["digests"]["template_sha256"]:
            return _block(
                state_file, state, "template_changed",
                "parts ledger template changed before workbook publication",
            )
        try:
            published = Path(adapter.write_parts(verified, directory / "output"))
        except (ValueError, OSError) as exc:
            return _block(state_file, state, "write_failed", str(exc))
        if not published.is_file() or published.is_symlink():
            return _block(state_file, state, "write_failed", "writer returned an invalid artifact")
        state["output"] = str(published)
        state["digests"]["artifact_sha256"] = _sha256(published)
        state["stage"] = "complete"
        state["step"] = "done"
        state["blocked"] = None
        _write_json(state_file, state)
        return _status(state)


def create_synthetic_parts_workbook(path: Path) -> Path:
    """Write a synthetic P1 parts workbook with a hidden stale sheet (CLI init)."""
    from openpyxl import Workbook

    from .sandbox import ensure_real_dir

    path = Path(path)
    ensure_real_dir(path.parent)
    workbook = Workbook()
    current = workbook.active
    current.title = "Current"
    archived = workbook.create_sheet("Prior copy")
    archived.sheet_state = "hidden"
    summary = {
        "invoice_no": ("B1", "SYN-P1-001"),
        "destination": ("B2", "Canada"),
        "packages": ("B3", 2),
        "gross_weight": ("B4", 8),
        "quantity_total": ("B5", 5),
        "net_total": ("B6", 6.25),
        "amount_total": ("B7", 34.25),
    }
    columns = ("part_code", "qty", "unit_price", "net_weight", "coo",
               "hs_code", "product_name", "spec")
    rows = (
        ("000123", 2, 13, 4, "CN", "0012345678", "合成配件甲", "1|钢"),
        ("000456", 3, 2.75, 2.25, "US", "0087654321", "合成配件乙", "1|铜"),
    )
    for sheet, amount in ((current, 34.25), (archived, 99.99)):
        for index, (field, (address, value)) in enumerate(summary.items(), 1):
            sheet[f"A{index}"] = field
            sheet[address] = amount if field == "amount_total" and sheet is archived else value
        for column, header in zip("ABCDEFGH", columns):
            sheet[f"{column}8"] = header
        for row_index, row in enumerate(rows, 9):
            for column, value in zip("ABCDEFGH", row):
                sheet[f"{column}{row_index}"] = value
    try:
        with path.open("xb") as target:
            workbook.save(target)
    finally:
        workbook.close()
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Local synthetic run root")
    parser.add_argument("ticket_id", help="Ticket directory name under root")
    parser.add_argument("source", type=Path, nargs="?", help="Local .xlsx source workbook")
    parser.add_argument("--knowledge-repo", type=Path)
    parser.add_argument("--knowledge-revision")
    parser.add_argument(
        "--init-synthetic", action="store_true",
        help="Create a synthetic parts workbook at SOURCE (or ROOT/TICKET/source/shipment.xlsx) before running",
    )
    args = parser.parse_args()
    if (args.ticket_id in ("", ".", "..") or "/" in args.ticket_id or "\\" in args.ticket_id
            or Path(args.ticket_id).name != args.ticket_id):
        parser.error("ticket_id must be a single directory name")
    if args.init_synthetic:
        target = args.source or args.root / args.ticket_id / "source" / "shipment.xlsx"
        args.source = create_synthetic_parts_workbook(target)
    if args.source is None:
        parser.error("source is required unless --init-synthetic is given")
    if (args.knowledge_repo is None) != (args.knowledge_revision is None):
        parser.error("--knowledge-repo and --knowledge-revision must be supplied together")
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key or not api_key.strip():
        parser.error("DEEPSEEK_API_KEY is required")
    result = run_ticket(
        args.root, args.ticket_id, args.source,
        knowledge_repo=args.knowledge_repo,
        knowledge_revision=args.knowledge_revision,
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
