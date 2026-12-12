# 30-Minute Voice Interview Prep

## My 90-second summary
1. **Problem:** Allocate remaining campaign budgets across ads and scopes while protecting a secondary metric and only using evidence available by the decision date.
2. **Approach:** Hybrid agent. SQLite tools with as_of cutoffs feed a deterministic candidate builder and budget allocator. OpenRouter free models (Nemotron) only extract soft constraints from the free-text question and write the rationale. Numbers never come from the model.
3. **Key tradeoff:** I left money unallocated when options fail the secondary limit or lack confirmed outcomes, instead of maximizing spend. Safety and honesty over forced allocation.
4. **Failure I found:** Early versions ranked net-value cases by cost-per-outcome because unit values were only in the question text. Fixed with validated constraint extraction.
5. **With another day:** Add selective multimodal calls on video openings and a stronger sample-vs-gold diff against sample_output.csv.

## Numbers to know cold
- Sample match rate after fixes: _(fill after you run)_
- Full run: 500 cases
- Model calls on full run: as low as possible via cache + selective triggers

## Likely questions
- **Why hybrid?** Auditable, reproducible core; LLM only where language judgment helps.
- **Temperature 0 enough?** No. Floating point, tool order, hosted model variance. We pin seed, cache, and keep decisions in code.
- **Where does it fail?** Schema column drift; free-tier rate limits; pending metrics.
- **What did you not build?** Full VLM on every creative; multi-hop agent loops.

## Setup checklist
- [ ] Mic/camera/internet + hotspot
- [ ] Code freeze ~3:30 PM IST 13 Dec
- [ ] Submit by ~4:30 PM IST
- [ ] Interview opens after submit; closes 7 PM IST
