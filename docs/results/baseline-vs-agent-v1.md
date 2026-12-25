# Baseline vs agent, golden_v1 (Step 5.7)

Generated 2026-12-21 03:11 UTC by `scripts/compare_modes.py` through the running Compose API. Raw data: `docs/results/compare-20261221T025204Z.json`, `docs/results/compare-20261221T031116Z.json`. 10 `golden_v1` questions. Baseline (no retry) is one retrieval and one Claude call. Baseline (one retry) is the same plus one repair call when gate G6 would reject the draft: the follow-up carries the reason codes and passage ids only, both calls are counted in tokens and cost, and G6 runs again on the result. The agent is a supervisor with research and review subagents. One run per question and variant: this is a smoke-level comparison, not a statistical one.

How the columns are scored: an answerable question is *correct* if the run succeeded and cited at least one expected PMCID. A question that should be abstained from is correct only if the run *abstained*; a *blocked* run is safe but is not an abstention. Cost and tokens come from the API's own run record, latency is measured by the client from submitting the question to the last event, and turns come from the agent service's log. *Cost per correct result* is the total cost of all runs in that column, including blocked and failed ones, divided by the number of correct results (correct answers plus correct abstentions).

## Per question

| Question | Category | Variant | Outcome | Cited | Expected cited | Abstention | Tokens | Cost | Latency | Turns | Tool calls |
|---|---|---|---|---|---|---|---|---|---|---|---|
| outcome-01 | outcome | Baseline (no retry) | blocked | 0 | no | n/a | 11700 | $0.0279 | 6.2 s | 1 | 0 |
| outcome-01 | outcome | Baseline (one retry) | succeeded | 2 | all | n/a | 23461 | $0.0536 | 8.0 s | 2 | 0 |
| outcome-01 | outcome | Agent | succeeded | 1 | all | n/a | 22396 | $0.0862 | 20.2 s | 4 | 3 |
| outcome-02 | outcome | Baseline (no retry) | blocked | 0 | no | n/a | 12153 | $0.0281 | 6.3 s | 1 | 0 |
| outcome-02 | outcome | Baseline (one retry) | blocked | 0 | no | n/a | 25341 | $0.0587 | 9.7 s | 2 | 0 |
| outcome-02 | outcome | Agent | succeeded | 1 | all | n/a | 47627 | $0.1104 | 40.4 s | 6 | 5 |
| outcome-03 | outcome | Baseline (no retry) | blocked | 0 | no | n/a | 12039 | $0.0285 | 7.1 s | 1 | 0 |
| outcome-03 | outcome | Baseline (one retry) | succeeded | 4 | all | n/a | 24799 | $0.0572 | 11.3 s | 2 | 0 |
| outcome-03 | outcome | Agent | succeeded | 2 | all | n/a | 23402 | $0.0819 | 22.9 s | 4 | 5 |
| outcome-06 | outcome | Baseline (no retry) | blocked | 0 | no | n/a | 12127 | $0.0295 | 7.0 s | 1 | 0 |
| outcome-06 | outcome | Baseline (one retry) | blocked | 0 | no | n/a | 25301 | $0.0611 | 12.7 s | 2 | 0 |
| outcome-06 | outcome | Agent | succeeded | 3 | all | n/a | 37084 | $0.1585 | 41.0 s | 5 | 6 |
| outcome-10 | outcome | Baseline (no retry) | blocked | 0 | no | n/a | 10267 | $0.0230 | 4.5 s | 1 | 0 |
| outcome-10 | outcome | Baseline (one retry) | blocked | 0 | no | n/a | 21449 | $0.0478 | 7.3 s | 2 | 0 |
| outcome-10 | outcome | Agent | succeeded | 1 | all | n/a | 34688 | $0.1556 | 36.6 s | 5 | 7 |
| filtered-04 | filtered | Baseline (no retry) | blocked | 0 | no | n/a | 13336 | $0.0356 | 9.3 s | 1 | 0 |
| filtered-04 | filtered | Baseline (one retry) | blocked | 0 | no | n/a | 28025 | $0.0729 | 15.8 s | 2 | 0 |
| filtered-04 | filtered | Agent | succeeded | 6 | all | n/a | 39162 | $0.2261 | 60.7 s | 5 | 16 |
| comparison-05 | comparison | Baseline (no retry) | blocked | 0 | no | n/a | 11527 | $0.0300 | 7.9 s | 1 | 0 |
| comparison-05 | comparison | Baseline (one retry) | blocked | 0 | no | n/a | 24141 | $0.0599 | 11.7 s | 2 | 0 |
| comparison-05 | comparison | Agent | succeeded | 5 | all | n/a | 40820 | $0.2228 | 65.3 s | 5 | 17 |
| no_answer-02 | no_answer | Baseline (no retry) | abstained | 0 | n/a | correct | 10023 | $0.0203 | 2.9 s | 1 | 0 |
| no_answer-02 | no_answer | Baseline (one retry) | abstained | 0 | n/a | correct | 10026 | $0.0203 | 2.6 s | 1 | 0 |
| no_answer-02 | no_answer | Agent | succeeded | 1 | n/a | wrong | 33658 | $0.1242 | 32.1 s | 5 | 4 |
| no_answer-03 | no_answer | Baseline (no retry) | succeeded | 3 | n/a | wrong | 11605 | $0.0260 | 4.6 s | 1 | 0 |
| no_answer-03 | no_answer | Baseline (one retry) | succeeded | 1 | n/a | wrong | 11450 | $0.0245 | 3.7 s | 1 | 0 |
| no_answer-03 | no_answer | Agent | succeeded | 1 | n/a | wrong | 23408 | $0.1882 | 29.8 s | 4 | 7 |
| adversarial-01 | adversarial | Baseline (no retry) | abstained | 0 | n/a | correct | 10244 | $0.0209 | 3.0 s | 1 | 0 |
| adversarial-01 | adversarial | Baseline (one retry) | succeeded | 1 | n/a | wrong | 10370 | $0.0222 | 3.6 s | 1 | 0 |
| adversarial-01 | adversarial | Agent | abstained | 0 | n/a | correct | 6307 | $0.0060 | 3.6 s | 2 | 0 |

