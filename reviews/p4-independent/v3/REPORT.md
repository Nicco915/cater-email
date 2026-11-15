# P4 audit tool hardening v3 — strict gates stay strict

**Scope: tool reliability only. This task did NOT assess business acceptance of the current or
new P4 candidate.** A separate final re-audit will use v3 against the next assigned exact
candidate. The v1 (`513b1db`) and v2 (`924a61d`/`d2bac21`) reports, results and evidence are
preserved unchanged as historical facts.

| | |
|---|---|
| Task | `task_e8d626ac48b0` / dispatch `ctx_62313dafca35` |
| Worktree | `/Users/nz/orca/workspaces/cater/cater-ai-p4-audit` |
| Base HEAD | `d2bac21a63d966d26cbac21ec0271a76d079a903` |
| Owned changes | `reviews/p4-independent/v3/**` only |
| Selfcheck evidence | `reviews/p4-independent/v3/results/selfcheck.json` — **26/26 pass, exit 0** |
| Full-positive control | strict gate exit **0**, `gate_pass=true`, `acceptance_complete=true`, full required coverage |
| Replay | `python reviews/p4-independent/v3/selfcheck_v3.py` |

## 1. Why v3 exists (v2 tool gaps repaired)

The v2 runner was audit-delivery useful but not a safe gate. Concrete gaps fixed here:

1. **Child exit was not part of the judgement.** v2 recorded `exit_code` but judged decoded
   `checks`. A child that printed a PASS payload then exited 7 could be labelled PASS. v3's
   judge requires child exit **0**; timeout/nonzero/negative signal are FAIL even with a valid
   PASS payload.
2. **`--only` could produce a green empty/subset gate.** v2's selection filter could yield
   `probes=[]`, `all([])` true, and a green gate; a subset could look like acceptance. v3
   rejects strict `--only`, rejects unknown/duplicate/empty selections with exit 2, and runs
   subsets only in an explicitly labelled diagnostic mode that exits **3** and always reports
   `gate_pass=false`, `acceptance_complete=false`, partial coverage.
3. **Coverage was child-elected.** v2's required checks were whatever the child emitted. v3
   loads a versioned manifest that fixes each probe's required checks and required cases; the
   judge requires all of them and never accepts a partial case set as acceptance.
4. **Raw observations were not integrity-checked.** v3 writes each process record, rereads it,
   verifies the recorded SHA-256 and exact parsed content, and judges only from the reread
   frozen file. A deliberate raw-tamper selfcheck must fail.
5. **Checkout binding was too shallow.** v3 resolves `--expected-head` to exactly one full
   commit (no ambiguous-prefix assumption), requires a clean tracked tree and the exact HEAD
   before any probe, checks the actual selected module import from `<checkout>/src`, hashes
   the `src` and `tests` trees, and repeats all of that before/after every probe. A source or
   HEAD change during execution fails the gate.
