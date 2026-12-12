# HackerRank Orchestrate – Dec 2026 (Holiday Edition)

> One-line summary of what this agent does: _fill in_

## Problem
_What the challenge asked, in your own words (3-4 lines)._

## Approach
_The architecture in one paragraph. Which parts are model-driven (describe) and which are plain code (decide)?_

```
input -> [model: describe/extract] -> [code: validate + decide] -> output (+ confidence + reason)
```

## How to run
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python main.py            # produces outputs/output.csv (adjust to the task)
python check_determinism.py "python main.py" outputs/output.csv
```

## Results
| Metric | Value |
|---|---|
| Dev-set score | _fill in_ |
| Runs agree on rerun? | _yes / no, see check_determinism.py_ |

## What I deliberately did NOT build
_Scope cuts and why (see DECISIONS.md)._

## Limitations
_Top 3 known weaknesses (details in FAILURES.md)._

## Files
- `DECISIONS.md` – every design choice and its tradeoff
- `FAILURES.md` – real failure cases and root causes
- `INTERVIEW_PREP.md` – my spoken summary and likely questions
- `check_determinism.py` – runs the agent twice and diffs the output
