# P4 independent DeepSeek audit — candidate `86738bb5c6af`

**Audit verdict: P4 is NOT accepted as-is (1 blocker + 2 high + 6 medium + 1 low finding).**
The audit itself is complete: every probe is reproducible, failed observations are preserved,
and the positive P4.1/P4.4/P4.5 behaviour is evidenced. This report is the audit deliverable;
it is deliberately separate from the author's P4 acceptance claim.

| | |
|---|---|
| Candidate (exact HEAD) | `86738bb5c6af6618b7f0c95b2e908a0ae80d1cd0` (`Implement P4 review UI, model job audit, and full trace querying`) |
| Base | `d215e54e0e69f6434ba990a367981a6e130720e7` (“Verify P4 coordinator ownership transfer…”) |
| Branch / worktree | `Nicco915/cater-ai-p4-audit` at `/Users/nz/orca/workspaces/cater/cater-ai-p4-audit` |
| Reviewer | Independent DeepSeek Harness audit worker, task `task_b191a6ad094b` / dispatch `ctx_3fd0e3e087d3` |
| Environment | `/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python` (Python 3.13.5, pytest 9.1.1), isolated temporary cwd, all inherited `CATER_*` removed, non-existent temporary `CATER_ENV_FILE`, `PYTHONPATH=<this worktree>/src` |
| Scope | Offline/fake/synthetic only. No `.env`, keychain, commercial `input/output/database`, main runtime, real mail/model/Feishu service, permission change, push or P5 work. |
| Owned assets | `reviews/p4-independent/**` only; production code, shared tests/migrations, evals, `docs/testing-and-production.md` and coordinator plan files untouched. |

## 1. Summary

| Verdict count | |
|---|---|
| `PASS` | 1 probe group (`P4-A6`, permissions/async/escaping/cleanup) |
| `FAIL` | 7 (7 independent contract violations, some are facets of one root cause) |
| `BLOCKED` | 1 (P4.3 has no supported end-to-end output path) |
| `INCONCLUSIVE` | 0 |
| `INFO` | 0 |

The author's reported test counts **reproduce exactly** on this candidate:

* `tests/app/test_p4_review_trace.py`: **19 passed** (19 test functions collected).
* `tests/app` excluding config: **680 passed / 7 skipped**; `tests/app/test_config.py`: **14 passed** → total **694 passed / 7 skipped, exit 0**.
* `tests/core`: **566 passed / 5 skipped**; the remaining **20 failed + 31 errors** are all caused by the intentionally absent commercial fixtures (`input/配件/1x920_BEECS-6613427.xlsx`, `database/整机HS CODE Review 2026-03.xlsx`, `tests/core/fixtures/machine_mail.html`, `output/配件/出口台账表体.xlsx`). No application test fails and no failure is P4-caused.
* Full suite, isolated cwd: `1260 passed, 20 failed, 12 skipped, 31 errors, exit 1, 56.86s`.
* A first run that accidentally left `CATER_ENV_FILE` set made 3 dotenv tests fail; rerunning with a clean environment (as the task requires) passes them. That was an audit-environment artefact, not a product failure, and is recorded here for transparency.

Passing tests do not prove acceptance. The independent probes below find behaviour the
author's 19 tests do not cover, including a hard HTTP 500 on real historical data shape.

## 2. Acceptance matrix (README P4.1–P4.5)