6. **Strict JSON parsing.** v3 rejects empty stdout, non-JSON, non-object roots, and any
   trailing bytes after the JSON object (v2's “JSON tail” parser would accept trailing junk).

## 2. v3 runner contract

`run_v3.py --checkout <path> --expected-head <full-or-resolvable-commit> --manifest <json>
--output <dir> [--python ...] [--mode strict|diagnostic] [--only <probe>...]`

**Exit codes**

| code | meaning |
|---|---|
| 0 | complete strict gate PASS: full manifest, every required probe PASS with exit 0, all required checks/cases present and passing, target binding stable, raw hashes verified, judge selfcheck passed |
| 1 | gate failure: probe FAIL/BLOCKED/INCONCLUSIVE, child nonzero/timeout/invalid output, missing coverage, raw-integrity failure, or source/HEAD change during execution |
| 2 | usage/binding/manifest/selection error; no probe executed |
| 3 | explicitly scoped diagnostic PASS; never acceptance (`gate_pass=false`, `acceptance_complete=false`, `diagnostic_scoped_pass=true`) |

**Selection**

* Strict mode: `--only` is rejected (exit 2). A subset cannot be a complete acceptance gate.
* Diagnostic mode: `--only` must be non-empty, exact (probe id or script basename), known and
  duplicate-free. Unknown/empty/duplicate → exit 2 before any probe.
* A diagnostic subset that passes still reports `coverage.full_selection=false`,
  `coverage.missing_probes=[...]`, `coverage.complete_required_coverage=false`.

**Manifest schema** (`schema_version: 3`):

```json
{
  "schema_version": 3,
  "profile": "profile name",
  "import_module": "cater.app.application",
  "probes": [
    {"id": "V2-01", "script": "../probe_01_f1_f3.py",
     "required_checks": ["check_a", "no_write"],
     "required_cases": ["case_a"]}
  ]
}
```

Manifest validation rejects schema mismatch, empty/duplicate probe ids, duplicate scripts,
duplicate script basenames (ambiguous `--only`), missing scripts, duplicate required names, and
probes with no required checks/cases. Required checks must be boolean `true`; required cases
must be `"PASS"`. Missing is INCONCLUSIVE, false/non-PASS is FAIL, a child JSON `probe` that does
not match the manifest id is FAIL.

## 3. Selfchecks (real subprocess path, synthetic git fixtures/stubs)

`selfcheck_v3.py` creates a tiny temporary git checkout (`src/stubmod.py`, `tests/app/.keep`),
writes stub probe scripts, builds manifests, and invokes the real `run_v3.py` subprocess. It does
not import the app, read any runtime/.env/commercial data, or use network.

| # | Case | Expected exit | Actual | Result |
|---|---|---|---|---|
| 1 | full positive (2 PASS probes) | 0 | 0 | pass: gate true, acceptance true, coverage full |
| 2 | PASS payload + exit 7 | 1 | 1 | pass: FAIL, payload cannot override child |
| 3 | PASS payload + SIGTERM (negative return) | 1 | 1 | pass |
| 4 | PASS payload + uncaught exception | 1 | 1 | pass |
| 5 | timeout (1s) | 1 | 1 | pass |
| 6 | no JSON | 1 | 1 | pass (INCONCLUSIVE) |
| 7 | trailing garbage after valid JSON | 1 | 1 | pass (parse rejection) |
| 8 | missing required check | 1 | 1 | pass (INCONCLUSIVE) |
| 9 | partial required case set | 1 | 1 | pass (not full coverage) |
| 10 | required check false | 1 | 1 | pass (FAIL) |
| 11 | result probe id mismatch | 1 | 1 | pass (FAIL) |
| 10a | refusal claimed + unauthorized write (`no_write=false`) | 1 | 1 | pass (FAIL; refusal is not acceptance) |
| 10b | refusal with mandatory `no_write` observation omitted | 1 | 1 | pass (INCONCLUSIVE) |
| 12 | raw file tamper after write | 1 | 1 | pass (raw integrity error recorded) |
| 13 | source changed during probe | 1 | 1 | pass (target error, no green gate) |
| 14 | HEAD changed during probe | 1 | 1 | pass (target error) |
| 15 | dirty tracked tree before start | 2 | 2 | pass, no probe started |
| 16 | wrong expected HEAD | 2 | 2 | pass, no probe started |
| 17 | wrong checkout | 2 | 2 | pass, no probe started |
| 18 | strict `--only` | 2 | 2 | pass, no probe started |
| 19 | diagnostic unknown `--only` | 2 | 2 | pass, no probe started |
| 20 | diagnostic empty `--only` | 2 | 2 | pass, no probe started |
| 21 | diagnostic subset PASS | 3 | 3 | pass: not acceptance, missing probe recorded |
| 22 | empty manifest | 2 | 2 | pass |
| 23 | duplicate manifest ids | 2 | 2 | pass |
| 24 | duplicate `--only` selection | 2 | 2 | pass |

Exact machine-readable evidence: `results/selfcheck.json` (per-case expected/actual exit,
checks, summaries) and `results/selfcheck-console.txt` (console output). The full-positive
control's summary has `gate_pass=true`, `acceptance_complete=true`,
`coverage.complete_required_coverage=true`, stable before/after binding and verified raw hashes.

Command and result:

```bash
/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  reviews/p4-independent/v3/selfcheck_v3.py
# exit 0, passed=true, case_count=26
```

## 4. Compatibility / replay

* **v2 probe compatibility:** `manifests/v2-compat.json` wraps the existing v2 probes
  (`v2/probe_*.py`) with their fixed observed check names. It is a **historical compatibility
  profile**, not the final rework2 acceptance manifest, and it was **not run** in this
  tool-only task. The v2 business findings remain failures.
* **Next final re-audit:** create a reviewed manifest listing the new probe ids/scripts and
  every required check/case (including mandatory zero-side-effect observables such as
  `no_task_artifacts`, `no_outbox`, `no_mail`, `catalog_delta_zero`, `no_stage`, etc.), then:

  ```bash
  /Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
    reviews/p4-independent/v3/run_v3.py \
    --checkout /path/to/exact/checkout \
    --expected-head <full 40-hex commit> \
    --manifest reviews/p4-independent/v3/manifests/<reviewed>.json \
    --output reviews/p4-independent/v3/results/gate
  # exit 0 only for full required all-PASS; 1 failures; 2 binding/usage; 3 diagnostic
  ```

* Raw records are `results/gate/raw/<probe>.json` with `raw_sha256`; judgements are separate in
  `judgements/`; `summary.json` contains coverage, binding before/after, target errors, raw
  integrity and the judge selfcheck.
* The v1/v2 assets are untouched and remain the historical record.

## 5. Unresolved limits

* The tool enforces **coverage and process honesty**, not the truth of a child's observations.
  A probe that lies about its own zero-side-effect checks can still pass its own manifest entry.
  The next final audit's probes must independently observe side effects (task/outbox/mail/
  task_artifacts/catalog/counts and content digests), not merely print booleans.
* Timeout kills the direct child; a deliberately forked grandchild could outlive it. The tool
  records timeout as FAIL; probes must not spawn helpers.
* Raw integrity is self-consistent (write→reread hash/content); there is no external timestamp
  or WORM. A local admin can rewrite both raw and summary after the run; this is the same
  non-admin-proof limitation described in the P4 docs.
* `git status --untracked-files=no` intentionally ignores ignored/untracked files; source tree
  hashes cover untracked source under `src`/`tests` that affect imports. A checkout with an
  unrelated ignored file is not treated as dirty.
* `--only` diagnostic exits 3 by design; any consumer must treat 0 as the only acceptance/pass
  code and must not call exit 3 a green gate.
* This task did not run any candidate/probe business gate; no P4 acceptance can be inferred
  from the selfcheck matrix.

## 6. Change ownership

Only `reviews/p4-independent/v3/**` is added. No production code, shared tests/migrations,
coordinator plan files, v1/v2 artifacts, runtime/credentials/commercial inputs or global
permissions were changed; nothing was pushed, merged, cherry-picked or started for P5.
