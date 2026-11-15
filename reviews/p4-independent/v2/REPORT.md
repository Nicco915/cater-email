# P4 independent re-audit v2 — candidate `8705e353f1ae`

**Verdict: P4 is still NOT accepted, but most v1 blockers are fixed.**
The fresh checkout-bound audit found **6 genuine v2 findings** (2 high, 4 medium) plus
residual limits. The full public mapped-proposal → offline `--register-trace` → artifact+record
trace now works and leaves production state unchanged; F1, F3, F5, F8 and F10 pass. The
remaining failures are in F4 (wrong input value accepted as complete; mail-sourced structured
input not resolved; record view doesn't render structured inputs), F7 (historical
verified-at-execution relabelled untrusted when the current template changes), and the new
publication/clear surfaces (in-process rich payload can mint a verified catalog run; clear-test-
data fails with a FK after deleting files). The audit deliverable is complete; P4 acceptance is not.

| | |
|---|---|
| Candidate (exact) | `8705e353f1ae71e99e3db407a001a234c4a714b5` (“P4 rework: clear offline trace rows/files with test data”) |
| Checkout | `/Users/nz/orca/workspaces/cater/cater-ai-p4`, branch `Nicco915/cater-ai-p4`, tracked-clean before/after |
| Base | `86738bb` (P4 first implementation) |
| Audit worktree | `/Users/nz/orca/workspaces/cater/cater-ai-p4-audit`, branch `Nicco915/cater-ai-p4-audit`, HEAD `513b1db` while auditing |
| Reviewer | Independent DeepSeek Harness, task `task_20177037e4b4` / dispatch `ctx_52abf092ff22` |
| Strict gate | `reviews/p4-independent/v2/results/gate/summary.json` — **exit 1**, 5 PASS / 4 FAIL / 0 BLOCKED / 0 INCONCLUSIVE; selfcheck PASS; binding stable |
| Baseline | `reviews/p4-independent/REPORT.md` + results/evidence at `513b1db` are preserved unchanged as historical facts |

## 1. Audit method (v2 tooling)

The v1 runner hardcoded its own audit-tree `src` and candidate. The v2 runner fixes that:

* `run_v2.py --checkout <path> --expected-head <hash> --output <dir>` resolves the selected
  checkout, **fails before running** on a wrong HEAD, dirty tracked tree, or missing
  `src/cater` / `tests/app`, and rechecks HEAD + cleanliness after execution. A deliberate
  wrong-head run (`deadbeef…`) exited 2 with
  `"checkout head '8705e35…' does not match --expected-head …"` and ran no probes.
* Every probe runs in a fresh subprocess with `PYTHONPATH=<selected checkout>/src:<selected
  checkout>/tests/app:<v2dir>`, an isolated temp cwd, all inherited `CATER_*` removed and a
  non-existent temporary `CATER_ENV_FILE` (the test-count probe deliberately omits the env-file
  override so dotenv tests can use their own temporary cwd).
* Probes import `cater.app.application` / `cater.core.api` / `helpers` and assert their files
  are under the selected checkout; there is no fallback to the audit tree.
* The strict judge derives the verdict from frozen raw observation payloads, never from a
  probe's own claim. Default gate exits **0 only if every required probe is PASS**, the
  selfcheck passes, and the checkout binding is stable. `--mode diagnostic` still exits nonzero
  on failure and is explicitly not a green gate.
* `judge.selfcheck()` proves reject+unauthorized-write → FAIL, unexpected error → FAIL,
  missing required observation → INCONCLUSIVE, empty/non-bool checks → INCONCLUSIVE,
  child nonzero/no payload → INCONCLUSIVE, all required true → PASS.
* Raw payloads (exit/stdout/stderr/frozen payload + hashes) are in
  `v2/results/gate/raw/`; the summary and binding are alongside them.

Run:

```bash
cd /Users/nz/orca/workspaces/cater/cater-ai-p4-audit
/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  reviews/p4-independent/v2/run_v2.py \
  --checkout /Users/nz/orca/workspaces/cater/cater-ai-p4 \
  --expected-head 8705e353f1ae71e99e3db407a001a234c4a714b5 \
  --output reviews/p4-independent/v2/results/gate
# actual result: exit 1 (gate_pass false; 5 PASS / 4 FAIL)
```

