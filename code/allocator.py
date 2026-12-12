"""Deterministic metric computation + budget allocator.

Model never decides numbers or final spend. Code does.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class Candidate:
    ad_variant_id: str
    scope_id: str
    primary_name: str
    primary_value: Optional[float]
    primary_status: str  # confirmed | pending | unavailable
    secondary_name: str
    secondary_value: Optional[float]
    secondary_status: str
    secondary_operator: str
    secondary_limit: float
    meets_limit: Optional[bool]
    max_spend: float
    evidence_ids: list[str] = field(default_factory=list)
    notes: str = ""


def _safe_div(num: float, den: float) -> Optional[float]:
    if den is None or den == 0:
        return None
    return num / den


def meets_secondary(value: Optional[float], op: str, limit: float) -> Optional[bool]:
    if value is None:
        return None
    op = (op or "<=").strip()
    if op in ("<=", "≤"):
        return value <= limit
    if op in (">=", "≥"):
        return value >= limit
    if op == "<":
        return value < limit
    if op == ">":
        return value > limit
    if op == "==":
        return abs(value - limit) < 1e-9
    return None


def rank_key(c: Candidate, minimize: bool = True) -> tuple:
    """Sort key: prefer candidates that meet secondary limit and have confirmed primary."""
    ok = c.meets_limit is True
    confirmed = c.primary_status == "confirmed" and c.primary_value is not None
    val = c.primary_value if c.primary_value is not None else (1e18 if minimize else -1e18)
    if minimize:
        return (0 if ok else 1, 0 if confirmed else 1, val)
    return (0 if ok else 1, 0 if confirmed else 1, -val)


def allocate(
    candidates: list[Candidate],
    budget: float,
    minimize_primary: bool = True,
    max_placements: Optional[int] = None,
) -> tuple[list[dict], float, list[dict]]:
    """Greedy pack by rank. Returns (allocations, unallocated, decision_metrics)."""
    # Only fund options that pass secondary limit when we can evaluate it
    fundable = [c for c in candidates if c.meets_limit is not False]
    fundable.sort(key=lambda c: rank_key(c, minimize=minimize_primary))

    allocations: list[dict] = []
    metrics: list[dict] = []
    remaining = float(budget)
    used = 0

    for c in fundable:
        if remaining <= 0:
            break
        if max_placements is not None and used >= max_placements:
            break
        spend = min(remaining, max(0.0, float(c.max_spend or remaining)))
        if spend <= 0:
            continue
        allocations.append(
            {
                "ad_variant_id": c.ad_variant_id,
                "scope": {"scope_id": c.scope_id},
                "allocation_usd": round(spend, 2),
            }
        )
        metrics.append(
            {
                "ad_variant_id": c.ad_variant_id,
                "scope": {"scope_id": c.scope_id},
                "primary": {
                    "name": c.primary_name,
                    "value": c.primary_value,
                    "unit": "USD" if "cost" in (c.primary_name or "").lower() else None,
                    "status": c.primary_status,
                },
                "secondary": {
                    "name": c.secondary_name,
                    "value": c.secondary_value,
                    "unit": "percent" if "rate" in (c.secondary_name or "").lower() else None,
                    "status": c.secondary_status,
                    "operator": c.secondary_operator,
                    "limit": c.secondary_limit,
                    "meets_limit": c.meets_limit,
                },
            }
        )
        remaining -= spend
        used += 1

    # Always report metrics for considered candidates even if not funded
    seen = {(m["ad_variant_id"], m["scope"]["scope_id"]) for m in metrics}
    for c in candidates:
        key = (c.ad_variant_id, c.scope_id)
        if key in seen:
            continue
        metrics.append(
            {
                "ad_variant_id": c.ad_variant_id,
                "scope": {"scope_id": c.scope_id},
                "primary": {
                    "name": c.primary_name,
                    "value": c.primary_value,
                    "unit": "USD" if "cost" in (c.primary_name or "").lower() else None,
                    "status": c.primary_status,
                },
                "secondary": {
                    "name": c.secondary_name,
                    "value": c.secondary_value,
                    "unit": "percent" if "rate" in (c.secondary_name or "").lower() else None,
                    "status": c.secondary_status,
                    "operator": c.secondary_operator,
                    "limit": c.secondary_limit,
                    "meets_limit": c.meets_limit,
                },
            }
        )

    unallocated = round(max(0.0, remaining), 2)
    return allocations, unallocated, metrics
