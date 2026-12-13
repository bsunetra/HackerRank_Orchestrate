# Failure Analysis

| # | Input / case | What went wrong | Root cause | Fix applied or planned |
|---|--------------|-----------------|------------|------------------------|
| 1 | net_value questions | Ranking by cost_per_outcome | Per-unit values live only in free-text question | LLM constraint extractor + verification |
| 2 | Pending secondary | Could fund unsafe options | Missing status handling | meets_limit=None → allowed but ranked lower; False → blocked |
| 3 | Schema column names | Query errors on some tables | Dataset columns not fully documented | Defensive `_num()` multi-key lookups |
| 4 | Shared scope caps | Extra allocations beyond scope `max_spend_usd` (21/37 -> 37/37) | `scope_cap` was checked per `(ad, scope)` instead of shared per `scope_id` | Track `scope_remaining` per `scope_id` in `allocator.py` |
| 5 | Duplicate snapshots & `ad_limits` | Summing multiple `outcome_reports` snapshots or stale `ad_limits` | Multiple `reported_on` / `effective_on` rows per `delivery_id` / `(scope_id, ad_id)` | Exclude operational dashboard exports; take latest settled snapshot & latest effective limit |
| 6 | OpenRouter daily 429 | Run stalled/crashed on `free-models-per-day` | Retrying all fallback models with `time.sleep(1.0)` | Trip `_API_EXHAUSTED = True` immediately on daily 429s and fall back to templates |

## Where it is most likely to break at scale
- OpenRouter free-tier rate limits if cache is cold and every case calls the model.
- Joins when delivery_id / scope_id naming is inconsistent across sqlite files.
- Video segment creative recommendations are heuristic, not vision-model grounded.