## 2. Strict gate results

| Probe | Requirement | Verdict | Failed checks |
|---|---|---|---|
| V2-00 | claims/tests | PASS | — |
| V2-01 | F1 + F3 | PASS | — |
| V2-02 | F4/F9/F10 | **FAIL** | `wrong_input_value_not_complete`, `so_structured_input_resolved`, `record_view_expands_structured_inputs` |
| V2-03 | F5 + F6 | PASS | — |
| V2-04 | F7 | **FAIL** | `history_current_template_change_not_false_corruption` |
| V2-05 | F8 | PASS | — |
| V2-06 | F2 public E2E | PASS | — |
| V2-07 | F2 publication authority | **FAIL** | `in_process_forged_context_rejected` |
| V2-08 | security/async/clear | **FAIL** | `clear_test_data_offline_rows_files_consistent` |

The candidate is clean at `8705e35` before and after; no probe read the main/author runtime,
credentials, commercial fixtures, mail or model service. All browser/evidence data is synthetic.

## 3. Original v1 findings → v2 behaviour

| v1 finding | v2 observation | Status |
|---|---|---|
| **F1** legacy duplicate `_completeness` → HTTP 500 | Legacy duplicate provenance (synthetic pre-P4 row shape) now returns 200, `partial`, explicit “多个同键来源行” warning, `matches_output=None`; no duplicate is guessed. New row identity D6/D7 remains exact (2/1). | **FIXED** (V2-01, browser-04) |
| **F3** `?version=` unbound; v1 showed v3 value | `?version=1` binds overview/record/artifact; v1 shows qty 2, v3 shows 7; cross-version artifact requests are 400 in both directions, nonexistent version 400; old callers omitting version keep documented compatibility. | **FIXED** (V2-01, browser-05/06) |
| **F4/F9** one anchor + prose; blank cell complete | Machine net weight now has two structured inputs (net weight total S30=24000, qty M30=2) with real cells/hashes and `per_unit_net_weight@1`; SO has raw→normalized operation and retained mail row/hash; reference selection has exact row/value and v-prefixed snapshot; merged sources are structured; allocated I/J/qty/net/fee/M/N/O/P inputs are arithmetically correct. **But** a wrong input value is still accepted as complete, mail-sourced structured inputs are unresolved, and the record view doesn't render the input block. | **PARTIAL / FAIL** (V2-02; findings V2-A/B/C) |
| **F2** no supported confirmed-batch output chain | Public web import → fake analysis → server proposal → preview → stage → **only** confirm transaction → CLI destination → CLI `run-batch-offline --register-trace` produces an `offline_trace_*` run and an `offline_unreleased` artifact/record trace through proposal/mapping/checks/approval/snapshot/template/reference. Task stays `RECEIVED`, v1, hold, 0 task_artifacts, 0 outbox, 0 mail; content boundary digest unchanged. Default `run-batch-offline` registers nothing. | **FIXED for the acceptance path** (V2-06) |
| **F5** two-workbook record reported false mismatch/untrusted | Field absent from one workbook is N/A; only relevant chains compare; machine record/all-fields trace is `legacy_complete`, no false mismatch; cell views in both workbooks work. | **FIXED** (V2-03) |
| **F6** sibling same-named asset displayed | Issue evidence resolves only through the candidate's own `source_refs` hash; both candidates show their own label/file; the page shows own original cell. Batch-wide asset download endpoint still accepts another asset id directly (observation, see L2). | **FIXED for review evidence** (V2-03, browser-08) |
| **F7** unchecked template labels | Real output is `template_verified=1`, contract/hash displayed; bogus hash, unknown key, wrong key, and mutated protected header are `verified=0`, no trusted contract, no false “template changed”; cell trace refuses. **But** when a verified artifact's current template later changes, completeness becomes `untrusted` with “模板已变更”, conflating current template drift with corrupt historical provenance. | **PARTIAL / FAIL** (V2-04; finding V2-D) |
| **F8** no before/after adoption diff | Pending proposal previews real validated records: raw values, proposed standard values, changes, unknowns, sources; page labels “仅预览，未写入”; zero stage/adopt/write; stale proposal is refused as old plan; duplicate-part-code proposals are rejected by the real validator so no duplicate preview is fabricated. | **FIXED for valid proposals** (V2-05, browser-01); duplicate-preview coverage remains a limit (L3) |
| **F10** wrong reference path | Machine reference lookup uses `tasks/<task>/v1/references.json`; exact model/scope/field row/value and snapshot hash match; tampered snapshot degrades (no current-DB fallback). | **FIXED** (V2-02, browser-03) |

