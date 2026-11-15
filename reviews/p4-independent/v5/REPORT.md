# P4 independent final audit v5 — aca92a7 PASSES the mandatory gate

**Audit result: PASS for the audited scope.** Strict v3 full gate: **9/9 probes PASS,
84/84 fixed checks true, exit 0, `gate_pass=true`, `acceptance_complete=true`.**
No new blocking finding was reproduced. Audit delivery and P4 independent acceptance are
separate from coordinator/main integration, full commercial fixtures, real provider/mail/Feishu
traffic and P5.

| | |
|---|---|
| Task / dispatch / from | `task_cdf4602bd7ea` / `ctx_16e9e6006bee` / `term_26b90619-222f-44e7-b359-b1d6ec55c423` |
| Target (read-only) | `/Users/nz/orca/workspaces/cater/cater-ai-p4` @ `aca92a777ee9ecca4de3923805d2012419b84d66` |
| Candidate branch | `Nicco915/cater-ai-p4`, tracked clean, implementation idle |
| Audit tree | `/Users/nz/orca/workspaces/cater/cater-ai-p4-audit`, branch `Nicco915/cater-ai-p4-audit` |
| Source tree SHA-256 | `c7032f1a2891679ab083f802f0a487291d104646c8fa1b4ce0bf6b06a32c901c` |
| Tests tree SHA-256 | `2e0114ee07afef5238468ba219dde7ca41b4bb1df86d034cf406e7ab35c6d30c` |
| Manifest | `reviews/p4-independent/v5/manifests/p4-final.json` — SHA-256 `495459b6ced9c330271c325d4baab8837f73141e35b9a75ad895a3ef9d1affe4` |
| Gate summary | `reviews/p4-independent/v5/results/gate/summary.json` — SHA-256 `a9a828afb8ee1b805eb0f206cda87549fd205774e6cc864177c1b4c6672dfb13` |
| Browser observations | `reviews/p4-independent/v5/results/browser.json` — SHA-256 `5b1a89abb306345393e955903e4cf6bcbe272318de3259d8088c8a5335444dc4` |
| Gate command | strict, full manifest, no `--only`, exact full HEAD |
| Gate exit | **0** |

I read the full assignment, README/contracts/original P4 task, the rework3 design/reply appendix,
the author claims appendix and the frozen candidate source/tests. Author claims were treated as
claims, not acceptance. No author runtime/browser/evidence, commercial input/output/database, main
runtime, `.env`, keychain, real provider/mail/Feishu or network was used.

## Per-original-finding result

| Finding | v5 result | Evidence |
|---|---|---|
| **V4-01** freely opened registry session + importable dataclass/factory minted a verified run; same token returned old success | **FIXED** | `V5-07`: old symbols gone/not importable; only `run_task(register_trace=True)` owns real `CoreProcessEngine` execution; register+injected callback refuses before output/callback/catalog; non-register callback compatible; same-key changed truth refuses with zero new rows; report/artifact/reference/boundary tamper zero rows; corrupt replay and symlink escapes refused; real CLI/run_task positive verified. |
| **V4-02** partial move + restore failure discarded quarantine and deleted originals | **FIXED** | `V5-08`: batch preflight before backup/files; nonbatch success; first-root and later-root partial moves restore all; transient restore failure restores all with actionable message; persistent restore failure retains the whole quarantine with `recovery-manifest.json` original→retained/hash mapping; conflicting new source bytes are never overwritten; manifest-write failure preserves raw bytes and reports the raw path/error; DB trigger failure restores; symlink refusal. Browser shows restored vs retained/needs-action messages. |
| **V4-03** wrong declared unit stayed `legacy_complete` | **FIXED** | `V5-02`: finite typed-name unit authority (KG/UNITS/CURRENCY/IDENTIFIER), valid aliases complete, missing unit partial, wrong dimension untrusted, arbitrary wrong unit untrusted, both cell and record HTML show the unit reason; genuine machine/allocated inputs remain complete with correct arithmetic and units. |

Earlier V2-A–F, F1–F10 and security/hold/template controls remain passing; the v4 `948f86f`
6 PASS / 3 FAIL / 69/74 history is preserved unchanged.

## Gate matrix (84 fixed checks)

| Probe | Focus | Checks | Verdict |
|---|---|---|---|
| V5-00 | actual selected test execution, counts/skips | 8/8 | PASS |
| V5-01 | F1 duplicate, F3 version binding | 8/8 | PASS |
| V5-02 | F4/F9/F10 inputs, units, mail, merged, reference, allocated | 22/22 | PASS |
| V5-03 | F5 multi-output, F6 candidate evidence | 5/5 | PASS |
| V5-04 | F7 template drift vs true tamper | 4/4 | PASS |
| V5-05 | F8 preview/adoption | 5/5 | PASS |
| V5-06 | public mapped E2E | 7/7 | PASS |
| V5-07 | execution authority, callback compatibility, replay | 9/9 | PASS |
| V5-08 | clear preflight/restoration/retained recovery + security | 16/16 | PASS |

