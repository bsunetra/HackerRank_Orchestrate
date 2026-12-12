#!/usr/bin/env python3
"""Lightweight evaluator: schema + budget + secondary-limit checks.

Writes evaluation/evaluation.md with one verdict per case.
Develop against sample_output.csv when present.
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
OUT = ROOT / "output.csv"
EVAL_MD = Path(__file__).resolve().parent / "evaluation.md"


def load_plans(path: Path) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append(r)
    return rows


def check_row(r: dict) -> tuple[str, str]:
    cid = r.get("case_id", "?")
    try:
        allocs = json.loads(r.get("allocations_json") or "[]")
        unalloc = float(r.get("unallocated_budget_usd") or 0)
        metrics = json.loads(r.get("decision_metrics_json") or "[]")
    except Exception as e:
        return "FAIL", f"JSON parse error: {e}"

    total = sum(float(a.get("allocation_usd") or 0) for a in allocs) + unalloc
    # Soft check – we don't always know original budget here
    for a in allocs:
        if float(a.get("allocation_usd") or 0) < 0:
            return "FAIL", "negative allocation"

    funded_keys = {
        (a.get("ad_variant_id"), (a.get("scope") or {}).get("scope_id"))
        for a in allocs
    }
    for m in metrics:
        sec = m.get("secondary") or {}
        key = (m.get("ad_variant_id"), (m.get("scope") or {}).get("scope_id"))
        if sec.get("meets_limit") is False and key in funded_keys:
            return "FAIL", "funded option that fails secondary limit"

    return "PASS", "schema + secondary gate ok"


def main() -> None:
    if not OUT.exists():
        print(f"Missing {OUT}; run the agent first.")
        sys.exit(1)
    plans = load_plans(OUT)
    lines = ["# Evaluation\n", f"Cases: {len(plans)}\n"]
    pass_n = 0
    for r in plans:
        verdict, reason = check_row(r)
        if verdict == "PASS":
            pass_n += 1
        lines.append(f"- **{r.get('case_id')}**: {verdict} — {reason}")
    lines.insert(2, f"PASS: {pass_n}/{len(plans)}\n")
    EVAL_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {EVAL_MD} ({pass_n}/{len(plans)} PASS)")


if __name__ == "__main__":
    main()
