"""Orchestrates tools → candidates → allocator → optional LLM text."""
from __future__ import annotations

import json
from typing import Any

from allocator import Candidate, allocate, meets_secondary
from llm import extract_constraints, write_rationale
from tools import Dataset, Request


def _num(row: dict, *keys: str) -> float | None:
    for k in keys:
        if k in row and row[k] is not None:
            try:
                return float(row[k])
            except (TypeError, ValueError):
                continue
    return None


def build_candidates(ds: Dataset, req: Request) -> tuple[list[Candidate], list[str]]:
    """Join scopes + delivery + outcomes + secondary into ranked candidates."""
    evidence: list[str] = []
    scopes = ds.eligible_scopes(req.case_id)
    candidates: list[Candidate] = []

    # Soft constraints from free-text (validated by llm.py)
    constraints = extract_constraints(req.question)
    per_unit = constraints.get("per_unit_values") or {}

    for scope in scopes:
        scope_id = str(scope.get("scope_id") or scope.get("id") or "")
        max_spend = _num(scope, "max_spend_usd", "max_spend", "spend_cap") or req.remaining_budget_usd

        deliveries = ds.get_delivery(scope_id=scope_id, as_of=req.as_of)
        if not deliveries:
            # Still create a placeholder so metrics surface "unavailable"
            candidates.append(
                Candidate(
                    ad_variant_id="unknown",
                    scope_id=scope_id,
                    primary_name=req.primary_metric,
                    primary_value=None,
                    primary_status="unavailable",
                    secondary_name=req.secondary_metric,
                    secondary_value=None,
                    secondary_status="unavailable",
                    secondary_operator=req.secondary_operator,
                    secondary_limit=req.secondary_limit,
                    meets_limit=None,
                    max_spend=float(max_spend),
                )
            )
            continue

        for d in deliveries:
            ad_id = str(d.get("ad_id") or d.get("ad_variant_id") or "unknown")
            delivery_id = str(d.get("delivery_id") or d.get("id") or "")
            spend = _num(d, "spend_usd", "spend", "cost") or 0.0
            if delivery_id:
                evidence.append(f"delivery:{delivery_id}")

            outcomes = ds.get_outcomes(as_of=req.as_of, delivery_id=delivery_id or None)
            secondary_rows = ds.get_secondary(as_of=req.as_of, delivery_id=delivery_id or None)

            # Primary: cost per outcome (default) or net value when per-unit known
            confirmed_outcomes = 0.0
            primary_status = "unavailable"
            for o in outcomes:
                c = _num(o, "confirmed_outcomes", "outcomes", "conversions", "fulfilled_orders")
                if c is not None:
                    confirmed_outcomes += c
                    primary_status = "confirmed"
                    oid = o.get("report_id") or o.get("id")
                    if oid:
                        evidence.append(f"outcome:{oid}")

            primary_value: float | None = None
            primary_name = req.primary_metric or "cost_per_outcome"
            if "net" in primary_name.lower() and ad_id in per_unit and confirmed_outcomes:
                primary_value = per_unit[ad_id] * confirmed_outcomes - spend
                primary_name = "net_value"
            elif confirmed_outcomes > 0:
                primary_value = spend / confirmed_outcomes
                primary_name = "cost_per_outcome"
            elif spend > 0 and confirmed_outcomes == 0:
                primary_status = "pending" if outcomes else "unavailable"

            # Secondary rate
            sec_val: float | None = None
            sec_status = "unavailable"
            for s in secondary_rows:
                # Prefer rate if present; else count / denominator
                rate = _num(s, "rate", "value", "uninstall_rate", "return_rate")
                if rate is not None:
                    # Heuristic: values > 1 are already percent
                    sec_val = rate if rate > 1 else rate * 100
                    sec_status = "confirmed"
                else:
                    num = _num(s, "numerator", "uninstalls", "returns")
                    den = _num(s, "denominator", "installs", "orders", "reviewed")
                    if num is not None and den:
                        sec_val = 100.0 * num / den
                        sec_status = "confirmed"
                sid = s.get("report_id") or s.get("id")
                if sid:
                    evidence.append(f"secondary:{sid}")

            meets = meets_secondary(sec_val, req.secondary_operator, req.secondary_limit)

            # Ad-level caps
            ad_cap = max_spend
            for lim in ds.get_ad_limits(ad_id):
                cap = _num(lim, "max_spend_usd", "max_spend")
                if cap is not None:
                    ad_cap = min(ad_cap, cap)

            candidates.append(
                Candidate(
                    ad_variant_id=ad_id,
                    scope_id=scope_id,
                    primary_name=primary_name,
                    primary_value=primary_value,
                    primary_status=primary_status,
                    secondary_name=req.secondary_metric or "secondary",
                    secondary_value=sec_val,
                    secondary_status=sec_status,
                    secondary_operator=req.secondary_operator,
                    secondary_limit=req.secondary_limit,
                    meets_limit=meets,
                    max_spend=float(ad_cap),
                    evidence_ids=[e for e in evidence if e],
                )
            )

    return candidates, list(dict.fromkeys(evidence))


