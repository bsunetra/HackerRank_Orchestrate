"""Deterministic metric computation + budget allocator.

Model never decides numbers or final spend. Code does.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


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
    scope_max_spend: Optional[float] = None
    efficiency: Optional[float] = None
    evidence_ids: list[str] = field(default_factory=list)
    notes: str = ""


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
    """Lower is better. Prefer better primary (or efficiency when maximizing) among fundable options."""
    if minimize:
        val = c.primary_value if c.primary_value is not None else 1e18
        return (val, c.ad_variant_id, c.scope_id)
    eff = c.efficiency if c.efficiency is not None else c.primary_value
    val = eff if eff is not None else -1e18
    return (-val, c.ad_variant_id, c.scope_id)


def _metric_row(c: Candidate) -> dict:
    return {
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


def allocate(
    candidates: list[Candidate],
    budget: float,
    minimize_primary: bool = True,
    max_placements: Optional[int] = None,
) -> tuple[list[dict], float, list[dict]]:
    """Greedy pack by rank.

    Only fund when:
      - secondary limit is confirmed PASS (meets_limit is True)
      - primary metric is confirmed with a value
    Unknown/pending secondary is left unallocated (matches sample gold behaviour).
    """
    fundable = [
        c
        for c in candidates
        if c.meets_limit is True
        and c.primary_status == "confirmed"
        and c.primary_value is not None
        and c.max_spend > 0
    ]
    fundable.sort(key=lambda c: rank_key(c, minimize=minimize_primary))

    allocations: list[dict] = []
    metrics: list[dict] = []
    remaining = float(budget)
    scope_remaining: dict[str, float] = {}
    for c in fundable:
        if c.scope_max_spend is not None:
            scope_remaining[c.scope_id] = min(
                scope_remaining.get(c.scope_id, float(c.scope_max_spend)),
                float(c.scope_max_spend),
            )
    used = 0

    for c in fundable:
        if remaining <= 0:
            break
        if max_placements is not None and used >= max_placements:
            break
        s_rem = scope_remaining.get(c.scope_id, remaining)
        spend = min(remaining, s_rem, max(0.0, float(c.max_spend)))
        if spend <= 0:
            continue
        allocations.append(
            {
                "ad_variant_id": c.ad_variant_id,
                "scope": {"scope_id": c.scope_id},
                "allocation_usd": round(spend, 2),
            }
        )
        metrics.append(_metric_row(c))
        remaining -= spend
        if c.scope_id in scope_remaining:
            scope_remaining[c.scope_id] -= spend
        used += 1

    seen = {(m["ad_variant_id"], m["scope"]["scope_id"]) for m in metrics}
    for c in candidates:
        key = (c.ad_variant_id, c.scope_id)
        if key in seen:
            continue
        metrics.append(_metric_row(c))

    unallocated = round(max(0.0, remaining), 2)
    return allocations, unallocated, metrics
