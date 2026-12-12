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


def _event_match(row_event: str, success_event: str) -> bool:
    if not success_event:
        return True
    a = (row_event or "").strip().lower()
    b = success_event.strip().lower()
    if not a:
        return False
    if a == b:
        return True
    # allow soft match on last token / containment for long event names
    if b in a or a in b:
        return True
    at = set(a.replace("-", "_").split("_"))
    bt = set(b.replace("-", "_").split("_"))
    if len(bt) >= 2 and bt.issubset(at):
        return True
    return False


def build_candidates(
    ds: Dataset, req: Request, constraints: dict[str, Any] | None = None
) -> tuple[list[Candidate], list[str]]:
    evidence: list[str] = []
    scopes = ds.eligible_scopes(req.case_id)
    candidates: list[Candidate] = []

    if constraints is None:
        constraints = extract_constraints(req.question, as_of=req.as_of)
    min_outcomes = constraints.get("min_outcomes")
    per_unit = dict(constraints.get("per_unit_values") or {})
    if req.outcome_value_usd is not None:
        per_unit.setdefault("__default__", req.outcome_value_usd)

    # Preload ad limits for this case's scopes
    all_limits = ds.get_ad_limits()

    for scope in scopes:
        scope_id = _first_id(scope, "scope_id", "id")
        # eligible flag already filtered, but double-check numeric 0
        elig = scope.get("eligible")
        if elig is not None and str(elig) in ("0", "false", "False"):
            continue

        scope_cap = _num(scope, "max_spend_usd", "max_spend", "spend_cap")
        if scope_cap is None:
            scope_cap = req.remaining_budget_usd

        deliveries = ds.get_delivery(scope_id=scope_id, as_of=req.as_of)

        # Group by ad_id within scope (sum spend / outcomes across deliveries)
        by_ad: dict[str, dict] = {}
        for d in deliveries:
            ad_id = _first_id(d, "ad_id", "ad_variant_id")
            if not ad_id:
                continue
            delivery_id = _first_id(d, "delivery_id", "id")
            spend = _num(d, "spend_usd", "spend", "cost") or 0.0
            slot = by_ad.setdefault(
                ad_id,
                {"spend": 0.0, "delivery_ids": [], "rows": []},
            )
            slot["spend"] += spend
            if delivery_id:
                slot["delivery_ids"].append(delivery_id)
                evidence.append(f"delivery:{delivery_id}")
            slot["rows"].append(d)

        if not by_ad:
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
                    max_spend=float(scope_cap),
                )
            )
            continue

        for ad_id, agg in by_ad.items():
            spend = agg["spend"]
            delivery_ids = agg["delivery_ids"]

            # Outcomes: only the client's success_event, latest signed snapshot per (delivery_id, event)
            confirmed = 0.0
            primary_status = "unavailable"
            pending_hint = False
            for did in delivery_ids:
                latest_by_event: dict[str, tuple[tuple[str, str], float, str]] = {}
                for o in ds.get_outcomes(as_of=req.as_of, delivery_id=did):
                    if not _event_match(str(o.get("event") or ""), req.success_event):
                        # funnel events may indicate activity still settling
                        if str(o.get("stage") or "").lower() == "funnel":
                            pending_hint = True
                        continue
                    mdef = str(o.get("measurement_definition") or "").lower()
                    if "operational dashboard export" in mdef:
                        continue
                    c = _num(o, "count", "confirmed_outcomes", "outcomes")
                    if c is None:
                        continue
                    # settles_on after as_of => still pending
                    settles = o.get("settles_on")
                    if settles and req.as_of and str(settles) > str(req.as_of):
                        pending_hint = True
                        continue
                    ev_key = str(o.get("event") or "").strip().lower()
                    rep_key = (str(o.get("reported_on") or ""), _first_id(o, "report_id", "id"))
                    prev = latest_by_event.get(ev_key)
                    if prev is None or rep_key >= prev[0]:
                        latest_by_event[ev_key] = (rep_key, c, rep_key[1])
                for _, c, oid in latest_by_event.values():
                    confirmed += c
                    primary_status = "confirmed"
                    if oid:
                        evidence.append(f"outcome:{oid}")

            if primary_status != "confirmed" and (spend > 0 or pending_hint):
                primary_status = "pending"
            elif min_outcomes is not None and confirmed < float(min_outcomes):
                primary_status = "unproven"

            primary_value: float | None = None
            efficiency: float | None = None
            primary_name = req.primary_metric or "cost_per_outcome"
            unit_val = per_unit.get(ad_id, per_unit.get("__default__"))

            if "net" in (primary_name or "").lower():
                if confirmed > 0 and unit_val is not None:
                    primary_value = float(unit_val) * confirmed - spend
                    if req.incentive_cost_usd:
                        primary_value -= float(req.incentive_cost_usd) * confirmed
                    primary_name = "net_value"
                    if primary_status == "confirmed":
                        if spend > 0:
                            efficiency = primary_value / spend
            elif primary_name in ("max_confirmed_outcomes", "confirmed_outcomes"):
                if primary_status == "confirmed":
                    primary_value = confirmed
                    if spend > 0:
                        efficiency = confirmed / spend
            else:
                primary_name = "cost_per_outcome"
                if confirmed > 0:
                    primary_value = spend / confirmed
                    if primary_status not in ("unproven",):
                        primary_status = "confirmed"

            # Secondary for this ad/scope via delivery_ids (latest settled snapshot per delivery+metric)
            sec_val: float | None = None
            sec_status = "unavailable"
            num_sum = 0.0
            den_sum = 0.0
            for did in delivery_ids:
                rows = ds.get_secondary(
                    as_of=req.as_of,
                    delivery_id=did,
                    metric_name=req.secondary_metric or None,
                )
                latest_sec: dict[str, tuple[tuple[str, str], float, float, str]] = {}
                for s in rows:
                    if req.secondary_metric and str(s.get("metric") or "") not in (
                        "",
                        req.secondary_metric,
                    ):
                        if str(s.get("metric") or "").lower() != req.secondary_metric.lower():
                            continue
                    settles = s.get("settles_on")
                    if settles and req.as_of and str(settles) > str(req.as_of):
                        continue
                    n = _num(s, "numerator")
                    d = _num(s, "denominator")
                    if n is not None and d:
                        m_key = str(s.get("metric") or "").lower()
                        rep_key = (str(s.get("reported_on") or ""), _first_id(s, "report_id", "id"))
                        prev = latest_sec.get(m_key)
                        if prev is None or rep_key >= prev[0]:
                            latest_sec[m_key] = (rep_key, n, d, rep_key[1])
                for _, n, d, sid in latest_sec.values():
                    num_sum += n
                    den_sum += d
                    if sid:
                        evidence.append(f"secondary:{sid}")
            if den_sum > 0:
                sec_val = 100.0 * num_sum / den_sum
                sec_status = "confirmed"

            meets = meets_secondary(sec_val, req.secondary_operator, req.secondary_limit)

            # Caps: scope max + latest effective ad_limits row per (scope_id, ad_id)
            ad_cap = float(scope_cap)
            best_lim_key: tuple[str, str, str] | None = None
            best_lim_cap: float | None = None
            for lim in all_limits:
                if str(lim.get("ad_id") or "") != ad_id:
                    continue
                if str(lim.get("scope_id") or "") not in ("", scope_id):
                    continue
                rep = str(lim.get("reported_on") or "")
                eff = str(lim.get("effective_on") or "")
                if rep and req.as_of and rep > str(req.as_of):
                    continue
                if eff and req.as_of and eff > str(req.as_of):
                    continue
                cap = _num(lim, "max_spend_usd", "max_spend")
                if cap is not None:
                    lim_key = (eff, rep, _first_id(lim, "limit_id", "id"))
                    if best_lim_key is None or lim_key >= best_lim_key:
                        best_lim_key = lim_key
                        best_lim_cap = cap
            if best_lim_cap is not None:
                ad_cap = min(ad_cap, best_lim_cap)

            candidates.append(
                Candidate(
                    ad_variant_id=ad_id,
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
                    scope_max_spend=float(scope_cap),
                    efficiency=efficiency,
                    evidence_ids=[e for e in evidence if e],
                )
            )

    return candidates, list(dict.fromkeys(evidence))