| Requirement | Verdict | Basis |
|---|---|---|
| **P4.1** batch page shows recognition status, matched rule version, model proposal/validation, async jobs; pages do not pump provider | **PASS** | Browser `browser-01/02`, `browser-08`; `P4-A6` proves zero provider calls on every GET (before and after submitting a job) and explicit `suggestion_pending` / rule `@version` rendering. |
| **P4.2** exception page shows original text/cell/formula, before/after adoption difference, business issues and reason; actions separated; CSRF/Origin/Host/escaping intact | **FAIL** | Cells/formulas/checks/separation/CSRF/Origin/Host/escaping pass (`P4-A6`, browser). **Gap F8:** the page shows only “采用后将使用的字段映射” (declarative ops), no projected after-adoption values or before/after diff. **F6:** its source-cell evidence can show a sibling ticket's same-named batch asset. |
| **P4.3** trace from artifact/cell or record/field through standard value, mapping/rule/proposal, checks, approval, snapshot, template/hash; calculated values list all inputs; no invented source or false complete | **FAIL / BLOCKED** | Positive: legacy single-ticket output traces fully (`browser-03/04/13`, 14 provenance rows, template hash recorded, artifact/source hashes verified). Negative: **F2** no supported confirmed-batch output exists to trace; **F1** historical duplicate rows → HTTP 500; **F3** `?version=` not bound; **F4/F5/F10** calculated/reference/multi-workbook chains wrong or falsely labelled; **F7** template label trusted unchecked. |
| **P4.4** success/failure/cancel/reject/stale paths recorded; model id, prompt version, input/output summary and safe retained content visible; no internal thought chain | **PASS** | `browser-06/08`, job pages show provider/model/prompt/attempts/events/error/cancel reason, redacted bounded input/output; explicit statement that no chain-of-thought or lease token is shown/collected; `P4-A6` escaping. Cancellation/stale paths are exercised by the author's P4/P3 tests (all passing). |
| **P4.5** documentation distinguishes detectable tampering from admin-proof; backup/retention/cleanup effects documented and matching behaviour | **PASS** | `docs/review-and-trace.md` §5–§6, `P4-A6` missing-artifact/source degradation is an honest error/partial (no 500, no false “tampered”), symlink/path escape refused; `maintenance.backup` is a SQLite-only backup as documented; payloads bounded/redacted as documented. F2's limitation is also documented in §7 (honest, but it is an acceptance gap, not a docs gap). |
| Fixed template/output unchanged (no audit columns) | **PASS** | Author test compares header rows/cell with `templates/parts_ledger.xlsx`; browser-04 explicitly shows the template contract, recorded/current hash and “无新增审计列”. Only DB-side metadata was added (migration 20). |
| P2/P3 compatibility (ID-only model submit, stage≠adopt, confirm transaction, snapshot) | **PASS** | Full app suite green; `P4-A4` uses public stage→confirm; `P4-A6` shadow/off refusals, cross-batch 404, zero writes; no public finalize/adopt route added. |
| Hold/outbox/mail permissions unchanged | **PASS** | `P4-A4`: confirmed task stays `RECEIVED`, `execution_hold=1`, 0 artifacts, 0 outbox, no delivery; offline CLI explicitly “state_unchanged”. |

## 3. Findings

### F1 — HIGH: historical duplicate-row provenance returns HTTP 500 (concern 2)

* **Where:** `src/cater/app/review_trace.py:999-1012` — `_completeness()` does
  `warnings.append(...)` for `ambiguous_provenance` *before* `warnings = self._warnings(...)`
  assigns the local name, so any ambiguous chain raises `UnboundLocalError`.
  The web route (`src/cater/app/web/app.py:1685`) only catches `KeyError`/`CaterError`, so the
  operator receives **HTTP 500** (“Internal error…”), not an honest ambiguity warning.
* **Reproducer:** `reviews/p4-independent/probe_01_ambiguous_legacy.py` (`P4-A1`).
  A real core duplicate-part-code output is generated, then the *same* real provenance is
  converted to the pre-P4 row shape (only the new `row_index` column absent — an explicitly
  labelled synthetic legacy seed, values/source refs unchanged).
* **Observed:** `direct trace_record` → `UnboundLocalError: cannot access local variable
  'warnings'`; `GET …?record_key=SYN-AUDIT-DUP&field=qty` → **500**; `…&cell=D6` → **500**;
  a unique legacy row control → 200 `legacy_complete`. The new `row_index` duplicate path works
  (D6/D7 → values 2/1).