Full per-check list: `reviews/p4-independent/v5/results/coverage.md`.
Latest v3 tool selfcheck: **26/26 pass, exit 0** (`results/v3-selfcheck.txt`). The accepted v3
runner performed full HEAD/import/src+tests binding before/after every probe, raw reread hashes,
mandatory child exit 0 and complete fixed coverage. Binding/target errors and raw-integrity errors
are empty in the gate summary.

## Units detail (V5-02)

- Genuine machine `net_weight_total` KG and `qty` UNITS stay complete; alias `kgs` is accepted;
  record and cell views render the same values/units.
- `WRONG_UNIT`, `USD` on KG, and missing unit make the input unavailable and the chain
  non-complete; both views show the precise authority reason.
- Retained mail input field `order` binds IDENTIFIER; missing/tampered retained mail is partial and
  not silently completed.
- Allocated final trace exposes all eight inputs with KG/UNITS/CURRENCY units, original→fee→
  amended→final arithmetic, ROUND_HALF_UP(2), qty semantics and fees-once; independently
  recomputed values match.
- Numeric/text/leading-zero/formula-cache semantics and reference v{version}/run snapshot checks
  remain covered by V5-02/V5-03/V5-06.

## Quarantine detail (V5-08)

| Scenario | Observation |
|---|---|
| confirmed batch + offline run | `batch_tasks` blocker before any backup/file/DB change; submit disabled |
| supported non-batch clear | succeeds, backup exists, no quarantine |
| real DB trigger failure | all original paths/hashes and DB restored; no quarantine; message says restored |
| first-root/later-root partial move | all moved originals restored; DB unchanged; message says restored |
| transient restore failure | all originals restored; no quarantine |
| persistent restore failure | DB unchanged; quarantine retained; 10/10 original files mapped with matching retained SHA-256; no extra files; explicit needs-action message/path |
| concurrent new source | new bytes unchanged; original bytes retained/mapped; DB unchanged |
| manifest write failure | raw quarantine bytes retained; message reports manifest failure and raw path; no false complete manifest |
| symlinked catalog | refused; outside bytes preserved; no deletion |

Actual browser-visible messages:

- Restored: `数据库未改动；全部 2 项已检查并恢复到原路径；安全备份：...`
- Retained: `0 项已恢复，1 项未恢复或遇到并发冲突，原文件仍保留在可恢复隔离区：...；恢复清单：...；安全备份：...。请人工核对...不要直接删除该隔离区。`

The retained browser scenario uses a synthetic persistent-restore-failure service subclass plus a
real DB trigger, so the page renders the **actual** `clear_test_data` ValidationError; the
quarantine files and recovery manifest were inspected after capture. It is a labelled component
failure-injection UI, not a text-mock.

## Authority detail (V5-07)

- `_open_runner_session`, `_RunnerExecution`, `_validate_capability`, `publish`, `_completed` and
  `_execution_capability` are absent; `_RunnerExecution` is not importable.
- `run_task(register_trace=True)` constructs the request and calls real `CoreProcessEngine`
  directly; the local registrar closure is not exposed and no detached catalog/mint/finalize
  method accepts rich facts. `_truth`/`_assert_publish_authority`/`_verify_staging` are read-only;
  handing rich facts to them produced zero rows.
- `register_trace=True` with an injected callback refuses **before** output/callback/catalog;
  non-register injected callback remains compatible and creates no catalog row.
- Real public CLI/E2E registration positive; same-key changed normalized truth refuses with zero
  new rows; tampered report/artifact/reference/boundary facts refuse with zero rows; corrupt
  retained history is refused; symlink catalog escape refused.

## Test-count reconciliation (V5-00)

Actual isolated frozen-candidate run:

- targeted `test_p4_rework1.py + test_p4_review_trace.py + test_migrations.py`: exit 0,
  **52 passed**, no failed/errors.
- application suite: exit 0, **719 passed / 7 skipped**. This includes
  `tests/app/test_config.py`; excluding config it is **705 passed / 7 skipped**, plus **14
  config passed** — reconciling the author's 705+14 and 52 claims with the naturally increased
  count.
- 7 skip reasons are recorded in `results/tests.md` (missing real parts/templates, missing `.msg`
  samples, `pwsh` absent, insufficient real research-mail replay).
