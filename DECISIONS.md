# Decision Log

| # | Time | Decision | Alternatives considered | Why this one | Risk / tradeoff |
|---|------|----------|-------------------------|--------------|-----------------|
| 1 | Dec 12 | Hybrid: code decides, LLM extracts/writes | Full agentic LLM loop; pure regex | Matches winner pattern; auditable; survives free-tier limits | Schema drift in SQLite needs defensive column names |
| 2 | Dec 12 | OpenRouter free models (Nemotron Ultra / Lightning / Gemma) | Local Ollama only; paid API | No key provided by challenge; free multimodal options exist | 50 req/day without $10 top-up → must cache + selective calls |
| 3 | Dec 12 | Hard secondary-limit filter before funding | Soft penalty in ranking | Client limits are hard constraints in the brief | May leave more budget unallocated |
| 4 | Dec 12 | as_of cutoff on all performance queries | Ignore dates for speed | Explicit requirement; avoids pending leakage | Column name variance across tables |
| 5 | Dec 12 | Disk cache keyed by model+messages hash | No cache | Free-tier survival + resume | Cache invalidation if prompts change |
| 6 | Dec 12 | Hallucination guard on extracted numbers | Trust model JSON | Free models can invent ad IDs / values | May drop valid extractions if formatting differs |

## Things I chose NOT to build (scope discipline)
- Full vision pass on every image/video (too slow / too many free-tier calls).
- Multi-step tool-calling agent loop (harder to defend under non-determinism).
- Hand-tuned per-case answers (forbidden; also fragile).
