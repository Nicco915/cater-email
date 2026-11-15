# v3 manifests

A v3 manifest is the **fixed, versioned coverage contract** for a gate run. The
runner never lets a child elect its own required checks or cases.

Schema (schema_version 3):

```json
{
  "schema_version": 3,
  "profile": "short profile name",
  "import_module": "cater.app.application",
  "probes": [
    {
      "id": "V2-00",
      "script": "../probe_00_tests.py",
      "required_checks": ["check_a", "no_write"],
      "required_cases": ["case_1"]
    }
  ]
}
```

* `id` is unique and must equal the child JSON `probe` field; a mismatch fails.
* `required_checks` are mandatory keys with boolean value `true`; missing is
  INCONCLUSIVE, `false` is FAIL.
* `required_cases` are mandatory keys in `cases` whose value must be `"PASS"`;
  a subset can never satisfy acceptance.
* `script` is resolved relative to the manifest file (absolute paths are
  allowed only when intentionally supplied by the auditor).
* `import_module` must resolve under `<checkout>/src`; the runner checks it
  before and after each probe.

`v2-compat.json` wraps the historical v2 probes with their exact observed
check names. It is a replay/compatibility profile, **not** the final rework2
acceptance manifest and not a business result. Running it does not assess the
current P4 candidate. The next exact candidate needs its own reviewed manifest
and probes (including mandatory zero-side-effect observables and cases).
