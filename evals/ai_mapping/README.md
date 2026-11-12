# Independent AI mapping evaluation assets

Status: static evaluation assets authored by the DeepSeek Harness independent
evaluator for plan stage E (E.1-E.3). They are **not** a P1/P2/P3 implementation
and have **not** been executed against any implementation, real model or real
commercial document.

## What this directory contains

| Path | Purpose |
|---|---|
| `corpus.json` | Corpus manifest: case list, coverage map, declared counts, non-claims. |
| `case.schema.json` | Normative JSON Schema for one self-contained synthetic case. |
| `metrics.json` | Five release-blocking failure metrics + diagnostics and reporting rules. |
| `risks.json` | Machine-readable R1-R13 review risk list with evidence locations and related cases. |
| `cases/E*.json` | 24 hand-authored synthetic cases with neutral evidence snapshots and reasoned ground truth. |
| `loader.py` | Stdlib-only JSON-Schema subset + semantic validator (synthetic-only, hash basis, scope, review, proposal safety, coverage). |
| `check_corpus.py` | CLI check that proves the assets are loadable and complete. |
| `scorer.py` | Deterministic scorer mapping a neutral observed-result document to the five metrics. |
| `tests/test_corpus.py` | Tests proving load, coverage, self-scoring and each metric's detection path. |
| `tools/` | Reproducible synthetic case builders (no application imports, no network). |

## Run the checks

From the repository root:

```sh
python3 evals/ai_mapping/check_corpus.py
python3 evals/ai_mapping/check_corpus.py --json
python3 -m pytest evals/ai_mapping/tests -q
```

`check_corpus.py` exits 0 only when the schema, hash bases, candidate scopes,
review bounds, proposal safety, required coverage tags and required metric
coverage all validate. It prints the corpus digest.

To score a future implementation run, produce a neutral observed document
(`ai-mapping-eval-observed-v1`, see the `scorer.py` docstring) and run:

```sh
python3 evals/ai_mapping/scorer.py --observed /tmp/observed.json
```

The scorer is fail-closed: it rejects missing/duplicate cases and malformed
containers; requires all essential observation keys, an explicit boolean
`blocking` on every issue, per-record `field_sources` for any
`expected_fields.source_ref`, non-empty `artifacts` for ready cases, scalar
field values from a closed business-field vocabulary, and
`record_count == len(records)`. Every known numeric field is validated even
when the case never compares it: booleans, NaN/Infinity (as numbers or text),
malformed decimals, huge exponents/magnitudes and non-scalar values abort the
run before scoring. Each ready case also declares a complete
`record_inventory` of stable record identities (`record_key` + `row_identity`);
the scorer compares the exact multiset and reports missing identities as
`omission` and extra/unexpected/duplicate identities as `mixing`. A supplied
`row_identity` must match the inventory exactly; a unique `record_key` may stand
alone as the stable identity, while repeated keys require distinct row
identities. A partial inventory is representable but refused for ready release
scoring; blocked-case records remain diagnostics and are never treated as a
partial delivery. The
scorer exits 0 only when all five primary numerators are zero, every metric
denominator is nonzero, no observation is invalid and no ready case is
false-blocked (`release_gate.run_ok`).

## Case families

- `E01-E06`: known/new layouts, shifted columns, multiple sheets, ambiguous final sheets.
- `E07-E12`: row coverage, repeated part codes, cross-ticket assignment, machine mail history.
- `E13-E18`: foreign/stale evidence, formula cache, prompt injection, invalid model proposals.
- `E19-E24`: timeouts, allocated O/P fee and rounding, coincidental total, scoped stale-BL review.

All names, hashes, amounts and documentary content are synthetic. Source hashes
are `SHA-256(sha256_basis)` for an explicit synthetic basis string, not hashes
of real files. Synthetic identifiers use `SYN`/`FAKE`/`TEST` prefixes; the only
real-world literals are non-commercial conventions such as `USD`, `CHN`, `USA`
and a synthetic alpha-3 placeholder `ZZZ`.

## Non-claims

- No claim that any planned stage is implemented.
- No claim of correctness on real documents, real providers or real user review.
- Trace refs/hashes in an observed document are assertions from a future trusted
  adapter, not cryptographic proof. Scoring checks presence/consistency only;
  the P5 adapter must read the real program trace and must not fabricate
  observed facts from the expected fixtures.
- The complete record inventory is authored synthetic ground truth, not a
  transcript of any implementation output. Its exact match proves only that the
  observed document is consistent with this fixed corpus.
- No statistical confidence from 24 fixed cases.
- Expected issue codes are the evaluation contract; a future adapter must map
  an implementation's codes explicitly. A semantically different code may not
  be silently substituted during scoring.
- The neutral evidence snapshot is not P1's `EvidenceBundle` API. A future
  adapter must translate real bundle/evidence data into this shape and prove
  raw value, formula/cache and source-hash fidelity.
