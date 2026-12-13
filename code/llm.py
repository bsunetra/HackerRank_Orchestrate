"""OpenRouter free-model client with aggressive caching and selective use.

Rate limits on free tier are tight (~50 req/day without $10 top-up).
Only call the model when the question has soft constraints or we need a rationale.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

CACHE_DIR = Path(__file__).resolve().parent / ".cache"
CACHE_DIR.mkdir(exist_ok=True)

_API_EXHAUSTED = False
_USAGE_STATS: dict[str, dict[str, int]] = {}


def reset_usage_stats() -> None:
    _USAGE_STATS.clear()


def write_usage_report(path: Path, total_requests: int) -> None:
    total_calls = sum(v["calls"] for v in _USAGE_STATS.values())
    total_in = sum(v["input_tokens"] for v in _USAGE_STATS.values())
    total_out = sum(v["output_tokens"] for v in _USAGE_STATS.values())
    total_tok = total_in + total_out
    avg_tok = round(total_tok / total_requests, 2) if total_requests else 0.0

    lines = [
        "# Token usage report",
        "",
        "Generated automatically from the run that produced `output.csv`.",
        "",
        "## Models",
        "| Provider | Model | Calls | Input tokens | Output tokens |",
        "|----------|-------|------:|-------------:|--------------:|",
    ]
    if _USAGE_STATS:
        for model_name, st in sorted(_USAGE_STATS.items()):
            lines.append(
                f"| OpenRouter | {model_name} | {st['calls']} | {st['input_tokens']} | {st['output_tokens']} |"
            )
    else:
        lines.append(f"| OpenRouter | {DEFAULT_MODEL} | 0 | 0 | 0 |")

    lines.extend(
        [
            "",
            "## Totals",
            f"- Requests in run: {total_requests}",
            f"- LLM calls made (uncached): {total_calls}",
            f"- Input tokens: {total_in}",
            f"- Output tokens: {total_out}",
            f"- Total tokens: {total_tok}",
            f"- Avg tokens / request: {avg_tok}",
            "- Estimated cost: $0.00 (free tier)",
            "- Estimated cost / request: $0.00",
            "",
            "## Notes",
            f"- Mode: {'LLM enabled' if llm_enabled() else 'ORCH_LLM=off (deterministic)'}",
            "- Caching enabled under `code/.cache/`",
        ]
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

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
    global _API_EXHAUSTED
    if not llm_enabled():
        return ""

    model = model or DEFAULT_MODEL
    key = _cache_key(model, messages)
    cached = _load_cache(key)
    if cached is not None:
        return cached

    if _API_EXHAUSTED:
        return ""

    try:
        from openai import OpenAI
    except ImportError:
        return ""

    client = OpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ["OPENROUTER_API_KEY"],
        timeout=20.0,
    )

    models_to_try = [model] + [m for m in FALLBACK_MODELS if m != model]
    auth_or_quota_errors = 0
    for m in models_to_try:
        for attempt in range(2):
            try:
                resp = client.chat.completions.create(
                    model=m,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    seed=42,
                )
                content = (resp.choices[0].message.content or "").strip()
                usage = getattr(resp, "usage", None)
                in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
                out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
                st = _USAGE_STATS.setdefault(m, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
                st["calls"] += 1
                st["input_tokens"] += in_tok
                st["output_tokens"] += out_tok
                if content:
                    _save_cache(key, content)
                return content
            except Exception as e:
                msg = str(e).lower()
                if "401" in msg or "402" in msg or "insufficient" in msg:
                    auth_or_quota_errors += 1
                    break
                if "free-models-per-day" in msg or "daily" in msg:
                    _API_EXHAUSTED = True
                    return ""
                if "429" in msg or "rate" in msg:
                    if attempt == 0:
                        time.sleep(1.0)
                        continue
                    auth_or_quota_errors += 1
                    break
                break
    if auth_or_quota_errors >= len(models_to_try):
        _API_EXHAUSTED = True
    return ""


CONSTRAINT_CUES = re.compile(
    r"(\$\d+|net\s*value|at\s+least|at\s+most|signed|use\s+at\s+most|"
    r"per-?unit|value\s+of|minimum\s+\d+|alternative\s+placement)",
    re.I,
)


def needs_constraint_extraction(question: str) -> bool:
    return bool(CONSTRAINT_CUES.search(question or ""))


def _deterministic_constraints(question: str, as_of: str = "") -> dict[str, Any]:
    """Extract hard numeric constraints directly from structured request phrasing."""
    q = question or ""
    out: dict[str, Any] = {}

    # 1. Per-unit contribution terms: "$22 per qualifying unit for ad_09 and $25 for ad_11"
    puv: dict[str, float] = {}
    for m in re.finditer(r"\$(\d+(?:\.\d+)?)\s+(?:per\s+qualifying\s+unit\s+)?for\s+(ad_\d+)", q, re.I):
        puv[m.group(2)] = float(m.group(1))
    if puv:
        out["per_unit_values"] = puv

    # 2. Minimum confirmed outcomes threshold: "Require at least 9 confirmed outcomes"
    m_min = re.search(r"Require\s+at\s+least\s+(\d+)\s+confirmed\s+outcomes", q, re.I)
    if m_min:
        out["min_outcomes"] = int(m_min.group(1))

    # 3. Single-placement / at-most-one block
    if re.search(
        r"(?:Book\s+at\s+most\s+one\s+complete\s+block|reservations\s+are\s+full-budget\s+alternatives|Use\s+at\s+most\s+one)",
        q,
        re.I,
    ):
        out["max_placements"] = 1

    # 4. Shared ad cap: "The shared cap covers ad_135 and ad_136 together. ... effective on YYYY-MM-DD is/was $110."
    m_cov = re.search(r"shared\s+cap\s+covers\s+((?:ad_\d+(?:\s*(?:,|and)\s*)?)+)\s+together", q, re.I)
    if m_cov:
        ads = re.findall(r"ad_\d+", m_cov.group(1), re.I)
        caps = re.findall(
            r"shared\s+cap\s+published\s+and\s+effective\s+on\s+(\d{4}-\d{2}-\d{2})\s+(?:is|was)\s+\$(\d+(?:\.\d+)?)",
            q,
            re.I,
        )
        valid_caps = [(d, float(v)) for d, v in caps if not as_of or d <= as_of]
        if ads and valid_caps:
            valid_caps.sort(key=lambda x: x[0])
            out["shared_ad_caps"] = [{"ads": ads, "cap": valid_caps[-1][1]}]

    if re.search(r"leave\s+the\s+budget\s+unallocated\s+if\s+neither\s+offers\s+positive\s+net\s+value", q, re.I):
        out["require_positive_primary"] = True

    return out


def extract_constraints(question: str, as_of: str = "") -> dict[str, Any]:
    """Extract constraints deterministically first, then enrich with LLM when enabled."""
    base = _deterministic_constraints(question, as_of=as_of)
    if not needs_constraint_extraction(question) or not llm_enabled():
        return base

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
    if not raw:
        return base
    # Strip markdown fences and extract first JSON object if wrapped in prose
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I | re.M)
    m = re.search(r"\{.*\}", raw, flags=re.S)
    if m:
        raw = m.group(0)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return base
    if not isinstance(data, dict):
        return base

    # Hallucination guard: every numeric value must appear as a substring
    def present(n: Any) -> bool:
        if n is None:
            return True
        s = str(n)
        return s in question or s.replace(".0", "") in question

    cleaned: dict[str, Any] = dict(base)
    if isinstance(data.get("per_unit_values"), dict):
        puv: dict[str, float] = dict(cleaned.get("per_unit_values") or {})
        for k, v in data["per_unit_values"].items():
            if present(v) and str(k) not in puv:
                try:
                    puv[str(k)] = float(v)
                except (TypeError, ValueError):
                    pass
        if puv:
            cleaned["per_unit_values"] = puv
    for k in ("min_outcomes", "max_placements"):
        if k not in cleaned and k in data and data[k] is not None and present(data[k]):
            try:
                cleaned[k] = int(float(data[k]))
            except (TypeError, ValueError):
                pass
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
    if n:
        funded_desc = ", ".join(
            f"{a['ad_variant_id']} in {a['scope']['scope_id']} (${a['allocation_usd']:.2f})"
            for a in allocations[:4]
        )
        parts = [
            f"Funded {n} placement(s) ({funded_desc}) using confirmed performance available by the decision cutoff."
        ]
    else:
        parts = ["Funded 0 placements because no eligible option met all constraints by the decision cutoff."]
    if unallocated > 0:
        parts.append(
            f"Left ${unallocated:.2f} unallocated because remaining options fail the secondary limit,"
            " lack confirmed outcomes, or hit spend caps."
        )
    if metrics:
        parts.append("Primary and secondary metrics were recomputed from raw delivery and report rows.")
    return " ".join(parts)