- Counts are observations; no old/new count is used as a hardcoded safety threshold, and no
  failing test is hidden.
- The author's 386-core/1-error synthetic gate is **not independently rerun**; full
  commercial/core fixture regression remains coordinator/main-only.

## Browser evidence (own synthetic runtime)

`reviews/p4-independent/v5/evidence/browser/` contains **15 full-page screenshots** plus captured
text, fixture JSON and server logs. Four loopback fixtures were used: main 8996, restored
rollback 8997, retained recovery 8998 and off-mode 8999; all were stopped after capture.

| Scenario | Observed |
|---|---|
| public E2E record + cell | complete chain, template verified, snapshot/reference, no audit columns |
| machine valid record + cell | complete, structured inputs, KG/UNITS |
| machine wrong unit record + cell | untrusted, `WRONG_UNIT`, `与权威维度 KG 不符` in both |
| missing retained mail | partial, `来源邮件文件缺失（被清理）` |
| current template drift | partial drift, not untrusted |
| true artifact tamper | untrusted, artifact hash mismatch |
| batch clear preflight | blocker shown; submit disabled |
| cross-ticket trace | `Trace target not found for this task` |
| off mode | `ai.mode = off`; model analysis disabled, no provider call |
| restored DB failure | restored message with backup path; actual DB/files verified |
| retained recovery | needs-action message with quarantine + manifest; actual retained bytes verified |

No author screenshots or runtime were used. Synthetic SQLite/core/fake-provider data only.

## Replay

```sh
cd /Users/nz/orca/workspaces/cater/cater-ai-p4-audit

# Accepted tool selfcheck: expected exit 0, 26/26
/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  reviews/p4-independent/v3/selfcheck_v3.py

# Full strict v5 gate: expected exit 0, 9/9 probes, 84/84 checks
OUT=/tmp/p4-v5-gate
/Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  reviews/p4-independent/v3/run_v3.py \
  --checkout /Users/nz/orca/workspaces/cater/cater-ai-p4 \
  --expected-head aca92a777ee9ecca4de3923805d2012419b84d66 \
  --manifest reviews/p4-independent/v5/manifests/p4-final.json \
  --output "$OUT" \
  --python /Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python \
  --timeout 900

# Targeted tests (illustrative; V5-00 records the actual counts)
cd /tmp/p4v5test
PYTHONPATH=/Users/nz/orca/workspaces/cater/cater-ai-p4/src:/Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app \
CATER_ENV_FILE=/tmp/does-not-exist-p4.env \
  /Users/nz/orca/workspaces/cater/cater-ai-p2/.venv/bin/python -m pytest -q \
  /Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app/test_p4_rework1.py \
  /Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app/test_p4_review_trace.py \
  /Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app/test_migrations.py
```

Browser fixture: `reviews/p4-independent/v5/browser_fixture_v5.py` with `--mode
build-main|build-rollback|build-retained|build-off` then the matching `serve-*` mode. Main serving
needs `CATER_TEMPLATE_DIR=/tmp/p4v5/templates-v4-safe`; rollback/retained use real DB triggers;
retained uses the labelled `RetainedRecoveryService` failure injection.

## Residual limits

- Full commercial/core fixture regression, real provider/mail/Feishu, Windows credential store,
  P5 and coordinator/main acceptance remain external. The synthetic core gate claim was not rerun.
- The existing batch-admin asset route remains explicitly **batch-scoped**; review-page evidence
  links are candidate-scoped (V5-03) and this compatibility boundary is not relabeled.
- Unit authority is finite and typed by known input name/profile; unknown extra input names outside
  the schema were not used as positive proof. No arbitrary unit conversion is implemented.
- Recursive/deeply nested merged input chains were not separately fuzzed; the structured merged
  source and bounded display checks pass. The UI/DB admin tamper limits remain those documented in
  the trace contract (ordinary append-only audit, not admin-proof).
- Retained recovery browser evidence uses a labelled persistent-restore-failure injection to make
  the failure reproducible on this host; actual service error handling, quarantine bytes and
  recovery manifest were verified, not a mocked page.
- The manifest expresses coverage as 84 fixed checks (`required_cases` empty); no case can be
  child-elected. If the coordinator requires named cases, that is a tool/schema extension, not a
  candidate failure.

## Ownership / commits

Only `reviews/p4-independent/v5/**` is new. Historical v1/v2/v3/v4 reports/results/evidence are
preserved. No production/shared tests/migrations/plans/docs, coordinator files, P5, push, merge,
cherry-pick or new tree was touched. A single scoped commit contains the v5 probes, fixed manifest,
gate raw/judgements, browser evidence and report; the exact commit hash is reported by
`worker_done`.
