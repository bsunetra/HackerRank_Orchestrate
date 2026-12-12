"""OpenRouter free-model client with aggressive caching and selective use.

Rate limits on free tier are tight (~50 req/day without $10 top-up).
Only call the model when the question has soft constraints or we need a rationale.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

CACHE_DIR = Path(__file__).resolve().parent / ".cache"
CACHE_DIR.mkdir(exist_ok=True)

# Prefer strong free reasoning model; fall back if rate-limited
DEFAULT_MODEL = os.environ.get(
    "ORCH_MODEL", "nvidia/nemotron-3-ultra-550b-a55b:free"
)
FALLBACK_MODELS = [
    "nvidia/nemotron-3.5-lightning:free",
    "google/gemma-4-31b-it:free",
    "meta/muse-ember-1.1:free",
]


def _cache_key(model: str, messages: list[dict]) -> str:
    blob = json.dumps({"model": model, "messages": messages}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def _load_cache(key: str) -> Optional[str]:
    p = CACHE_DIR / f"{key}.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8")).get("content")
    return None


def _save_cache(key: str, content: str) -> None:
    p = CACHE_DIR / f"{key}.json"
    p.write_text(json.dumps({"content": content}), encoding="utf-8")


def llm_enabled() -> bool:
    if os.environ.get("ORCH_LLM", "on").lower() in ("0", "off", "false", "no"):
        return False
    return bool(os.environ.get("OPENROUTER_API_KEY"))


def chat(
    messages: list[dict],
    model: Optional[str] = None,
    temperature: float = 0.0,
    max_tokens: int = 800,
) -> str:
    if not llm_enabled():
        return ""

    model = model or DEFAULT_MODEL
    key = _cache_key(model, messages)
    cached = _load_cache(key)
    if cached is not None:
        return cached

    try:
        from openai import OpenAI
    except ImportError as e:
        raise RuntimeError("pip install openai") from e

    client = OpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ["OPENROUTER_API_KEY"],
    )

    models_to_try = [model] + [m for m in FALLBACK_MODELS if m != model]
    last_err: Exception | None = None
    for m in models_to_try:
        try:
            resp = client.chat.completions.create(
                model=m,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                seed=42,
            )
            content = (resp.choices[0].message.content or "").strip()
            _save_cache(key, content)
            return content
        except Exception as e:  # rate limit / model offline
            last_err = e
            continue
    if last_err:
        raise last_err
    return ""


CONSTRAINT_CUES = re.compile(
    r"(\$\d+|net\s*value|at\s+least|at\s+most|signed|use\s+at\s+most|"
    r"per-?unit|value\s+of|minimum\s+\d+|alternative\s+placement)",
    re.I,
)


def needs_constraint_extraction(question: str) -> bool:
    return bool(CONSTRAINT_CUES.search(question or ""))


def extract_constraints(question: str) -> dict[str, Any]:
    """Ask the model for structured constraints; validate numbers appear in text."""
    if not needs_constraint_extraction(question) or not llm_enabled():
        return {}

    prompt = (
        "Extract marketing budget constraints from the client request.\n"
        "Return ONLY valid JSON with optional keys:\n"
        '  per_unit_values: {"ad_id": number},\n'
        "  min_outcomes: number or null,\n"
        "  max_placements: number or null,\n"
        "  notes: short string\n"
        "Every number you output MUST appear in the request text.\n\n"
        f"Request:\n{question}\n"
    )
    raw = chat(
        [
            {"role": "system", "content": "You extract structured constraints. JSON only."},
            {"role": "user", "content": prompt},
        ],
        max_tokens=400,
    )
    # Strip markdown fences if present
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I | re.M)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}

    # Hallucination guard: every numeric value must appear as a substring
    def present(n: Any) -> bool:
        if n is None:
            return True
        s = str(n)
        return s in question or s.replace(".0", "") in question

    cleaned: dict[str, Any] = {}
    if isinstance(data.get("per_unit_values"), dict):
        cleaned["per_unit_values"] = {
            k: v for k, v in data["per_unit_values"].items() if present(v)
        }
    for k in ("min_outcomes", "max_placements"):
        if k in data and present(data[k]):
            cleaned[k] = data[k]
    if data.get("notes"):
        cleaned["notes"] = str(data["notes"])[:200]
    return cleaned


def write_rationale(
    question: str,
    allocations: list[dict],
    unallocated: float,
    metrics: list[dict],
    evidence_ids: list[str],
) -> str:
    if not llm_enabled():
        return _template_rationale(allocations, unallocated, metrics)

    summary = {
        "allocations": allocations,
        "unallocated_budget_usd": unallocated,
        "metrics_sample": metrics[:5],
        "evidence_ids": evidence_ids[:12],
    }
    prompt = (
        "Write a brief client-facing rationale (3-6 sentences) for this budget plan.\n"
        "Cite only the evidence IDs provided. Do not invent numbers.\n"
        "Explain primary metric, secondary limit, and why any budget is left unallocated.\n\n"
        f"Client question:\n{question[:1200]}\n\n"
        f"Plan summary (JSON):\n{json.dumps(summary, ensure_ascii=False)[:2500]}\n"
    )
    text = chat(
        [
            {"role": "system", "content": "You are a careful media planner. Be concise and factual."},
            {"role": "user", "content": prompt},
        ],
        max_tokens=350,
    )
    return text or _template_rationale(allocations, unallocated, metrics)


def _template_rationale(allocations: list[dict], unallocated: float, metrics: list[dict]) -> str:
    n = len(allocations)
    parts = [
        f"Funded {n} placement(s) using confirmed performance available by the decision cutoff."
    ]
    if unallocated > 0:
        parts.append(
            f"Left ${unallocated:.2f} unallocated because remaining options fail the secondary limit,"
            " lack confirmed outcomes, or hit spend caps."
        )
    if metrics:
        parts.append("Primary and secondary metrics were recomputed from raw delivery and report rows.")
    return " ".join(parts)
