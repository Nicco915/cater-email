# P4 independent final re-audit v4 — 948f86f NOT ACCEPTED

**Verdict: business P4 acceptance FAILS.** Strict v3 gate: **6 PASS / 3 FAIL probes,
69/74 fixed checks true, exit 1, `gate_pass=false`, `acceptance_complete=false`.**
The audit itself is delivered; the candidate is rejected with three blocking findings
and two residual limits.

| | |
|---|---|
| Target (read-only) | `/Users/nz/orca/workspaces/cater/cater-ai-p4` @ `948f86f27aeef9656db12ec128283d811ca0e7fa` |
| Audit tree | `/Users/nz/orca/workspaces/cater/cater-ai-p4-audit`, branch `Nicco915/cater-ai-p4-audit` |
| Task / dispatch / from | `task_2bb8b1490c55` / `ctx_01a836596164` / `term_26b90619-222f-44e7-b359-b1d6ec55c423` |
| Candidate branch | `Nicco915/cater-ai-p4`, tracked clean, full HEAD verified |
| Source tree SHA-256 | `ecb7dfb1a9479c8c294e91217a6f07f21b774224a43d1b8f16b4c1a55bf1f4f3` |
| Tests tree SHA-256 | `cd4b2c47eeb771733dac3216e716f1b08c5565eb42a14afdfc43bb9ea91d87d6` |
| Manifest | `reviews/p4-independent/v4/manifests/p4-final.json` — SHA-256 `3066bf8593f5c4db8b6908cc74218fa2d89ead2018638f30583f21f92a51235f` |
| Gate summary | `reviews/p4-independent/v4/results/gate/summary.json` — SHA-256 `d2a4bb3f8f1d12c6a61343b45aa8ba11bc55b0532d14c3b58a021e2e16d9383f` |
| Gate command | strict mode, no `--only`, full 9-probe manifest, exact full HEAD |
| Gate exit | **1** (`gate_pass=false`, `acceptance_complete=false`) |

I read the full assignment, `plan/ai-integration/contracts.md`, `plan/ai-integration/tasks/p4-deepseek.md`,
the candidate README/rework tests, and the coordinator rework2 appendix. Author claims were treated
as claims, not truth. No author runtime/browser/evidence, commercial input/output/database, `.env`,
keychain, real provider/mail/Feishu or main production runtime was accessed.

## Findings

### P4-V4-01 — HIGH / blocking — publication authority is still forgeable

The new `_RunnerExecution` boundary is not an execution proof. Using only ordinary imports and
method calls (no memory introspection, no monkeypatching):

1. `OfflineTraceRegistry._open_runner_session()` freely returns a session string accepted by
   `_validate_capability` (`offline_trace.py:141`, `380-393`).
2. Module `_RunnerExecution` is importable (`offline_trace.py:70`); a caller can construct it with a
   valid session, task/version, report, **forged but self-consistent** normalized response,
   reference payload, destination and boundary snapshots, then call `publish()`
   (`offline_trace.py:618`).
3. `BatchOfflineRunner._execution_capability(**actual)` accepts rich values without proving the core
   execution (`batch_offline.py:242`); the convenience factory reproduced the same forgery.
4. A completed capability with the same token but altered `task_id`, report status and normalized
   provenance returns the **old successful run** (`_completed` early return before validation,
   `offline_trace.py:628-632`). Changed fields were silently ignored.

Observed: first forged publish created `offrun_33e03844540f2a13a2e2e54f` with provenance
`unit_price=999999` (catalog rows 1→2); the factory published the same forged run without core
execution; same-token altered capability returned the original run id/task. Real CLI registration
remains positive and `publish(object())` is rejected, but that is not sufficient.

The implementation's own test
`test_registry_has_no_public_payload_minting_primitive` only submits `object()`; it does not use the
new ordinary paths. Same-key changed truth **is** rejected (good), and changed
report/artifact/reference/boundary publishes zero rows (good), but the session/dataclass and
same-token paths defeat the claimed boundary.

