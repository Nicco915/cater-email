# P4 browser evidence follow-up — PASS

**Scope:** independent browser-evidence follow-up only. I did **not** rerun the
full gate, change production/audit v3 tools, or alter any historical v5 evidence.
Candidate remains the read-only `aca92a777ee9ecca4de3923805d2012419b84d66`
(full HEAD/import identity checked); the retained v5 gate is **9/9 probes,
84/84 checks, exit 0**.

| | |
|---|---|
| Task / dispatch / from | `task_c959b5854fef` / `ctx_4b55054c5291` / `term_26b90619-222f-44e7-b359-b1d6ec55c423` |
| Candidate | `/Users/nz/orca/workspaces/cater/cater-ai-p4` @ `aca92a777ee9ecca4de3923805d2012419b84d66` |
| Candidate imports | `src/cater/app/application.py`, `tests/app/helpers.py`; Python 3.13.5, pytest 9.1.1 |
| New owner tree | `reviews/p4-independent/v5-browser-followup/**` only |
| Viewport | 1440 × 900, `deviceScaleFactor=1` |
| New captures | **70 distinct viewport PNGs**, 16 scenarios, all 1440×900 |
| Contact sheet | `evidence/contact-sheet.png` (inspected after capture) |
| Capture index | `capture.json` (URLs, target text, scrollY/scrollHeight/innerHeight, visible snippets, PNG hashes) |
| Commands | `commands.md` |
| Result | **PASS** for evidence follow-up; no new product defect reproduced |

## Historical evidence gap — preserved, not relabeled

I independently opened the two named historical composites:

- `reviews/p4-independent/v5/evidence/browser/e2e-record.png` —
  `2438×8060`, SHA-256 `08edda3824f5485013b631d4aee622223bc51e8c02c115b7b0df364893be7c35`.
- `reviews/p4-independent/v5/evidence/browser/clear-retained.png` —
  `2438×3538`, SHA-256 `6a072bcf0d3c97a1f4638eff49011a3ff7ca77ee9450557f1e8531fb1ad00a8a`.

Both are stitched repeated top viewports, not honest full-page images; they cannot
prove below-fold trace layout. **They were not overwritten, renamed as valid, or
silently replaced.** New proof lives only under `v5-browser-followup/`.

## New capture method

I reused the existing synthetic v5 browser fixture (plus a follow-up-only
preview fixture) and drove Orca's embedded browser:

- navigate; set **1440×900 viewport**;
- find the target with a `TreeWalker` over text nodes, scroll the matching
  element into view;
- record `window.scrollY`, `document.documentElement.scrollHeight`,
  `innerHeight`, target rect, and `elementFromPoint` snippets;
- capture `orca screenshot` (viewport only), copy the PNG, hash it and record its
  dimensions; no `full-screenshot` was used for new images;
- reject duplicate screenshot hashes within a scenario and record every
  scroll/target limitation.

All 70 new images have unique SHA-256 hashes. I inspected the contact sheet and
the key below-fold images directly with image reading; full page text is in
`evidence/text/*.txt` and linked from `texts.json`.

## Required visual observations

| Requirement | New evidence (examples) | Observed |
|---|---|---|
| Public registered E2E record view, complete chain | `e2e_record-1-target-.png` (y=1617), `-1-next` (2267), `-3-target` (3109) | complete trace, source/raw/hash, mapping/proposal versions, checks, approval, trusted snapshot, template hash/columns |
| Public registered E2E cell view | `e2e_cell-1-target-.png` (y=1617), `-3-target` (3029) | complete artifact/sheet/cell chain and same authority sections |
| Valid machine structured inputs/units | `machine_good_record-2-target-.png`, `machine_good_cell-2-target-.png` (y≈2075/2038) | `net_weight_total 24000 KG`, `qty 2 UNITS`, hash/source OK |
| Wrong unit noncomplete, record and cell | `machine_wrong_record-1-target-.png` (untrusted heading), `...-3-target` (unit reason); `machine_wrong_cell-1-target-.png`, `...-3-target` | untrusted/partial chain; `WRONG_UNIT`; `输入单位 'WRONG_UNIT' 与权威维度 KG 不符` in both views |
| Missing retained mail | `machine_missing_mail-1-target-.png` (partial), `-2-target` | `来源邮件文件缺失（被清理）`, input unavailable |
| Current template drift vs true artifact tamper | `template_drift-1-target-.png` / `-2-target`; `artifact_tamper-1-target-.png` / `-2-target` | drift = partial/not untrusted with historical hash explanation; artifact tamper = untrusted with byte-hash mismatch |
| Before/after preview, stage not adopted | `preview_before-1-target-.png`, `preview_before-2-target-stage.png`; **same runtime after**: `preview_after_same-1-target-stage.png`, `...-2-target-.png` | before: `suggestion_pending`, before/after projection, stage-only; after: `已 stage（未采用）`, frozen mapping digest; tasks=0, batch_tasks=0 |
| Preflight disabled clear | `preflight-1-target-.png` (y=764) | `当前不可清空：存在已确认批次子任务（batch_tasks，1 条）…` and disabled submit |
| Restored failure message | `restored-message.png` (top viewport, 1440×900) | actual `VALIDATION_ERROR: …数据库未改动；全部 2 项已检查并恢复到原路径；安全备份…` |
| Retained recovery/manifest message | `retained-message.png` (top viewport) | actual `0 项已恢复，1 项未恢复…可恢复隔离区…恢复清单…`; no direct deletion instruction |
| Off/unavailable model | `off-2-target-.png` / `-2-next` (y=155/805) | `模型分析未启用（ai.mode=off）：提交会被拒绝且零 provider 调用…` |
| Cross-ticket refusal | `cross_ticket-1-target-Trace_target.png` | `{"detail":"Trace target not found for this task"}` |