* **Impact:** duplicate part codes are an explicitly preserved business case; every pre-P4
  task containing one becomes untraceable after upgrade. This violates P4.3 historical
  compatibility and the task's “must degrade honestly, not HTTP 500”.
* **Minimal fix:** delete the duplicated ambiguous block (the same warning is already added by
  `_warnings`, lines 957-961) or initialise `warnings = []` before the loop; add a legacy
  duplicate-row regression test.

### F2 — BLOCKER/HIGH acceptance gap: P4.3's end-to-end chain is unreachable on the supported path (concern 1)

* **Where:** `src/cater/app/batch_offline.py:415-423` (offline report stores only
  filename/path/sha/size/kind — no template key/hash, no provenance);
  `docs/review-and-trace.md:140-143` admits the gap; the only “full chain” test is
  `tests/app/test_p4_review_trace.py:846-850`, whose own docstring calls it a fixture that
  registers artifacts itself.
* **Reproducer:** `probe_04_batch_trace_gap.py` (`P4-A4`): synthetic kit batch import →
  explicit web analyze (fake provider) → pump → web per-ticket stage → web batch confirm with
  the staged proposal → public CLI `confirm-batch-destinations` → public CLI
  `run-batch-offline`. No SQL and no manual registration.
* **Observed:** offline run returns `status=ready` with a real `出口台账表体.xlsx`
  (per-run OOXML bytes; the exact sha is recorded in `results/P4-A4.json`), but the task has **0 `task_artifacts`, 0 provenance
  rows, 0 outbox**, status stays `RECEIVED` and `execution_hold=1`; trace page says
  “当前版本没有已登记输出产物”, `?record_key=SYN-P001` → **404**; the offline report has no
  provenance and no template metadata. The author's passing full-chain test registers the
  artifact/provenance by hand after calling the core, which the task explicitly classifies as
  a component test, not an end-to-end confirmation-to-output proof.
* **Impact:** README P4.3 requires tracing from an actual output artifact through
  mapping/proposal/snapshot/template. **No supported flow produces such a registered artifact
  today.** This is a required P4 trace gap and therefore an acceptance blocker, not merely a
  P5 nicety.
* **Proposed minimal in-scope remediation (needs coordinator decision):** have
  `run-batch-offline` persist a **read-only, explicitly “offline/unreleased”** trace record for
  the run: artifact path/sha/template key+hash and the core provenance/checks/layout, in a new
  table (or a clearly scoped `task_artifacts`/provenance scope). It must not change task status,
  release `execution_hold`, create outbox rows, deliver anything, or become an adopted output;
  the trace page must label it “批次离线执行（挂起，未发布）” and never claim delivered-status
  completeness. If the coordinator instead defers P4.3 to P5, P4's acceptance must record that
  explicit exception rather than treating the fixture test as proof.

### F3 — HIGH: `?version=` is not bound to the trace query (concern 4)

* **Where:** `src/cater/app/web/app.py:1658-1687` computes `version` only for
  `task_overview`; `trace_cell()` derives the version from the artifact
  (`review_trace.py:1106`) and `trace_record()` hard-codes `int(task["version"])`
  (`review_trace.py:1179`), so the page heading and the traced data can disagree.
* **Reproducer:** `probe_03_version_binding.py` (`P4-A3`): v1 real output qty=2, one synthetic
  technical-failure reprocess (v2 `RETRY_PENDING`, no output), then an owner correction mail
  (`修正：…qty=7`) that the application auto-applies to v3 (qty=7). All supported flows.
* **Observed:** `GET /tasks/<id>/trace?version=1&record_key=SYN-AUDIT-001&field=qty` → 200,
  heading **v1**, displayed output **7** (v3); `?version=1&artifact_id=<v3 artifact>&cell=D6`
  → 200, heading v1, artifact badge v3, output 7; the reverse `?version=3&artifact_id=<v1>` shows
  2 under a v3 heading. The correct pairing v1/v1 shows 2.