### P4-V4-02 — HIGH / blocking — clear quarantine can still delete originals after a restore failure

`_quarantine_tree_children` (`application.py:2048-2093`) moves children, then on a mid-root error
attempts `os.replace(target, source)` while **suppressing** restore errors and returns an empty
`moved` list. `clear_test_data` then calls `_restore_quarantine(moved)` and, when that returns no
errors, discards the whole quarantine (`application.py:2198-2209`).

Injected failure in a synthetic non-batch runtime: move #1 succeeds, move #2 raises, the immediate
restore of item #1 also raises. Observed `ValidationError: 文件隔离失败，数据库未改动...` but:

- 4 original files were gone;
- one of 3 task directories disappeared;
- DB still had 3 task rows;
- no quarantine directory remained and no unrestored item was retained/reported.

The "数据库未改动" message is true for the DB but misleading for files: the caller has already lost
originals. This is the coordinator lead's exact partial-move + restore-failure shape. The batch
preflight refusal, nonbatch success, real DB-trigger rollback and symlink refusal around it all
pass; this helper/caller path does not.

### P4-V4-03 — MEDIUM / blocking — wrong declared unit is still reported complete

`_cell_evidence` records `declared_unit` (`review_trace.py:840,856`) but
`_declared_value_match` never compares unit semantics. Changing the machine `net_weight_total`
input unit to `WRONG_UNIT` while the value/ref stay correct yields:

- `declared_unit = "WRONG_UNIT"`;
- `available = true`;
- completeness `legacy_complete` ("完整");
- browser renders `24000 WRONG_UNIT` under the complete chain.

The requirement explicitly includes wrong unit as a mismatch that cannot be complete. Other input
controls pass: wrong value (untrusted), wrong type/blank/wrong ref (not complete), missing mail
(partial, "来源邮件文件缺失"), tampered mail (partial, hash mismatch), formula without cache
(not proof), and corrected mail/record expansion.

### Residuals (not additional gate failures)

- **L1 batch-admin asset route**: review-page asset links for both same-name candidates are
  candidate-scoped and match own SHA; the pre-existing batch-admin route still serves a sibling
  asset (`200`, sibling bytes) as an explicit batch-scoped administrative permission. I do not call
  that route candidate-isolated; review evidence itself is scoped correctly.
- **L2 browser DB-failure message**: the forced clear failure page shows raw
  `IntegrityError: forced v4 browser clear failure` and does not explicitly say files were restored.
  The service-level probe and post-browser DB/file inspection verify restoration; this is an error
  message clarity limit, not a second data-loss finding.
- **Coverage schema**: the v4 manifest expresses all fixed requirements as 74 checks
  (`required_cases` empty); checks are fixed by the manifest and cannot be child-elected.

## Per-original-finding result

| Original | v4 probe | Result |
|---|---|---|
| V2-A wrong structured value | V4-02 | FIXED for value/type/blank/ref; **new unit failure** |
| V2-B mail-sourced input | V4-02 | FIXED: positive/missing/tampered/wrong-field |
| V2-C record view inputs | V4-02 | FIXED: both rendered views |
| V2-D current template drift | V4-04 | FIXED: drift→partial, true tamper→untrusted |
| V2-E forged rich publication | V4-07 | **NOT FIXED**: new session/dataclass/factory/same-token paths |
| V2-F clear data loss | V4-08 | Batch FK data loss FIXED by preflight; **new quarantine restore loss** |
| F1 legacy duplicate / F3 version binding | V4-01 | PASS |
| F4/F9/F10 inputs, arithmetic, reference | V4-02 | PASS except new unit check |
| F5 multi-output / F6 candidate evidence | V4-03 | PASS (page links); L1 residual |
| F7 template contract | V4-04 | PASS |
| F8 preview/adoption | V4-05 | PASS |
| F2 public mapped E2E | V4-06 | PASS |
| Existing security/hold/mode/rule controls | V4-08 | PASS (11/12) |
| Author test-count claims | V4-00 | PASS with actual counts recorded |