def build_comparisons(ds: Dataset, req: Request) -> list[dict]:
    """Attach A/B tests whose deliveries belong to this case's scopes."""
    scope_ids = {str(s.get("scope_id")) for s in ds.get_scopes(req.case_id)}
    deliveries = []
    for sid in scope_ids:
        deliveries.extend(ds.get_delivery(scope_id=sid, as_of=req.as_of))
    delivery_ids = {str(d.get("delivery_id")) for d in deliveries}

    tests = ds.get_ab_tests(as_of=req.as_of)
    by_cmp: dict[str, list[dict]] = {}
    for t in tests:
        did = str(t.get("delivery_id") or "")
        if delivery_ids and did not in delivery_ids:
            continue
        cid = str(t.get("comparison_id") or "")
        by_cmp.setdefault(cid, []).append(t)

    out = []
    for cid, arms_rows in list(by_cmp.items())[:5]:
        arm_ids = sorted({str(r.get("arm_id")) for r in arms_rows if r.get("arm_id")})
        varied = arms_rows[0].get("changed_element") or "creative difference"
        held = arms_rows[0].get("held_fixed") or "audience, placement, offer"
        out.append(
            {
                "status": "analyzed",
                "comparison_id": cid,
                "arms": arm_ids,
                "varied": [varied[:240]],
                "held_fixed": [held[:240]],
                "finding": "Completed comparison available by cutoff for deliveries in this case.",
            }
        )
    return out


def build_creative(ds: Dataset, req: Request, candidates: list[Candidate]) -> list[dict]:
    recs = []
    # Prefer funded-like candidates that pass secondary
    ordered = sorted(
        candidates,
        key=lambda c: (0 if c.meets_limit is True else 1, c.primary_value or 1e18),
    )
    for c in ordered:
        for did_src in c.evidence_ids:
            if not did_src.startswith("delivery:"):
                continue
            did = did_src.split(":", 1)[1]
            for s in ds.get_video_segments(delivery_id=did):
                start_ms = s.get("segment_start_ms")
                end_ms = s.get("segment_end_ms")
                if start_ms is None:
                    continue
                start_s = float(start_ms) / 1000.0
                end_s = float(end_ms) / 1000.0 if end_ms is not None else None
                ref = f"{start_s:.2f}–{end_s:.2f}s" if end_s is not None else f"{start_s:.2f}s"
                recs.append(
                    {
                        "ad_variant_id": c.ad_variant_id,
                        "element": "video opening",
                        "proposed_change": "Test an opening cut on the high-retention segment window.",
                        "reference": ref,
                    }
                )
                break
        if recs:
            break
    return recs[:2]


def run_case(ds: Dataset, case_id: str) -> dict[str, Any]:
    req = ds.get_request(case_id)
    constraints = extract_constraints(req.question, as_of=req.as_of)
    candidates, evidence = build_candidates(ds, req, constraints=constraints)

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
        shared_ad_caps=constraints.get("shared_ad_caps"),
        require_positive_primary=bool(constraints.get("require_positive_primary")),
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