The preview before/after evidence is now a **single runtime transition**: the
before batch was captured, the proposal was then staged by a service call (not
adopted), and the after page was captured on the same runtime: tasks `0`,
batch_tasks `0`, page says `已 stage（未采用）`. The follow-up records the
separate synthetic preview runtime metadata in `index.json`.

## Actual recovery verification

`recovery.json` was generated after the browser actions:

- **Restored** runtime: 1 task row, 14 provenance rows, **4 task files**, no
  quarantine; restored message and files checked.
- **Retained** runtime: 1 task row, 14 provenance rows, **0 original task files**;
  one quarantine with `recovery-manifest.json`, **5/5 mapped files**, every
  retained file SHA-256 matches its manifest entry, manifest SHA-256
  `755a42518c9735f50b9febcc9c82e93db5122eb0cfe1d7c0b3540ea721c6bf04`.
  The UI message points to both the quarantine and manifest; this is a real
  `clear_test_data` result with a labelled persistent-restore-failure service
  injection, not a text mock.

## Historical / v5 gate status

The v5 strict gate result is retained unchanged: **exit 0, 9/9 probes, 84/84
checks, 9 observed probes** (`v5/results/gate/summary.json`). This follow-up did
not rerun it; no product behavior was added or changed. The only defect found
here is the historical screenshot-capture method (stitching), not a product
defect; the two named images remain historical flawed evidence.

## Commands / fixture identity

- Capture tool: `capture_followup.py` (scroll/visibility/hash logic).
- Preview/stage fixture: `fixture_followup.py` (same-runtime before/after).
- Main/restored/retained/off fixtures: existing `v5/browser_fixture_v5.py`.
- Ports used: 8996 main, 8997 restored, 8998 retained, 8999 off, 9001 preview
  before/same-runtime after (9000 was built during fixture exploration but is
  not used for the final before/after proof).
- All synthetic environments removed inherited `CATER_*` and used a nonexistent
  temporary `CATER_ENV_FILE`; no author runtime/evidence, commercial data,
  credentials, real model/mail/Feishu or network was used.
- **All servers were stopped after capture; ports 8996–9001 now refuse
  connections.**

## PASS/FAIL and limits

**PASS** for the browser evidence follow-up. The v5 gate/acceptance is unchanged
and remains the authority; this task only supplies genuine viewport evidence.

Known limits:

- `off` target text `ai.mode = off` is split across text nodes and was not found
  by the TreeWalker; the adjacent, visible `模型分析未启用（ai.mode=off）` block
  was captured at y=155/805 instead. This is recorded in `capture.json`.
- Restored/retained screenshots are direct post-POST top viewports; the health
  page resets viewport after navigation, so the viewport was set again before
  capture. The message is fully visible; no full-page stitch.
- Preview before/after content is a synthetic stage-only transition; adoption
  remains untested by design and tasks/batch_tasks are 0.
- The retained UI uses a labelled persistent-restore-failure injection to make
  the recovery path reproducible on this host; actual service error, retained
  bytes, manifest and DB state were verified.
- No full commercial/core, real provider/mail/Feishu, P5 or main-integration
  acceptance was performed. No production fix was made.
