# Browser follow-up command record

Candidate: `aca92a777ee9ecca4de3923805d2012419b84d66`, read-only.
Viewport for every capture: **1440 × 900, deviceScaleFactor 1** (Orca `viewport`).
Capture tool: `capture_followup.py` (uses `orca goto`, `viewport`, `eval`,
`screenshot`, `exec read`). No `full-screenshot` was used for the new images.

## Fixtures (loopback only)

```sh
# Main / restored / retained / off fixtures: existing v5 fixture script.
reviews/p4-independent/v5/browser_fixture_v5.py --runtime /tmp/p4v5/browser-main --mode build-main
reviews/p4-independent/v5/browser_fixture_v5.py --runtime /tmp/p4v5/browser-main --mode serve-main
... build-rollback/serve-rollback, build-retained/serve-retained, build-off/serve-off

# Preview before/after and stage-not-adopted: follow-up-only fixture.
reviews/p4-independent/v5-browser-followup/fixture_followup.py \
  --runtime /tmp/p4v5/browser-preview-before --mode build-before
reviews/p4-independent/v5-browser-followup/fixture_followup.py \
  --runtime /tmp/p4v5/browser-preview-before --mode serve-before
# The exploratory preview-after fixture on 9000 was built earlier but is not
# used for the final before/after proof; final before and after are the same
# 9001 runtime (stage-only service call between captures).
```

Ports: main 8996, restored 8997, retained 8998, off 8999, preview-before 9001; the same runtime at 9001 is also the after state after a stage-only service call. Main serving used `CATER_TEMPLATE_DIR=/tmp/p4v5/templates-v4-safe`.
Every environment had all inherited `CATER_*` removed and a nonexistent temporary
`CATER_ENV_FILE`; no commercial/main runtime, real mail/model/Feign/network data.

## Orca browser commands

```sh
orca tab create --url http://127.0.0.1:8996/health --json
orca goto --page <page-id> --url <url> --json
orca viewport --page <page-id> --width 1440 --height 900 --scale 1 --json
orca eval --page <page-id> --expression "<scroll/target JS>" --json
orca screenshot --page <page-id> --json
orca exec --page <page-id> --command read --json
orca tab close --page <page-id> --json
```

The target-scroll expression uses a `TreeWalker` over text nodes, scrolls the
matching element into view, then records `window.scrollY`,
`document.documentElement.scrollHeight`, `innerHeight`, and the target rect.
After each scroll the script records `elementFromPoint` snippets at the top
and bottom of the viewport and saves a **viewport** screenshot.

Clear form interactions (restored/retained):

```sh
orca snapshot --page <page-id> --interactive
orca check --page <page-id> --element <checkbox-ref> --json
orca click --page <page-id> --element <button-ref> --json
orca wait --page <page-id> --text "全部" --json       # restored
orca wait --page <page-id> --text "恢复清单" --json   # retained
orca viewport ...; orca screenshot ...                # after POST, viewport reset
```

The two historical v5 composites (`e2e-record.png`, `clear-retained.png`) were
inspected but **not** overwritten or relabeled; they are excluded from new proof.
