# Failure Analysis

| # | Input / case | What went wrong | Root cause | Fix applied or planned |
|---|--------------|-----------------|------------|------------------------|
| 1 | net_value questions | Ranking by cost_per_outcome | Per-unit values live only in free-text question | LLM constraint extractor + verification |
| 2 | Pending secondary | Could fund unsafe options | Missing status handling | meets_limit=None → allowed but ranked lower; False → blocked |
| 3 | Schema column names | Query errors on some tables | Dataset columns not fully documented | Defensive `_num()` multi-key lookups |

## Where it is most likely to break at scale
- OpenRouter free-tier rate limits if cache is cold and every case calls the model.
- Joins when delivery_id / scope_id naming is inconsistent across sqlite files.
- Video segment creative recommendations are heuristic, not vision-model grounded.
