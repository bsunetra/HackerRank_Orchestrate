#!/usr/bin/env python3
"""HackerRank Orchestrate – Dec 2026 agent entrypoint.

Hybrid design:
  - Deterministic code computes metrics, enforces limits, allocates budget.
  - LLM (OpenRouter free models) extracts soft constraints from free-text
    questions and writes rationales / creative suggestions when useful.

Usage (from repo root, with official dataset/ present):
  export OPENROUTER_API_KEY=sk-or-...
  python code/main.py                 # full run -> output.csv
  python code/main.py --samples       # only the 37 sample cases
  python code/main.py --case case_01  # single case (debug)

No key? Set ORCH_LLM=off to run fully deterministic (templates for text).
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

# Allow running as `python code/main.py`
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent import run_case, run_all  # noqa: E402
from llm import reset_usage_stats, write_usage_report  # noqa: E402
from tools import Dataset  # noqa: E402


def find_dataset() -> Path:
    candidates = [
        ROOT / "dataset",
        Path.cwd() / "dataset",
        Path(__file__).resolve().parent.parent / "dataset",
    ]
    for p in candidates:
        if (p / "marketing_requests.csv").exists():
            return p
    raise FileNotFoundError(
        "dataset/ not found. Clone the official starter and keep dataset/ next to code/:\n"
        "  git clone https://github.com/interviewstreet/hackerrank-orchestrate-december26.git\n"
        "  then copy or symlink its dataset/ here."
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", action="store_true", help="Run only sample_marketing_requests.csv")
    parser.add_argument("--case", type=str, default=None, help="Run a single case_id")
    parser.add_argument("--out", type=str, default=None, help="Output CSV path (default: output.csv at repo root)")
    args = parser.parse_args()

    ds_path = find_dataset()
    ds = Dataset(ds_path)

    out_path = Path(args.out) if args.out else ROOT / "output.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    reset_usage_stats()
    if args.case:
        rows = [run_case(ds, args.case)]
    elif args.samples:
        rows = run_all(ds, samples_only=True)
    else:
        rows = run_all(ds, samples_only=False)

    fieldnames = [
        "case_id",
        "allocations_json",
        "unallocated_budget_usd",
        "decision_metrics_json",
        "creative_recommendations_json",
        "comparisons_json",
        "evidence_refs_json",
        "rationale",
    ]
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        w.writeheader()
        for r in rows:
            # Serialize JSON columns
            row = dict(r)
            for k in (
                "allocations_json",
                "decision_metrics_json",
                "creative_recommendations_json",
                "comparisons_json",
                "evidence_refs_json",
            ):
                if not isinstance(row[k], str):
                    row[k] = json.dumps(row[k], ensure_ascii=False)
            w.writerow(row)

    write_usage_report(ROOT / "code" / "evaluation" / "usage_report.md", len(rows))
    print(f"Wrote {len(rows)} plans -> {out_path}")


if __name__ == "__main__":
    main()