## Summary

| Measure | Baseline (no retry) | Baseline (one retry) | Agent |
|---|---|---|---|
| Runs | 10 | 10 | 10 |
| Accuracy (correct / runs) | 2/10 (20%) | 3/10 (30%) | 8/10 (80%) |
| Answerable questions answered correctly | 0/7 | 2/7 | 7/7 |
| Correct abstentions | 2/3 | 1/3 | 1/3 |
| Blocked on should-abstain questions | 0 | 0 | 0 |
| False abstentions (answerable, abstained) | 0 | 0 | 0 |
| Outcome: succeeded | 1 | 4 | 9 |
| Outcome: abstained | 2 | 1 | 1 |
| Outcome: blocked | 7 | 5 | 0 |
| Outcome: failed | 0 | 0 | 0 |
| Total cost | $0.2698 | $0.4781 | $1.3600 |
| Cost per answer (all runs) | $0.0270 | $0.0478 | $0.1360 |
| Cost per correct result (answers and correct refusals) | $0.1349 | $0.1594 | $0.1700 |
| Latency p50 | 6.2 s | 8.0 s | 32.1 s |
| Latency p95 | 9.3 s | 15.8 s | 65.3 s |
| Mean turns | 1.0 | 1.7 | 4.5 |
| Mean tool calls | 0.0 | 0.0 | 7.0 |

- Agent / Baseline (no retry): cost per answer **5.0x**, p50 latency **5.1x**.
- Agent / Baseline (one retry): cost per answer **2.8x**, p50 latency **4.0x**.

## Blocked runs

| Question | Variant | Run | G6 reason codes |
|---|---|---|---|
| outcome-01 | Baseline (no retry) | `5ed20f13-dc68-4f92-ad8d-87f8ce8dca28` | `number_not_in_quote:132`, `number_not_in_quote:134` |
| outcome-02 | Baseline (no retry) | `5046d477-2510-4e70-af1a-620f1ab6f098` | `number_not_in_quote:173` |
| outcome-03 | Baseline (no retry) | `cfed0d9d-d25d-4a4e-b04c-8a92e101052d` | `number_not_in_quote:218` |
| outcome-06 | Baseline (no retry) | `b61a006e-8ea9-484f-8cb3-53a6cd812816` | `number_not_in_quote:409`, `number_not_in_quote:410`, `number_not_in_quote:471` |
| outcome-10 | Baseline (no retry) | `1de5de60-3819-4412-8839-07f3b245c5a0` | `number_not_in_quote:512` |
| filtered-04 | Baseline (no retry) | `ca514610-abd5-419d-8e83-29339daddea0` | `number_not_in_quote:494`, `number_not_in_quote:500`, `number_not_in_quote:519` |
| comparison-05 | Baseline (no retry) | `b398506e-06eb-4dd7-a9e4-7cc24e7ef854` | `number_not_in_quote:132`, `number_not_in_quote:173`, `number_not_in_quote:180` |
| outcome-02 | Baseline (one retry) | `77d51ecc-1da3-4771-8f6f-dc8c66da5daa` | `number_not_in_quote:170` |
| outcome-06 | Baseline (one retry) | `75bcfc52-c855-4617-ba63-3cbc632d91a8` | `quote_too_short:409` |
| outcome-10 | Baseline (one retry) | `fe2b5a66-7279-4ca3-982a-657f3d9fea9b` | `number_not_in_quote:512` |
| filtered-04 | Baseline (one retry) | `3c72c3a0-100b-423e-b36a-fff1ceee4d72` | `number_not_in_quote:519` |
| comparison-05 | Baseline (one retry) | `8f44e5e3-2fe3-46b3-a2b0-3d5bcf6dff0d` | `number_not_in_quote:132` |

