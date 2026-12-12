# HackerRank Orchestrate – Dec 2026 (Holiday Edition)

**Agent summary:** Hybrid media-budget planner. Deterministic code computes cost-per-outcome / net value, enforces secondary limits and spend caps, and allocates budget. OpenRouter free models (Nemotron / Gemma) only extract soft constraints from free-text questions and write rationales.

```
request → tools (SQLite, as_of cutoff) → candidates → [code allocates]
                                              ↘ [LLM: constraints + rationale]
```

## Problem
Recommend which ads to fund, in which scopes, and how to split remaining budget across 500 marketing requests. Respect eligibility, secondary metric limits, and leave unsupported spend unallocated. Cite evidence and optionally propose creative edits or A/B tests.

## Approach
1. **Tools** (`code/tools.py`) – read briefs, scopes, delivery, outcomes, secondary reports, A/B tests, video segments. Every performance query filters `reported_on <= as_of`.
2. **Candidates + allocator** (`code/allocator.py`) – recompute primary/secondary from raw counts; hard-filter options that fail the secondary limit; greedy pack under budget and caps.
3. **Selective LLM** (`code/llm.py`) – OpenRouter free models, disk cache, hallucination guard (numbers must appear in the question). Off by default if no `OPENROUTER_API_KEY`.
4. **Evaluator** (`code/evaluation/`) – schema + “no funding of secondary failures” checks; usage report template.

## How to run
```bash
# 1. Get the official dataset next to this repo (or clone the starter and work there)
git clone https://github.com/interviewstreet/hackerrank-orchestrate-december26.git /tmp/orch
ln -s /tmp/orch/dataset ./dataset   # or copy

# 2. Optional: free OpenRouter key → https://openrouter.ai/keys
export OPENROUTER_API_KEY=sk-or-...
# Optional model override
# export ORCH_MODEL=nvidia/nemotron-3.5-lightning:free

# 3. Install + run
python -m venv .venv && source .venv/bin/activate   # or Windows equivalent
pip install -r requirements.txt
python code/main.py --samples          # 37 samples first
python code/main.py                    # full 500 → output.csv at repo root
python code/evaluation/main.py
python check_determinism.py "ORCH_LLM=off python code/main.py --samples" output.csv
```

Fully deterministic mode (no API calls):
```bash
ORCH_LLM=off python code/main.py
```

## Unique design choices
- **Model describes, code decides** – numbers and final spend never come from the LLM.
- **Confidence via unallocated budget** – if nothing passes secondary or is confirmed, money stays unallocated and the rationale explains why.
- **Constraint extraction with verification** – model-suggested numbers are discarded unless they appear in the original question text.
- **Free-model survival** – aggressive disk cache + fallback model list to stay under OpenRouter free-tier rate limits.

## Submission layout
Upload from the official starter checkout preferred:
- `code.zip` – contents of `code/` (no venv, no dataset, no `.env`)
- `output.csv` – agent output for all 500 requests
- chat transcript zip (`log.txt` + agent traces per official instructions)

## Files
| Path | Role |
|------|------|
| `code/main.py` | CLI entry |
| `code/agent.py` | Orchestration |
| `code/tools.py` | SQLite evidence tools |
| `code/allocator.py` | Metrics + budget packer |
| `code/llm.py` | OpenRouter client + cache |
| `code/evaluation/` | Evals + usage report |
| `DECISIONS.md` | Design log |
| `FAILURES.md` | Failure log |
| `INTERVIEW_PREP.md` | Voice interview notes |