* **Impact:** historical evidence can silently show the latest values under an old-version
  heading; the acceptance criterion “historical version selection” and trust in the trace are
  broken.
* **Minimal fix:** add an explicit `version` argument to both trace methods and bind
  artifact/record/provenance/checks/approval queries to it; reject an artifact or record not
  owned by that version with a clear 4xx rather than displaying it; keep the form's version.

### F4 — MEDIUM/HIGH: calculated machine values are not fully traceable (concern 3)

* **Where:** `review_trace.py:699-703` marks any `fixed/user_input/reference/computed` source
  with a non-empty `detail` as “available”; `review_trace.py:686-696` marks a computed source
  available as soon as an anchor cell is *readable*, even when the cell is blank;
  `_completeness` (978-1046) only checks `available`. Core `reconcile.py:272` records
  `unit_net_weight` as `Source(type="computed", filename/sheet/cell=<row anchor>, detail=
  "箱单组净重24000÷数量2")`; the divisor quantity is not a structured source.
* **Reproducer:** `probe_02_computed_inputs.py` (`P4-A2`): synthetic machine task with real
  core output; order number deliberately lacks the leading zero to force SO normalization.
* **Observed:** `unit_net_weight=12000`; source `computed`, available `true`, anchor
  `PL!B30` **raw = null** (the actual value comes from the NET column), detail prose only; the
  divisor qty cell is not listed anywhere. A pure `_completeness` evaluation with batch
  prerequisites would return **`complete`**; the legacy page returns `legacy_complete`.
  `so` output `0620192963` has no normalization record, and its `mail_text` source shows only
  message-id+row, no raw text.
* **Impact:** P4.3 requires calculated values to show **all** inputs; a prose string plus one
  row anchor (which can be blank) is not traceable provenance. The page can still claim
  “complete”.
* **Minimal fix (P4-safe):** treat computed/reference sources without structured input refs as
  **partial** (show “计算/参考输入未结构登记”) instead of available; do not claim complete.
  The durable fix belongs to the provenance contract: store a list of input refs (value cell +
  divisor cell + rule id/version) and the exact reference row/cell for machine-library values.
* **Low related observation (F9):** `mail_html`/`mail_text` sources are marked available unconditionally
  (`review_trace.py:706-708`) without rendering the raw row/table text, yet the chain can be
  labelled complete. The docs disclose this, but “complete” overstates the evidence; mark such
  chains partial or render the retained raw text.

### F5 — MEDIUM: record trace over a two-workbook machine task invents a value mismatch and “untrusted”

* **Where:** `trace_record()` builds a target for every artifact whose key column matches and
  emits a chain for every requested field against every target; `_field_chain` compares
  `output_value=None` (field not present in that workbook) with the recorded standard value and
  returns `matches_output=False`; `_completeness` turns that into `untrusted`.
* **Reproducer:** same `probe_02` (`P4-A2b`): machine task has `企业物料 上传.xlsx` and
  `SEM发运沟通表 上传.xlsx`.