**Author claim "V2-07 all checks PASS / V2 gate 7 PASS 2 FAIL" is not accepted.** V4-07 fails three
authority checks; V2-00/V2-08 stale expectations are correctly replaced by actual execution counts
and the authorized preflight/rollback controls, but the new V4-02 unit and V4-08 quarantine checks
are independent failures. Historical v2 FAIL remains historical FAIL.

## Gate matrix (fixed 74 checks)

| Probe | Focus | Checks true | Verdict |
|---|---|---|---|
| V4-00 | actual selected test execution; recorded counts/skips | 8/8 | PASS |
| V4-01 | F1 duplicate, F3 version binding | 8/8 | PASS |
| V4-02 | F4/F9/F10 inputs, mail, merged, reference, unit | 15/16 | **FAIL** (P4-V4-03) |
| V4-03 | F5 multi-output, F6 candidate evidence | 5/5 | PASS |
| V4-04 | F7 template drift vs tamper | 4/4 | PASS |
| V4-05 | F8 preview/adoption | 5/5 | PASS |
| V4-06 | public mapped E2E | 7/7 | PASS |
| V4-07 | publication authority/replay | 6/9 | **FAIL** (P4-V4-01) |
| V4-08 | security/hold/rule + clear preflight/rollback/quarantine | 11/12 | **FAIL** (P4-V4-02) |

Total **69/74 checks true**. Full per-check list: `reviews/p4-independent/v4/results/coverage.md`.
Gate raw observations and judgements: `reviews/p4-independent/v4/results/gate/raw/**`,
`.../judgements/**`. The failing child payloads still contain all 74 checks (the judge records
child exit 1), so the false checks are explicit, not omitted.

## Test-count reconciliation (V4-00)

Actual isolated run on the frozen candidate:

- targeted `test_p4_rework1.py + test_p4_review_trace.py + test_migrations.py`: exit 0,
  **47 passed**; no failures/errors.
- application suite: exit 0, **714 passed / 7 skipped** (includes `test_config.py`; excluding
  config: 700 passed / 7 skipped).
- `tests/app/test_config.py`: exit 0, **14 passed**.
- Skip reasons are recorded in `results/tests.md`: 3 missing real research mails / real parts
  sample, 2 missing `.msg` samples, 3 `pwsh` not installed, 1 insufficient real research mail
  replay. Counts are observations, not a hardcoded safety threshold; no failing test is hidden.
- Full core/commercial fixture regression (author 386/1 claim) was **not** rerun; it remains
  coordinator/main-only. Full commercial fixtures/real provider/mail/Feishu remain external.

## Browser evidence (own synthetic runtime/fake provider/core)

Built with `reviews/p4-independent/v4/browser_fixture_v4.py` on loopback 8996/8997, connected only
to my synthetic SQLite/runtime; servers were stopped afterward (both ports refused). Screenshots and
page text are under `reviews/p4-independent/v4/evidence/browser/`; machine-readable observations:
`results/browser.json`.

| Scenario | Observed |
|---|---|
| public E2E record + cell | complete chain, template verified, snapshot/reference, no audit columns |
| wrong unit | page still labels chain complete and renders `24000 WRONG_UNIT` → finding |
| missing retained mail | partial, "来源邮件文件缺失（被清理）" |
| current template drift | partial drift warning, not untrusted, business output unchanged |
| true artifact tamper | untrusted, artifact hash mismatch |
| batch clear preflight | "当前不可清空：存在已确认批次子任务…" and submit disabled; no file change |
| forced DB failure rollback | raw `IntegrityError` page; post-browser DB/files show task/provenance/mail/task files restored; no explicit UI restore message (L2) |

Relevant full-page screenshots: `e2e-record-full.png`, `e2e-cell-full.png`,
`machine-unit-wrong-full.png`, `machine-mail-missing-full.png`, `template-drift-full.png`,
`artifact-tamper-full.png`, `preflight-full.png`, `health-clear-db-failure.png`.