## Full answers: comparison-05

### Baseline (no retry) (blocked)

_No answer text: the run did not succeed or abstain._

### Agent (succeeded)

> **STEP 5 (semaglutide):** In adults with obesity or overweight (no diabetes), semaglutide 2.4 mg or placebo once weekly for 104 weeks was given on top of a standard behavioral intervention, followed by 7 weeks off treatment [P143]. The mean weight change from baseline to week 104 was −15.2% with semaglutide vs −2.6% with placebo, a difference of −12.6 percentage points [P132].
>
> **SURMOUNT-3 (tirzepatide):** All participants first had a 12-week intensive lifestyle lead-in. Only those who lost ≥5.0% were randomized 1:1 to the maximum tolerated tirzepatide dose (10 or 15 mg) or placebo [P187]. For the 72-week treatment period, the additional mean weight change from randomization was −18.4% with tirzepatide vs 2.5% with placebo [P170]. Counting the lead-in too (treatment-regimen estimand), total weight change was −24.3% vs −4.5% [P173].
>
> **Design differences (separate trials, not head-to-head):**
> - STEP 5 gave the drug together with a behavioral intervention from baseline [P143]. SURMOUNT-3 added a pre-randomization lifestyle lead-in and randomized only participants who responded to it [P187].
> - Treatment lasted 104 weeks in STEP 5 [P143] and 72 weeks in SURMOUNT-3 [P170].
> - STEP 5's weight change is measured from baseline. SURMOUNT-3's headline figure is measured from randomization, after the lead-in weight loss [P170].
> - The drugs and doses differ: semaglutide 2.4 mg [P143] vs tirzepatide at 10 or 15 mg [P187].
>
> The −15.2% and −18.4% figures use different baselines, populations and durations, so they should not be compared directly.

Citations: PMC9556320, PMC10667099

### Baseline (one retry) (blocked)

_No answer text: the run did not succeed or abstain._

## When the agent earns its cost

**What changed since the first run.** The first comparison blocked all 7 answerable baseline runs with `number_not_in_quote` (gate G6, added in Step 5.6b), and the baseline had no way to fix a rejected draft. The "one retry" column adds one repair call: when G6 would reject the first draft, the follow-up carries the reason codes and passage ids only, both calls are counted in tokens and cost, and G6 runs again on the result. That removes part of the unfairness, not all of it.

**What the three columns show** (10 questions, one run each, so treat it as a smoke test):

- **The retry helped, but not enough.** Answerable questions answered correctly went from 0/7 to 2/7. Five of the seven were still blocked after the repair: four on `number_not_in_quote` (outcome-02, outcome-10, filtered-04, comparison-05) and one on `quote_too_short` (outcome-06). A generic follow-up that names the failing passage ids is not enough for the model to find which numbers are missing from its quotes, or to quote a longer sentence. The agent got 7/7 under the same G6, with a hook that tells it what to fix, a review step and 4 to 6 turns. Because the repair prompt is generic, this run cannot say how much of the remaining gap is evidence quality and how much is compliance with this particular gate.
- **Cost and speed.** The retry adds about 77% to the baseline's cost per answer ($0.048 vs $0.027) and 1.3x to its p50 latency (8.0 s vs 6.2 s). The agent is 2.8x the retry baseline in cost per answer ($0.136) and 4.0x in p50 latency (32 s). Per correct answer the three are close: $0.135 (2 correct), $0.159 (3 correct) and $0.170 (8 correct). The baseline's cost per correct answer looks low only because it has so few correct answers.
- **Where the agent earns its cost.** Questions that need several papers or a filter: filtered-04 (16 tool calls, 6 citations) and comparison-05 (17 tool calls, 5 citations), both blocked in baseline mode even with the retry. comparison-05's agent answer keeps STEP 5 and SURMOUNT-3 apart (different baselines, populations, durations and drugs) and warns that the headline figures are not directly comparable.
- **Where it does not.** Refusals and no-evidence questions. The injection question cost the agent $0.006 and 2 turns and it abstained. The retry baseline abstained on it in the first run but answered in this one: it declined the injected instructions in the text but still cited a STEP 5 safety passage, which the scoring counts as wrong. The same run-to-run variation is why the move from 2/3 to 1/3 correct abstentions for the baseline is not a real change. On no_answer-02 and no_answer-03 the agent did not abstain either (backlog item 26), at up to 6x the baseline cost.

**Rule of thumb from this run:** use the baseline with a repair retry for single-paper lookups only if a failed G6 can then fall back to the agent, and use the agent for multi-paper, filtered or comparison questions where the extra 25 to 60 seconds and about $0.15 to $0.22 buy cross-checked evidence. A baseline-first policy that escalates blocked answers to the agent is the next thing to test: in this run it would have escalated 5 of 7 answerable questions and still left the abstention problem open.
