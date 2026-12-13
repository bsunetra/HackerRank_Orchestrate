#!/usr/bin/env python3
"""Lightweight evaluator: schema + budget + secondary-limit checks.

Writes evaluation/evaluation.md with one verdict per case.
Develop against sample_output.csv when present.
"""
from __future__ import annotations

import csv
import json
import re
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


def load_budgets() -> dict[str, float]:
    budgets: dict[str, float] = {}
    for fname in ("sample_marketing_requests.csv", "marketing_requests.csv"):
        p = ROOT / "dataset" / fname
        if not p.exists():
            continue
        with open(p, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                cid = r.get("case_id")
                val = r.get("budget_usd") or r.get("remaining_budget_usd")
                if cid and val not in (None, ""):
                    try:
                        budgets[cid] = float(val)
                    except ValueError:
                        pass
    return budgets


def check_row(r: dict, expected_budget: float | None = None) -> tuple[str, str]:
    cid = r.get("case_id", "?")
    try:
        allocs = json.loads(r.get("allocations_json") or "[]")
        unalloc = float(r.get("unallocated_budget_usd") or 0)
        metrics = json.loads(r.get("decision_metrics_json") or "[]")
    except Exception as e:
        return "FAIL", f"JSON parse error: {e}"

    total = sum(float(a.get("allocation_usd") or 0) for a in allocs) + unalloc
    if expected_budget is not None and abs(total - expected_budget) > 0.01:
        return "FAIL", f"budget mismatch: allocated+unallocated={total:.2f} != {expected_budget:.2f}"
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

    # Number-grounding check on rationale
    rationale = r.get("rationale") or ""
    grounded_blob = " ".join(
        [
            r.get("allocations_json") or "",
            str(r.get("unallocated_budget_usd") or ""),
            r.get("decision_metrics_json") or "",
        ]
    )
    for num_str in re.findall(r"\b\d+(?:\.\d+)?\b", rationale):
        # Allow small integer counts (e.g. "Funded 2 placement(s)")
        if "." not in num_str and int(num_str) <= 20:
            continue
        if num_str not in grounded_blob and num_str.rstrip("0").rstrip(".") not in grounded_blob:
            return "FAIL", f"ungrounded number {num_str} in rationale"

    return "PASS", "schema + secondary gate + number grounding ok"


def run_mutation_tests(sample_row: dict) -> tuple[int, int]:
    """Deliberately corrupt copies of a valid row and verify check_row() catches each."""
    mutations = []

    # 1. Negative allocation
    r1 = dict(sample_row)
    r1["allocations_json"] = json.dumps([{"ad_variant_id": "ad_01", "scope": {"scope_id": "scope_01"}, "allocation_usd": -10.0}])
    mutations.append(("negative_allocation", r1, None))

    # 2. Invalid JSON
    r2 = dict(sample_row)
    r2["allocations_json"] = "{broken json"
    mutations.append(("invalid_json", r2, None))

    # 3. Funded option that fails secondary limit
    r3 = dict(sample_row)
    r3["allocations_json"] = json.dumps([{"ad_variant_id": "ad_bad", "scope": {"scope_id": "scope_bad"}, "allocation_usd": 50.0}])
    r3["decision_metrics_json"] = json.dumps([{"ad_variant_id": "ad_bad", "scope": {"scope_id": "scope_bad"}, "secondary": {"meets_limit": False}}])
    mutations.append(("funded_secondary_failure", r3, None))

    # 4. Ungrounded number in rationale
    r4 = dict(sample_row)
    r4["rationale"] = "Funded placement with 99999.99 invented ROI."
    mutations.append(("ungrounded_rationale_number", r4, None))

    # 5. Budget conservation mismatch
    r5 = dict(sample_row)
    r5["unallocated_budget_usd"] = "9999.0"
    mutations.append(("budget_mismatch", r5, 100.0))

    caught = sum(1 for _, mr, b in mutations if check_row(mr, expected_budget=b)[0] == "FAIL")
    return caught, len(mutations)


def main() -> None:
    if not OUT.exists():
        print(f"Missing {OUT}; run the agent first.")
        sys.exit(1)
    plans = load_plans(OUT)
    budgets = load_budgets()
    lines = ["# Evaluation\n", f"Cases: {len(plans)}\n"]
    pass_n = 0
    for r in plans:
        verdict, reason = check_row(r, expected_budget=budgets.get(r.get("case_id", "")))
        if verdict == "PASS":
            pass_n += 1
        lines.append(f"- **{r.get('case_id')}**: {verdict} — {reason}")
    lines.insert(2, f"PASS: {pass_n}/{len(plans)}\n")
    if plans:
        caught, total_mut = run_mutation_tests(plans[0])
        lines.insert(3, f"Mutation test: caught {caught}/{total_mut} corruptions\n")
    EVAL_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {EVAL_MD} ({pass_n}/{len(plans)} PASS)")


if __name__ == "__main__":
    main()