## Tool reliability

- v3 subprocess selfcheck after a minimal, independently justified coverage fix: **26/26 pass,
  exit 0** (`results/v3-selfcheck.txt`; `v3/results/selfcheck.json`).
- Minimal v3 fix: `complete_required_coverage` is now false for a timed-out/nonzero/invalid child
  instead of claiming complete coverage with zero observed checks. This was independently found
  when the first v4 gate summary reported 37/74 observed but "complete"; the fix is limited to
  `judge_v3.py` and does not change verdict rules. Old v3 reports/evidence remain preserved; the
  refreshed selfcheck is committed with the fix.
- The final gate used strict mode, full manifest, exact HEAD, full import/src/tests binding before
  and after each probe, raw reread hashes, and no `--only`. Binding errors final: none; raw
  integrity errors: none; judge selfcheck: true.

## Replay

```sh
cd /Users/nz/orca/workspaces/cater/cater-ai-p4-audit

# Tool selfcheck (expected exit 0, 26/26)
/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  reviews/p4-independent/v3/selfcheck_v3.py

# Full strict gate (expected exit 1 while P4-V4-01/02/03 remain)
OUT=/tmp/p4-v4-gate
/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  reviews/p4-independent/v3/run_v3.py \
  --checkout /Users/nz/orca/workspaces/cater/cater-ai-p4 \
  --expected-head 948f86f27aeef9656db12ec128283d811ca0e7fa \
  --manifest reviews/p4-independent/v4/manifests/p4-final.json \
  --output "$OUT" \
  --python /Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  --timeout 900
```

Run in an isolated cwd with inherited `CATER_*` removed and a nonexistent temporary
`CATER_ENV_FILE` (except `test_config.py`'s own temp-cwd dotenv tests). Browser fixture rebuild:

```sh
cd /Users/nz/orca/workspaces/cater/cater-ai-p4-audit
ENV="PATH=/usr/bin:/bin HOME=/tmp/p4v4 CATER_ENV_FILE=/tmp/does-not-exist-p4.env"
PYTHONPATH=/Users/nz/orca/workspaces/cater/cater-ai-p4/src:/Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app:reviews/p4-independent/v4 \
  P4_AUDIT_CHECKOUT=/Users/nz/orca/workspaces/cater/cater-ai-p4 \
  P4_AUDIT_HEAD=948f86f27aeef9656db12ec128283d811ca0e7fa \
  P4_AUDIT_PYTHON=/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  /Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  reviews/p4-independent/v4/browser_fixture_v4.py \
  --runtime /tmp/p4v4/browser-main --mode build-main
# then --mode serve-main (and similarly rollback fixture on port 8997)
```

## Commits / ownership

Only `reviews/p4-independent/v4/**` is added and `reviews/p4-independent/v3/judge_v3.py` plus its
selfcheck evidence are minimally repaired; all older v1/v2/v3 reports/results are preserved. No
production/shared tests/migrations/plans/docs, coordinator files, P5, push, merge or cherry-pick
were touched; no global permissions were changed. Final owned-asset commit is recorded by
`worker_done`.

## Unresolved limits

- **P4-V4-01** requires a real execution proof, not a freely opened session/importable dataclass/
  convenience factory, and same-token replay must reverify rather than return `_completed`.
- **P4-V4-02** requires the quarantine helper to retain/return unrestored items and the caller to
  preserve the whole quarantine (never blindly discard) when any restore fails.
- **P4-V4-03** requires a defined unit authority/normalization and a non-complete result on unit
  mismatch (or an explicit documented unit-not-verifiable contract if the requirement changes).
- L1 batch-admin route remains intentionally batch-scoped; L2 UI rollback message remains terse.
- Full commercial-fixture regression, real provider/mail/Feishu, P5 and business acceptance remain
  external. No P4 acceptance can be inferred from this failed gate.
