#!/usr/bin/env python3
"""Command-line schema/semantic check for the independent AI mapping corpus.

Exit codes:
  0  corpus is structurally valid and covers every required tag/metric
  2  corpus invalid (details on stderr)

This check uses only the Python standard library and does not import the
application or any P1 mapping API.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from loader import CorpusError, load_corpus, summarize  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(HERE),
                        help="corpus root (default: directory containing this file)")
    parser.add_argument("--json", action="store_true",
                        help="also print the machine-readable summary")
    args = parser.parse_args(argv)
    try:
        corpus = load_corpus(args.root)
        summary = summarize(corpus)
    except CorpusError as exc:
        print(f"CORPUS INVALID: {exc}", file=sys.stderr)
        return 2

    primary = corpus.metrics["release_rule"]["primary_metrics"]
    if tuple(primary) != ("false_ready", "omission", "mixing",
                          "wrong_policy", "trace_gap"):
        print("CORPUS INVALID: metrics release_rule does not list the five "
              "primary metrics in canonical order", file=sys.stderr)
        return 2
    print(f"OK {summary['corpus_id']} version={summary['version']}")
    print(f"cases={summary['cases']} sources={summary['sources']} "
          f"expected_fields={summary['expected_fields']}")
    print("status " + ", ".join(
        f"{key}={value}" for key, value in summary["by_status"].items()))
    print("metrics " + ", ".join(
        f"{key}={value}" for key, value in summary["by_metric"].items()))
    print("coverage " + ", ".join(
        f"{key}={value}" for key, value in summary["by_coverage"].items()))
    print(f"corpus_sha256={summary['digest']}")
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