* **Observed:** `trace_record(FAKE001, unit_net_weight)` returns two chains: N6/12000/matches
  true and `null`/null/12000/**matches false** with “输出值与标准值不一致：产物可能被改动或
  版本错配”; completeness `untrusted` and a warning. Field `so` similarly has a false chain
  from the materials workbook.
* **Impact:** every normal machine record trace (two workbooks) can be falsely marked
  “untrusted/tampered”, contradicting honest trust semantics and P4.3 acceptance (“no false
  complete status” has a mirror requirement: no fabricated tamper finding).
* **Minimal fix:** only compare fields that exist as a column in the target workbook; emit an
  explicit “该产物无此列” row otherwise; exclude absent-field chains from integrity status.

### F6 — MEDIUM/HIGH security: exception-page evidence can show a sibling ticket's same-named asset (concern 5)

* **Where:** `ReviewTraceService._batch_asset()` (`review_trace.py:1522-1526`) selects
  `ORDER BY id LIMIT 1` across the whole batch; `_issue_evidence()` (1528+) uses it for every
  candidate without a candidate/asset-hash scope, then verifies the file against *that*
  asset's hash and renders its cell.
* **Reproducer:** `probe_05_source_scope_hash.py` (`P4-A5a`): one batch, two machine tickets,
  each attaching a different workbook with the same filename `invoice.xlsx`; both have a
  `WEIGHT_ROW_INCOMPLETE` issue at `Packing list!A3` with different row labels.
* **Observed:** both candidates' issue evidence uses the first asset by id
  (`sha256=52c7…`); the candidate whose own file is the other one is shown
  `displayed_cell_raw = "AUDIT-A-ROW"` even though its own file says `"AUDIT-B-ROW"`.
  The page presents the sibling's file/cell as this ticket's original evidence.
* **Impact:** violates P4.2 “原文/单元格” accuracy and cross-ticket isolation: ticket A's
  bytes can be displayed as ticket B's evidence. Filenames are not identities.
* **Minimal fix:** resolve the asset via the candidate's `source_refs`/`source_refs.sha256`
  (or require the candidate's asset set from the plan); if a filename still maps to multiple
  hashes, show an explicit ambiguity/refusal instead of picking one.

### F7 — MEDIUM: template key/hash metadata is an unchecked core-response label (concern 5)

* **Where:** `src/cater/app/response.py:98-105` accepts any string `template`/
  `template_sha256`; `application.py:1047-1048` persists it; `review_trace._template_info`
  trusts the recorded key for the displayed contract and compares the recorded hash with the
  *current* template file.
* **Reproducer:** `probe_05` (`P4-A5b`), component trust-boundary test with an engine double
  returning a real `parts_ledger.xlsx` copy labelled either
  `template=parts_ledger, template_sha256=000…` or
  `template=machine_comm, template_sha256=<real machine_comm hash>`.
* **Observed:** both are accepted. The bogus-hash artifact is displayed as “当前模板字节与
  产物登记模板哈希不一致（模板已变更）” — a false template-change accusation; the wrong-key
  artifact is displayed as the `machine_comm` contract and `cell` tracing fails with
  “产物缺少模板工作表 'Sheet1'”, even though the actual artifact is a parts ledger.
* **Impact:** the fixed-template provenance shown to the reviewer can be wrong or misleading;
  the app does not verify the label against the bytes that were actually consumed. Real core
  output is correct (writer computes the hash), so this is a defence-in-depth gap, not proof of
  corrupted real output.
* **Minimal fix:** in `validate_core_response`, require `template` ∈ `ALL_SPECS` and
  `template_sha256` == sha256 of that template file (or mark it unverified and never display it
  as the contract); reject/flag mismatches before persistence.

### F8 — MEDIUM: P4.2 “adoption before/after difference” is not rendered

* **Where:** `src/cater/app/web/templates/batch_review.html:250` offers only
  “采用后将使用的字段映射（声明式）” plus raw evidence; no projected standard/record values,
  no before/after diff. (The only “采用前后” text is `_trace_chain.html:3,13`, about
  normalization corrections, not adoption.)
* **Reproducer/evidence:** browser `browser-01/02` page text; `grep` of the template.
* **Impact:** the reviewer must approve a proposal without seeing the values that will be
  adopted or how they differ from the current/legacy parse. README P4.2 explicitly requires
  this; it is a genuine acceptance gap (paired with F6, which corrupts the evidence side).
* **Minimal fix:** render, per field mapping, the validated extracted value (or “unresolved”)
  and a before/after row (current/standard vs after-adoption), with reason and source refs;
  no adoption decision or business write is needed to display it.

### F9 — LOW (folded observation): `mail_text` source marked available without raw text

See F4's related observation. Not counted as a separate failure to avoid double-counting the
same root cause; it is recorded in `results/P4-A2.json` (`so`).

### F10 — MEDIUM: reference-machine trace looks up the wrong version directory

* **Where:** `review_trace._reference_context` (`review_trace.py:713-714`) builds
  `tasks/<task>/<version>/references.json`, while `AppService._version_dir`
  (`application.py:1340-1341`) writes `tasks/<task>/v<version>/references.json`.
* **Reproducer:** `probe_02` (`P4-A2c`): the real `v1/references.json` exists in the isolated
  runtime, yet the trace reports “该版本未保存参考快照（历史/旧格式）”.
* **Impact:** every machine task's reference-sourced values (HS code, names, model) cannot
  show the per-version reference snapshot, so P4.3's reference-version evidence is lost even
  though it was saved. Additionally the reference source locator itself is only
  “机型库 Sheet1” with no row/cell, so the exact matched row is not traceable.
* **Minimal fix:** use `f"v{version}"`; record the matched reference row/cell (or machine
  alias+scope) in machine provenance and surface it.

## 4. Positive verifications (kept, not normalized into acceptance)

* **P4.1 rendering:** browser-01 shows recognition `suggestion_pending`, “0 条 enabled 规则命中
  （不任取）”, succeeded/recorded async job, pending proposal badge, amount/qty/weight facts;
  browser-02 shows a staged proposal with mapping digest and “已 stage（未采用）”; pages do not
  pump the provider (`P4-A6`: provider calls 0 before/after GETs, 0 after explicit analyze
  until an external pump).
* **Stage ≠ adoption:** only the batch confirm transaction adopts; review page has no adopt
  button (`browser-12`); `P4-A6` shadow stage refused with 0 stage events, 0 frozen block,
  0 tasks; off analyze refused with `ai.mode=off`, 0 new jobs, 0 provider calls; authoritative
  confirm path exercised in `P4-A4`.
* **Trace (legacy path):** real core output traced from cell B6 / record field to source
  cell/raw/hash, checks, approval/old-path applicability, template contract and recorded/current
  template hash (`browser-03/04/13`), duplicate new-row identity D6/D7 correct (`P4-A1`);
  artifact/source tamper and missing files degrade honestly (`P4-A6`, author tests).
* **Permissions/escaping:** missing CSRF → 403 on all new POSTs; cross-origin → 403; invalid
  Host → 400; cross-task artifact/record → 404; mixed query → 400; `<script>` in a provider
  error rendered as text (`browser-06`, `P4-A6`); symlink escapes outside the runtime are
  refused for artifacts and sources (`P4-A6`).
* **Rules:** enable/disable is a separate reviewer action with required reason + explicit
  confirmation and `rule_reviews` history (browser-07, `P4-A6`); no proposal adoption or task
  creation follows from rule enablement; model path never enables rules.
* **Async audit / no secrets:** job detail shows provider/model, prompt version, attempts,
  digest/complete/redactions, events, error/cancel reason, redacted bounded input/output, and
  explicitly no chain-of-thought/lease token (`browser-06/08`).
* **P4.5 behaviour documentation:** missing artifact → 200 business error “产物文件缺失”;
  missing source → 200 partial with “来源文件缺失”, not “不可信”; symlink escape → 200
  “越界”; backup is SQLite-only and retention only removes terminal task directories while
  leaving DB rows, matching `docs/review-and-trace.md` §5–§6.
* **Fixed output:** no audit column; browser-04 shows the contract columns and the explicit
  “无新增审计列” statement; author test compares the generated header with the template.

## 5. Coordinator concerns 1–5 — direct answers

1. **Supported stage→confirm→offline execution→trace:** the supported path works through
   confirm and produces a ready offline artifact, but that artifact is not registered and the
   trace has no record to follow (**F2**). A legacy-only browser trace or a self-registering
   fixture is not P4.3 evidence. There is no alternate supported registration command
   (`grep` shows only `application.py:1039` registers artifacts; offline report is not imported).
   **P4.3 is a blocker today**; minimal remediation is a read-only “offline/unreleased” trace
   record that does not release the hold.
2. **`_completeness` local `warnings`:** reproduced exactly. New per-row identity works; legacy
   NULL-row duplicate keys produce `UnboundLocalError` → HTTP 500 (**F1**). Unique legacy rows
   degrade correctly.
3. **Computed/reference detail treated as available:** reproduced. `unit_net_weight` has a blank
   row anchor + prose, divisor not traceable; with batch prerequisites `_completeness` says
   `complete`; reference values have only “机型库 Sheet1” and, due a path bug, even the saved
   reference snapshot is reported missing (**F4/F10**).
4. **`?version=` vs independent version choice:** reproduced. Record queries always use the
   current task version; artifact queries use the artifact version; the heading uses the
   requested version. v1 heading displays v3 qty=7, and simultaneous artifact/version mismatch
   is accepted (**F3**).
5. **Hash/key metadata and source scope:** the template hash is written from the actual template
   bytes by the real writer (good), but the app does not verify the response label, so a wrong
   label becomes the displayed contract or a false “template changed” warning (**F7**). Source
   file display is hash-checked, but the exception page can show a sibling ticket's same-named
   batch asset because it selects the first asset by id, not the candidate's asset
   (**F6**). Snapshot assets are candidate-scoped and snapshot verification checks asset hashes,
   which is correct.

## 6. Remediation proposal (ordered, minimal in-scope first)

1. **F1** remove the pre-assignment `warnings.append` block (or initialise the list); add a
   legacy duplicate-row regression test. Small, no behaviour debate.
2. **F3** thread the requested version through `trace_cell`/`trace_record`, reject mismatched
   artifact/record/version, and keep the version in the query form. Small.
3. **F5/F10/F4-availability** correct record-target comparison, the `v{version}` path, and mark
   computed/reference/mail sources without structured refs as `partial` instead of complete.
   Small-to-medium; the durable all-inputs/reference-row provenance belongs to the core/P3
   contract and should be coordinated before changing payloads.
4. **F6** resolve issue assets by candidate `source_refs` hash (or refuse ambiguous filenames).
   Small.
5. **F7** validate template key/hash in `validate_core_response` against `ALL_SPECS` and the
   actual template bytes; never display an unverified label as the contract. Small.
6. **F8** render projected after-adoption values and a before/after row in the review page.
   Medium UI work; no business write.
7. **F2 (blocker)** coordinator/user decision: (a) authorise the read-only “offline/unreleased”
   trace record in P4, with explicit labels and no hold/outbox/status change; or (b) formally
   defer P4.3's artifact chain to P5 and record the P4 acceptance exception. The current
   fixture-based pass cannot be accepted as P4.3 proof.

## 7. Reproduction

All probes are in `reviews/p4-independent/` and are self-contained; each uses a fresh
temporary runtime and the committed fake provider. They never read the coordinator runtime or
commercial fixtures and never make network calls.

```bash
cd /Users/nz/orca/workspaces/cater/cater-ai-p4-audit
PYTHONPATH=src /Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  reviews/p4-independent/run_all.py
```

This writes/refreshes `reviews/p4-independent/results/summary.json` and per-probe JSON and
exits 0 by design (the probe results, not the runner, carry PASS/FAIL/BLOCKED). Individual
reproducers:

| Probe | Script | Concern |
|---|---|---|
| P4-A1 | `probe_01_ambiguous_legacy.py` | legacy duplicate rows / HTTP 500 |
| P4-A2, A2b, A2c | `probe_02_computed_inputs.py` | computed inputs, multi-workbook false mismatch, reference path |
| P4-A3 | `probe_03_version_binding.py` | `?version=` binding / historical values |
| P4-A4 | `probe_04_batch_trace_gap.py` | supported stage→confirm→offline→trace gap |
| P4-A5a/A5b | `probe_05_source_scope_hash.py` | cross-candidate evidence, template label trust |
| P4-A6 | `probe_06_permissions_cleanup.py` | CSRF/Origin/Host, off/shadow, escaping, cleanup, symlinks |

Test evidence (isolated cwd, all `CATER_*` removed, non-existent temporary `CATER_ENV_FILE`):

```bash
env -i PATH=/usr/bin:/bin HOME=/tmp/audit-cwd \
  CATER_ENV_FILE=/tmp/audit-cwd/no.env \
  PYTHONPATH=$PWD/src /Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  -m pytest -q tests/app                 # 694 passed, 7 skipped
env -i ... -m pytest -q tests            # 1260 passed, 20 failed, 12 skipped, 31 errors
# core failures/errors are all missing commercial fixtures; no app failure
```

## 8. Browser evidence (Orca embedded browser)

Captured against `browser_fixture.py` on `127.0.0.1:8993` (isolated `/tmp/p4-browser-fixture`,
real SQLite + real core output + fake provider; no coordinator browser/runtime/credentials).
The app was driven as a user would: navigation, form select/fill/click for the explicit
`ai.mode=assisted→off` audit switch, screenshots, page reads, source-link snapshot and an
artifact-download click.

| File | Case |
|---|---|
| `evidence/browser-01-review-pending.*` | P4.1/P4.2 exception page, suggestion pending, async job, checks |
| `evidence/browser-02-review-staged.*` | staged proposal (preparation, not adoption) |
| `evidence/browser-03-trace-cell-top.png`, `browser-03-trace-cell.md` | trace overview from a real output |
| `evidence/browser-04-trace-chain.png` | full chain: source/hash/checks/approval/template, no audit column |
| `evidence/browser-05-cross-ticket-404.*` | cross-ticket artifact denied with no data leak |
| `evidence/browser-06-model-job-escaped.*` | provider `<script>` rendered escaped (not executed) |
| `evidence/browser-07-rules.*` | independent rule review with reason/confirmation/history |
| `evidence/browser-08-model-jobs.*` | model job audit list (success/pending, no pump) |
| `evidence/browser-09-settings-off-audit.*` | explicit ai.mode switch with audit reason |
| `evidence/browser-10-review-off-unavailable.*` | off/unavailable refusal notice |
| `evidence/browser-11-trace-source-links.txt` | source/artifact links captured with URLs; download works |
| `evidence/browser-12-batch-confirm-page.*` | adoption only inside confirm transaction, tasks held |
| `evidence/browser-13-trace-record.*` | record/field trace |
| `evidence/MANIFEST.json` | SHA-256/size/description for every evidence file |

## 9. Limitations of this audit

* Commercial fixtures are absent by design; the coordinator/main-tree must run those
  commercial tests. Their failures here are missing files, not P4 regressions, and are not
  hidden or counted as passes.
* The browser fixture uses the committed `FakeModelProvider` and synthetic kit/machine
  workbooks; fixture IDs are random per build, so screenshots are reproducible in behaviour
  but not byte-identical. No real mailbox/model/Feishu service was contacted.
* The F7 component test uses an engine double to model an adversarial core response; it is
  labelled a defence-in-depth observation, not a business rejection or proof that real core
  output is corrupted.
* `P4-A2`'s “complete with batch prerequisites” observation is a pure `_completeness` logic
  evaluation with labelled placeholder snapshot/mapping inputs; it does **not** claim that an
  approval exists. The observed real legacy label is `legacy_complete`.
* This audit did not modify production code, tests, migrations, docs outside
  `reviews/p4-independent/**`, or plan/coordinator files, and did not push. Coordinator owns
  integration and the F2 decision.
