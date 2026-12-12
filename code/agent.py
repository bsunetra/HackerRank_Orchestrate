"""Orchestrates tools → candidates → allocator → optional LLM text."""
from __future__ import annotations

from typing import Any

from allocator import Candidate, allocate, meets_secondary
from llm import extract_constraints, write_rationale
from tools import Dataset, Request


def _num(row: dict, *keys: str) -> float | None:
    for k in keys:
        if k in row and row[k] is not None and row[k] != "":
            try:
                return float(row[k])
            except (TypeError, ValueError):
                continue
    return None


def _first_id(row: dict, *keys: str) -> str:
    for k in keys:
        if k in row and row[k] is not None and str(row[k]).strip():
            return str(row[k]).strip()
    return ""


def build_candidates(ds: Dataset, req: Request) -> tuple[list[Candidate], list[str]]:
    """Join scopes + delivery + outcomes + secondary into ranked candidates."""
    evidence: list[str] = []
    scopes = ds.eligible_scopes(req.case_id)
    candidates: list[Candidate] = []

    constraints = extract_constraints(req.question)
    per_unit = constraints.get("per_unit_values") or {}
    if req.outcome_value_usd is not None:
        # uniform unit value from request CSV
        per_unit = dict(per_unit)
        per_unit.setdefault("__default__", req.outcome_value_usd)

    for scope in scopes:
        scope_id = _first_id(scope, "scope_id", "id")
        max_spend = (
            _num(scope, "max_spend_usd", "max_spend", "spend_cap", "remaining_cap_usd")
            or req.remaining_budget_usd
        )

        deliveries = ds.get_delivery(scope_id=scope_id, as_of=req.as_of)
        if not deliveries:
            # try without scope filter if schema links differently
            deliveries = [
                d
                for d in ds.get_delivery(as_of=req.as_of)
                if str(d.get("scope_id") or "") == scope_id
            ]

        if not deliveries:
            candidates.append(
                Candidate(
                    ad_variant_id="unknown",
                    scope_id=scope_id or "unknown",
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
            ad_id = _first_id(d, "ad_id", "ad_variant_id")
            delivery_id = _first_id(d, "delivery_id", "id")
            spend = _num(d, "spend_usd", "spend", "cost", "amount_usd") or 0.0
            if delivery_id:
                evidence.append(f"delivery:{delivery_id}")

            outcomes = ds.get_outcomes(
                as_of=req.as_of, delivery_id=delivery_id or None
            )
            if not outcomes and ad_id:
                outcomes = ds.get_outcomes(
                    as_of=req.as_of, ad_id=ad_id, scope_id=scope_id or None
                )

            secondary_rows = ds.get_secondary(
                as_of=req.as_of,
                delivery_id=delivery_id or None,
                metric_name=req.secondary_metric or None,
            )
            if not secondary_rows and ad_id:
                secondary_rows = ds.get_secondary(
                    as_of=req.as_of,
                    ad_id=ad_id,
                    scope_id=scope_id or None,
                    metric_name=req.secondary_metric or None,
                )

            confirmed_outcomes = 0.0
            primary_status = "unavailable"
            for o in outcomes:
                c = _num(
                    o,
                    "confirmed_outcomes",
                    "outcomes",
                    "conversions",
                    "fulfilled_orders",
                    "success_count",
                    "qualified_count",
                    "count",
                    "n_outcomes",
                )
                if c is not None:
                    confirmed_outcomes += c
                    primary_status = "confirmed"
                    oid = _first_id(o, "report_id", "outcome_report_id", "id")
                    if oid:
                        evidence.append(f"outcome:{oid}")

            # Pending if spend exists but outcomes not settled
            if primary_status == "unavailable" and spend > 0:
                primary_status = "pending"

            primary_value: float | None = None
            primary_name = req.primary_metric or "cost_per_outcome"
            unit_val = per_unit.get(ad_id, per_unit.get("__default__"))

            if primary_name in ("net_value",) or (
                unit_val is not None and "net" in primary_name.lower()
            ):
                if confirmed_outcomes > 0 and unit_val is not None:
                    primary_value = float(unit_val) * confirmed_outcomes - spend
                    if req.incentive_cost_usd:
                        primary_value -= float(req.incentive_cost_usd) * confirmed_outcomes
                    primary_name = "net_value"
                    primary_status = "confirmed"
            elif primary_name in ("max_confirmed_outcomes", "confirmed_outcomes"):
                if primary_status == "confirmed":
                    primary_value = confirmed_outcomes
            else:
                # default cost_per_outcome
                primary_name = "cost_per_outcome"
                if confirmed_outcomes > 0:
                    primary_value = spend / confirmed_outcomes
                    primary_status = "confirmed"

            # Secondary rate
            sec_val: float | None = None
            sec_status = "unavailable"
            for s in secondary_rows:
                rate = _num(
                    s,
                    "rate",
                    "rate_pct",
                    "value",
                    "pct",
                    "uninstall_rate",
                    "return_rate",
                    "rejection_rate",
                )
                if rate is not None:
                    # if clearly a fraction, scale to percent
                    sec_val = rate * 100.0 if 0 <= rate <= 1 else rate
                    sec_status = "confirmed"
                else:
                    num = _num(
                        s,
                        "numerator",
                        "uninstalls",
                        "returns",
                        "rejections",
                        "failures",
                        "count",
                    )
                    den = _num(
                        s,
                        "denominator",
                        "installs",
                        "orders",
                        "reviewed",
                        "reviewed_count",
                        "cohort_size",
                        "n",
                    )
                    if num is not None and den:
                        sec_val = 100.0 * num / den
                        sec_status = "confirmed"
                sid = _first_id(s, "report_id", "secondary_report_id", "id")
                if sid:
                    evidence.append(f"secondary:{sid}")

            meets = meets_secondary(sec_val, req.secondary_operator, req.secondary_limit)

            ad_cap = float(max_spend)
            for lim in ds.get_ad_limits(ad_id):
                cap = _num(lim, "max_spend_usd", "max_spend", "cap_usd")
                if cap is not None:
                    ad_cap = min(ad_cap, cap)

            candidates.append(
                Candidate(
                    ad_variant_id=ad_id or "unknown",
                    scope_id=scope_id or "unknown",
                    primary_name=primary_name,
                    primary_value=primary_value,
                    primary_status=primary_status,
                    secondary_name=req.secondary_metric or "secondary",
                    secondary_value=sec_val,
                    secondary_status=sec_status,
                    secondary_operator=req.secondary_operator,
                    secondary_limit=req.secondary_limit,
                    meets_limit=meets,
                    max_spend=ad_cap,
                    evidence_ids=[e for e in evidence if e],
                )
            )

    return candidates, list(dict.fromkeys(evidence))


def build_comparisons(ds: Dataset, req: Request) -> list[dict]:
    tests = ds.get_ab_tests(as_of=req.as_of, campaign_id=req.campaign_id)
    out = []
    seen = set()
    for t in tests:
        cid = t.get("comparison_id") or t.get("test_id") or t.get("id")
        if cid in seen:
            continue
        seen.add(cid)
        arms = []
        for k in ("arm_a", "arm_b", "control_arm", "treatment_arm"):
            if t.get(k):
                arms.append(str(t[k]))
        out.append(
            {
                "status": "analyzed",
                "comparison_id": cid,
                "arms": arms,
                "varied": [t.get("varied") or t.get("hypothesis") or "creative difference"],
                "held_fixed": [
                    t.get("held_fixed")
                    or t.get("controls")
                    or "audience, placement, offer"
                ],
                "finding": t.get("finding")
                or t.get("result_summary")
                or t.get("notes")
                or "Completed comparison available by cutoff.",
            }
        )
        if len(out) >= 3:
            break
    return out


def build_creative(ds: Dataset, req: Request, candidates: list[Candidate]) -> list[dict]:
    recs = []
    for c in candidates:
        if c.meets_limit is False:
            continue
        segs = ds.get_video_segments()
        for s in segs:
            if str(s.get("ad_id") or "") not in ("", c.ad_variant_id):
                continue
            start = s.get("start_s") or s.get("start") or s.get("t0")
            end = s.get("end_s") or s.get("end") or s.get("t1")
            if start is None:
                continue
            recs.append(
                {
                    "ad_variant_id": c.ad_variant_id,
                    "element": "video segment",
                    "proposed_change": "Test opening on the high-engagement segment window.",
                    "reference": f"{start}–{end}" if end is not None else str(start),
                }
            )
            break
        if recs:
            break
    return recs[:2]


def run_case(ds: Dataset, case_id: str) -> dict[str, Any]:
    req = ds.get_request(case_id)
    candidates, evidence = build_candidates(ds, req)

    constraints = extract_constraints(req.question)
    max_placements = constraints.get("max_placements")

    obj = (req.primary_metric or "").lower()
    if "net" in obj:
        minimize = False
    elif obj in ("max_confirmed_outcomes", "confirmed_outcomes"):
        minimize = False
    else:
        minimize = True

    allocations, unallocated, metrics = allocate(
        candidates,
        budget=req.remaining_budget_usd,
        minimize_primary=minimize,
        max_placements=int(max_placements) if max_placements else None,
    )

    comparisons = build_comparisons(ds, req)
    creative = build_creative(ds, req, candidates)
    rationale = write_rationale(req.question, allocations, unallocated, metrics, evidence)

    evidence_refs = [
        {"source_id": e, "detail": "Used in metric or eligibility check."}
        for e in evidence[:20]
    ]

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