## 4. v2 findings

### V2-A — HIGH: a wrong structured input value is accepted as complete

* **Where:** `src/cater/app/review_trace.py:763-799` (`_cell_evidence` reads the cell and sets
  `available=True` without comparing `entry["value"]` to the cell's raw value);
  structured inputs are assembled at `1065-1082`; computed availability is granted at
  `1090-1104` if every input is “available”.
* **Reproducer:** `probe_02_f4_f9_f10.py` in V2-02. A real machine task is used; its
  `unit_net_weight` provenance is copied with only the structured `qty` input value changed
  from `2` to `3` (source cell/hashes unchanged; synthetic adversarial provenance fixture,
  not an end-to-end claim). This is a negative tamper test, explicitly labelled.
* **Observed:** input values `["24000","3"]`, source cell raw still `2`; `source.available`
  `true`, no warning, completeness `legacy_complete`. A wrong input value therefore passes as
  complete. Expected: the input must be marked unavailable/mismatched and completeness partial,
  never complete.
* **Impact:** the requirement explicitly says a wrong input value/ref cannot be complete;
  a real metadata bug would be invisible and the “all inputs are real” claim is unverified.
* **Fix:** in `_cell_evidence`, compare a structured input's declared value to the resolved cell
  raw value (and type/unit where applicable); propagate mismatch into source availability and
  completeness. Add a regression test for wrong value/ref and a blank anchor.

### V2-B — MEDIUM: mail-sourced structured input is unresolved while the chain claims complete

* **Where:** `_cell_evidence` (763-799) handles file/cell and `fixed/user_input/reference/
  computed`, but not `mail_html`/`mail_text`; those fall through to “来源没有文件/单元格定位”.
  `_mail_evidence` (801+) already knows how to reconstruct the retained raw row.
* **Reproducer:** V2-02, machine SO field: the structured input `order_raw` has
  `type=mail_text message_id=… row=3`; the chain-level `source.mail` is available with the raw
  row/hash, but `source.inputs[0].available=false` with reason “来源没有文件/单元格定位”.
* **Impact:** the page would show an unavailable input inside a complete chain; every input is
  not actually resolved to its raw mail/table scope, contrary to F4/F9.
* **Fix:** delegate structured-input evidence for mail kinds to `_mail_evidence` and make
  completeness depend on it; add a mail-source input test.

### V2-C — MEDIUM: record/field trace page omits structured inputs/operation/reference/mail/merged

* **Where:** `src/cater/app/web/templates/trace.html`: the cell branch includes
  `_trace_chain.html` (line 244), but the record branch (starts line 246) only renders its own
  source cells and `_trace_context.html` (line 286); it never includes `_trace_chain.html`.
  Therefore the new “计算/规范化操作”, “结构化计算输入”, reference, mail and merged-source
  blocks are invisible on record/field queries, even though the API result contains them.
* **Reproducer:** V2-02 HTTP check: `/tasks/<machine>/trace?record_key=FAKE001&field=
  unit_net_weight` renders 200 without `net_weight_total` / “计算/规范化操作” while the same
  chain via `artifact_id=…&cell=N6` renders both. Browser `browser-03-inputs.md` (record) vs
  `browser-03-cell-inputs.png` (cell).
* **Impact:** F4/F9 require record/field trace to show every input; the browser record view
  does not, so artifact-only evidence cannot substitute for the required record trace.
* **Fix:** render the shared `_trace_chain.html` (or an equivalent input/operation/reference/
  mail block) inside the record loop; add a UI regression test for both views.

### V2-D — MEDIUM: historical verified-at-execution is relabelled `untrusted` when today's template changes

* **Where:** `review_trace.py:449-475` records `verified=True` from execution-time validation;
  `_completeness` (`1510`) treats `template.hash_match is False` as `untrusted`, and
  `_warnings` (`1452-1453`) says “当前模板字节与产物登记模板哈希不一致（模板已变更）”.
* **Reproducer:** V2-04. A real verified parts artifact is traced; the template directory used
  by the trace is replaced with an edited copy (A1 changed) after execution. Artifact bytes and
  business values are unchanged.
* **Observed:** `template.verified=true`, `hash_match=false`, completeness `untrusted`, label
  “不可信（哈希/值一致性复核失败）”, warning “模板已变更”. The artifact was verified against the
  bytes consumed at execution, but the trace now calls the historical provenance/business value
  corrupt solely because today's template differs.
* **Impact:** contradicts the design-review requirement to distinguish “verified at execution”
  from “today's template version” and not mislabel current changes as corrupted historical data.
  It is also the author-claim mismatch: “current template changes do not relabel historical data
  as corrupt” is not true for verified outputs.
* **Fix:** keep `verified=true` as execution-time evidence, report current-template drift as a
  separate **partial/historical** status (or retain the consumed template bytes), and reserve
  `untrusted` for artifact/value/snapshot mismatches. A current template change is not proof
  that the historical artifact or its business fields are corrupt.

### V2-E — MEDIUM (publication authority): a rich in-process payload can mint a “verified” run

* **Where:** `src/cater/app/offline_trace.py:349-497` (`_begin_execution`) accepts report,
  report bytes, response, artifact/output paths, reference payload, destination and boundary
  digests from its caller and returns a token; `publish` then writes the catalog. The docstring
  says only `BatchOfflineRunner` calls it, but that is naming, not an authorization boundary.
* **Reproducer:** V2-07. The public CLI has no payload import fields (`--register-trace` only;
  parser check passes). Separately, an in-process caller constructs a report/response with a
  fabricated provenance row (`unit_price=999999`) and calls `_begin_execution`; publish accepts
  it and the catalog stores the fabricated value with integrity ok.
* **Observed:** forged run created, catalog provenance `unit_price=999999`; no error. This is
  explicitly a **component/defence** test, not a public CLI path. The same-key replay with
  changed metadata silently returns the existing verified run (changed value ignored); at least
  it does not mix metadata, but it does not warn either (L4).
* **Impact:** the “server-owned execution context” is not unforgeable; any in-process code (or
  a future wrapper/plugin) can publish fabricated provenance as verified trace metadata.
  No public remote/HTTP/CLI path can do this today, so it is not a remote exploit, but it
  contradicts the claimed trust boundary and the coordinator’s “private naming is not proof”
  requirement.
* **Fix:** keep the execution context strictly inside the runner (do not expose a method
  accepting the rich payload), or bind it to an unforgeable token created only by the runner’s
  process and verify the runner’s execution identity; reject a second context for an existing
  run when the normalized truth differs, with an explicit error.

### V2-F — HIGH: `clear_test_data` deletes files, then fails FK with confirmed batch tasks

* **Where:** `src/cater/app/application.py:2069-2110`: task/mail/offline-run files are removed
  **before** the DB transaction; the deletion list does not include `batch_tasks` (and the
  schema has `batch_tasks.task_id REFERENCES tasks(id)`, `migrations.py:622-634`). Deleting
  `tasks` therefore raises `FOREIGN KEY constraint failed` after the files are already gone.
* **Reproducer:** V2-08. A synthetic runtime has a confirmed held batch task and one registered
  offline run; `clear_test_data(confirm=True)` is called after the guard/symlink/backup checks.
* **Observed:** `IntegrityError: FOREIGN KEY constraint failed`; afterwards 3 task rows and 1
  offline run row remain, while `runtime/tasks` has 0 child dirs and `runtime/offline-runs` has
  0 child dirs. The backup was created but not returned as a successful result. Guard tests
  pass: symlinked `offline-runs` is refused before deletion (outside file preserved), and
  missing confirmation is refused; a runtime without batch tasks clears successfully.
* **Impact:** a supported destructive admin operation can leave the database claiming files
  that no longer exist, breaking trace/provenance after an error. This is exactly the kind of
  partial deletion the docs claim is avoided (“文件删除失败即中止且不改数据库” only covers the
  file phase, not a later DB failure).
* **Fix:** either include batch/mapping rows in the clear transaction (ordered with FKs), or
  make clear fail with a preflight check for batch tasks **before** deleting any file; in all
  cases a DB failure must not leave files deleted. Add an integration test with a confirmed
  batch task + offline run.

## 5. Residual observations / limits (not gate failures)

* **L1 (F6 download scope):** the pre-existing `/batches/{id}/assets/{asset_id}` route still
  serves any asset in the batch (`web/app.py:1410-1422`, `batches.asset_for_download` only checks
  batch membership). The review page links the candidate's own asset and the issue evidence is
  candidate-scoped, but a crafted URL can still open a sibling ticket's attachment in the same
  batch. This is batch-admin scope, not a new P4 surface; report as residual risk if
  “links/downloads must be candidate-scoped” is read strictly.
* **L2 (F8 duplicate preview):** a duplicate-part-code model proposal is rejected by the real
  validator (`DUPLICATE_IDENTITY`), so no duplicate-row before/after preview can be projected.
  No preview is fabricated (honest refusal), but the F8 “duplicate rows” coverage is not
  demonstrated; a future rule/profile with explicit row identity is needed to exercise it.
* **L3:** `same_key_changed_metadata` returned the existing run and ignored a changed input
  provenance value with no warning. It does not mix the value into the catalog, but the caller
  receives success for different metadata; see V2-E fix.
* **L4:** template verification is current-contract + artifact-structure, not retained consumed
  bytes. Real outputs are correct; historical partialness/current drift is V2-D.
* **L5:** retained offline-run report bytes are hash-bound, but only selected report fields are
  semantically compared; a caller who can invoke `_begin_execution` can keep a fabricated
  report with different records/content hash and still publish response truth (part of V2-E).

## 6. Positive evidence (verified, not acceptance)

* **F2 full public E2E (V2-06):** web import (303) → fake analysis (303, one provider call) →
  pending proposal → preview section visible → stage (303, one stage event) → confirm (303,
  proposal adopted, task `RECEIVED` v1, hold) → CLI destination (exit 0) → CLI
  `run-batch-offline … --register-trace` (exit 0) → run `offrun_…`, one artifact, manifest/
  report/references present, reference file hash equals catalog hash; task fingerprint and
  boundary digest identical before/after; 0 task_artifacts, 0 outbox, 0 mail; UI labels
  “批次离线执行（挂起，未发布）”, no production artifact download link; artifact B6 and record
  unit_price trace `complete` with mapping origin proposal, proposal digest, checks, approval
  (`confirmed_by=web-admin`, adopted decision, one stage event), verified snapshot and
  template; default CLI without the flag creates no catalog row/directory (runs 1→1).
* **F1/F3:** V2-01 all checks pass; legacy duplicate 200/partial/no guessed value; new D6/D7
  identity exact; version v1 qty 2 vs v3 qty 7, both cross-version directions 400, nonexistent
  400; browser `browser-04/05/06`.
* **F5/F6:** V2-03 all checks pass; one relevant chain N6, all-fields no false mismatch,
  completeness legacy_complete; both same-name candidates show their own file hash and label
  (`AUDIT-A-ROW`/`AUDIT-B-ROW`); browser `browser-08`.
* **F8:** V2-05 all checks pass; real preview records part_code/qty/unit_price raw/proposed/
  sources, 2 records, zero stage/task/frozen block; page “采用前 / 采用后预览”, “仅预览，未写入”,
  no adopt button; stale plan error `旧方案`; duplicate proposal honestly refused.
* **F4/F10 structured values (positive part of V2-02):** net weight inputs S30=24000 and
  M30=2 with hash-verified file, operation `per_unit_net_weight@1`; SO before/after and retained
  mail row/hash; reference row 0 value 8429510000 with snapshot hash equal to the actual
  v-prefixed file; merged 2 sources; allocated fee/amended/final-unit/final-line arithmetic
  matches independently recomputed values (`fee=6`, amended 69, final unit 11.5, final line
  69.00), all required inputs present, original vs final distinct.
* **F7:** V2-04 real output `template_verified=1`, contract/hash displayed; bogus hash/unknown
  key/wrong key/mutated protected header all `verified=0`, no contract, no false “template
  changed”, cell trace refused; artifact bytes unchanged. Browser `browser-07`.
* **Security/async/clear guards (V2-08):** pages do not pump (0 provider calls/0 jobs); off
  refuses analyze with `ai.mode=off` and zero new jobs; shadow refuses stage with zero stage
  events/frozen block/tasks; CSRF 403, cross-origin 403, invalid Host 400, cross-task 404,
  mixed query 400; script provider error escaped; rule enable is a separate reviewed action with
  no tasks; missing artifact is an honest 200 business error; clear guards refuse a symlinked
  `offline-runs` catalog (outside file preserved) and unconfirmed clear; baseline clear without
  batch tasks succeeds with a backup.
* **Test claims (V2-00):** 38 P4+migration tests pass; application suite 705 passed/7 skipped
  (691 excluding config + 14 config); imports came from the selected checkout. Full core was
  not run; commercial fixtures remain coordinator/main-only. These are claims reproduced, not
  acceptance proof.

## 7. Browser evidence (Orca embedded browser, own isolated runtime)

Built and served by `v2/browser_fixture_v2.py` on `127.0.0.1:8995` with a synthetic runtime,
real core output and the committed `FakeModelProvider`; no author/coordinator runtime or
browser, no credentials, no real mail/model/Feishu. The fixture was built and served outside the
audit checkout; its random IDs are recorded in `evidence/browser-*.md` and the final fixture
JSON was temporary (not committed). Evidence files and SHA-256 are in `evidence/MANIFEST.json`:

| Case | Evidence |
|---|---|
| F8 real before/after preview | `browser-01-preview.png/md` |
| F2 offline UNRELEASED artifact/record trace | `browser-02-offline-trace-*`, `browser-12-offline-record.*` |
| F4 structured inputs (cell view) | `browser-03-cell-inputs.png/md`; record-view omission in `browser-03-inputs.md` |
| F1 legacy duplicate partial | `browser-04-duplicate.*` |
| F3 v1 binding / cross-version refusal | `browser-05-version-v1.*`, `browser-06-version-refusal.*` |
| F7 unverified template | `browser-07-unverified-template.*` |
| F6 same-name candidate evidence | `browser-08-same-name.*` |
| Cross-ticket 404 | `browser-09-cross-ticket.*` |
| Explicit off switch + off/unavailable review | `browser-10-settings-off.*`, `browser-11-off-review.*` |

## 8. Claims vs observations

* Author claims all F1–F10 repaired. Observed: F1, F3, F5, F8, F10 pass; F2’s public path passes
  but publication authority/clear have new findings; F4/F9 remain incomplete (V2-A/B/C); F7
  historical/current distinction fails (V2-D).
* Reported 38 P4+migration, 691 app/7 + 14 config: reproduced exactly (705/7 + 14; 38 targeted).
  Synthetic core 386/1 claim was not independently rerun; commercial fixtures absent.
* Reported 17 browser screenshots: this audit independently captured its own suite; the author’s
  browser artifacts were not used as acceptance evidence.
* “No SQL forging approvals/provenance/snapshots to prove the integrated path”: the positive E2E
  used only web/CLI flows (no SQL, no manual catalog/registration). SQL/provenance tampering
  appears only in negative/component probes and is labelled.

## 9. Acceptance verdict and handoff

P4.1, P4.4, P4.5, fixed-template/output, P2/P3 compatibility, F1, F3, F5, F6 review evidence,
F8, F10 and the new F2 public E2E are supported by this audit. **P4 is not acceptable as-is**
because:

1. V2-A/V2-B/V2-C (F4/F9 input correctness + record UI),
2. V2-D (F7 historical/current template distinction),
3. V2-E (publication execution-context authority),
4. V2-F (clear-test-data FK/data-loss inconsistency).

Coordinator/implementer should fix these and return a new candidate; the auditor must rerun a
fresh strict gate. No production/business code, shared tests/migrations, coordinator plan files or
the v1 baseline report were modified; no push, merge, cherry-pick, P5 or real provider/mail work.
The v1 `513b1db` assets remain the historical record of the first audit.
