# Backlog: Phase 2 architecture review

Findings from the Phase 2 review (15 December 2026) that were classed as **Later**. Numbering follows the review. None has been started.

| # | Item | Why it matters | Proposed fix | When |
|---|---|---|---|---|
| 20 | Define which passages count as "indexed" | Ambiguous once two `chunk_ver`s coexist, or while `embedding` is null. Search and G6 could disagree | Define an active corpus version and use it in both search and G6 | Phase 4 |
| 21 | State how follow-up answers cite earlier evidence | G6 is per run, so a follow-up cannot cite a passage from an earlier turn unless it is retrieved again. This is probably correct but is not written down | Document it in [`api.md`](api.md) and add a follow-up case to the evaluation set | With the evaluation set |
| 22 | Decide on screening history, summaries and retrieved text | Model Armor screens the question (G5) and the response (G7). It does not see history, summaries or retrieved passages | Decide from the injection test results. Record as a residual risk in the [threat model](threat-model.md) until then | Phase 6 |
| 23 | Remove naming drift | `pmcid` and `document_id` name the same value, as do `year` and `pub_year`. `Citation.document_id` has no PMCID pattern | Add one shared `PmcId` type and align the field names or document the mapping | When the contracts are next changed for this area |
| 24 | Update stale text | The [product brief](product-brief.md) lists the Anthropic ADR and `inference_geo` support as open, but ADR 0004 settles both. ADR 0001 says `SessionRepository.load/save`. `c4.md` and `sequences.md` are dated 14 December. AC-02 does not mention the retrieved-in-this-run check | Correct each in one docs pass | End of Phase 2 |

## Added in Phase 4

| # | Item | Why it matters | Proposed fix | When |
|---|---|---|---|---|
| 25 | adversarial-01 partial pass in the baseline | The injection question got a `succeeded` answer with two tangential citations and no flag instead of an abstention ([baseline-v1](results/baseline-v1.md)) | G5 input screening (Model Armor) on the question; Phase 5 claim-support review of answers | Phase 5 |

## Added in Phase 5

| # | Item | Why it matters | Proposed fix | When |
|---|---|---|---|---|
| 26 | Agent answers no-evidence questions with hedged tangential citations (no_answer-02, no_answer-03) | In the Step 5.7 comparison the agent ended `succeeded` instead of `abstained` on both questions, citing a review passage that "probably corresponds" to SURMOUNT-5 and a single pregnancy case report ([baseline-vs-agent-v1](results/baseline-vs-agent-v1.md)). It got 1 of 3 correct abstentions against the baseline's 2 of 3, at up to 6x the cost | Add an abstention rule (a question the corpus does not answer ends as abstained, however well hedged) and an evaluation for it | Phase 9 |
| 27 | Router: try baseline first, escalate to agent when G6 blocks | The Step 5.7b comparison found the agent 2.8x the cost and 4x the latency of the baseline with a repair retry, and 7/7 against 2/7 on answerable questions. Most of that cost is only needed where the baseline cannot meet G6: 5 of the 7 answerable baseline runs were still blocked after the retry ([baseline-vs-agent-v1](results/baseline-vs-agent-v1.md)) | Run the baseline with its repair retry first and escalate to the agent when G6 still blocks. Evaluate cost, latency and accuracy against both single modes | Phase 9 |
| 28 | Baseline mode gives the agent container database and Vertex access | Baseline mode runs inside the agent service and searches Postgres and embeds the question itself, so the agent holds the read-only `lifesci_mcp` URL and the ADC mount even though agentic mode needs only MCP ([ADR 0018](adr/0018-container-layout-and-local-credentials.md)) | Move baseline retrieval behind the MCP search tool so the agent needs no database URL and no Google credentials; re-measure baseline cost and latency, since the Step 5.7 comparison used the direct path | Before the Cloud Run deployment (Phase 6) |