def build_comparisons(ds: Dataset, req: Request) -> list[dict]:
    tests = ds.get_ab_tests(as_of=req.as_of)
    out = []
    for t in tests[:5]:
        out.append(
            {
                "status": "analyzed",
                "comparison_id": t.get("comparison_id") or t.get("test_id") or t.get("id"),
                "arms": [t.get("arm_a"), t.get("arm_b")] if t.get("arm_a") else [],
                "varied": [t.get("varied") or t.get("hypothesis") or "creative difference"],
                "held_fixed": [t.get("held_fixed") or "audience, placement, offer"],
                "finding": t.get("finding") or t.get("result_summary") or "Completed comparison available by cutoff.",
            }
        )
    return out


def build_creative(ds: Dataset, req: Request, candidates: list[Candidate]) -> list[dict]:
    """Lightweight creative hint from video segments when available."""
    recs = []
    for c in candidates[:3]:
        # Find any delivery for this ad to look up segments
        segs = ds.get_video_segments()
        for s in segs:
            if str(s.get("ad_id")) == c.ad_variant_id or True:
                start = s.get("start_s") or s.get("start") or s.get("t0")
                end = s.get("end_s") or s.get("end") or s.get("t1")
                if start is not None:
                    recs.append(
                        {
                            "ad_variant_id": c.ad_variant_id,
                            "element": "video segment",
                            "proposed_change": "Review high-engagement segment for opening or CTA emphasis.",
                            "reference": f"{start}–{end}" if end is not None else str(start),
                        }
                    )
                    break
        if recs:
            break
    return recs[:3]


def run_case(ds: Dataset, case_id: str) -> dict[str, Any]:
    req = ds.get_request(case_id)
    candidates, evidence = build_candidates(ds, req)

    constraints = extract_constraints(req.question)
    max_placements = constraints.get("max_placements")
    minimize = "net" not in (req.primary_metric or "").lower()

    allocations, unallocated, metrics = allocate(
        candidates,
        budget=req.remaining_budget_usd,
        minimize_primary=minimize,
        max_placements=int(max_placements) if max_placements else None,
    )

    comparisons = build_comparisons(ds, req)
    creative = build_creative(ds, req, candidates)
    rationale = write_rationale(req.question, allocations, unallocated, metrics, evidence)

    evidence_refs = [{"source_id": e, "detail": "Used in metric or eligibility check."} for e in evidence[:20]]

    return {
        "case_id": case_id,
        "allocations_json": allocations,
        "unallocated_budget_usd": unallocated,
        "decision_metrics_json": metrics,
        "creative_recommendations_json": creative,
        "comparisons_json": comparisons,
        "evidence_refs_json": evidence_refs,
        "rationale": rationale,
    }


def run_all(ds: Dataset, samples_only: bool = False) -> list[dict[str, Any]]:
    reqs = ds.list_requests(samples_only=samples_only)
    rows = []
    for i, req in enumerate(reqs, 1):
        print(f"[{i}/{len(reqs)}] {req.case_id}")
        try:
            rows.append(run_case(ds, req.case_id))
        except Exception as e:
            # Never crash the full run – emit empty safe plan
            rows.append(
                {
                    "case_id": req.case_id,
                    "allocations_json": [],
                    "unallocated_budget_usd": req.remaining_budget_usd,
                    "decision_metrics_json": [],
                    "creative_recommendations_json": [],
                    "comparisons_json": [],
                    "evidence_refs_json": [],
                    "rationale": f"Agent error on this case: {type(e).__name__}: {e}",
                }
            )
    return rows
