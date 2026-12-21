# Product brief: LifeSci Research Intelligence

Draft, 14 December 2026. Based on the design blueprint (private). Where this brief and the design blueprint (private) differ on how Claude is called, this brief applies.

Status: proposed design. Nothing has been deployed or measured.

## Problem

Evidence on GLP-1 therapies, obesity and metabolic disease is spread across many publications that differ in study design, population and endpoints. A reader comparing them needs to find the relevant passages, check each claim against its source, keep mechanisms apart from outcomes, see where studies disagree and know what the evidence does not cover.

LifeSci Research Intelligence is a research assistant that answers such questions from a licensed public corpus, with passage-level citations and stated limitations.

It is an independent portfolio project. It also aims to show the full AI engineering lifecycle, from document licensing to a secure, observable, deployed application.

## Target users

| User | Need |
|---|---|
| Pharmacists (primary) | Cited comparisons of therapies, with label content kept distinct from literature |
| Medical affairs staff (primary) | Balanced, non-promotional summaries, with off-label evidence flagged |
| Research analysts (primary) | Filtering by date and study design, disagreements and evidence gaps |
| Invited reviewers and recruiters (secondary) | Ask a question, inspect the citations and judge the engineering |

Access is by invitation only. The application is never public.

## Core use cases

| Question | Expected behaviour | Release |
|---|---|---|
| Compare semaglutide and tirzepatide mechanisms | Find relevant studies, separate mechanisms from outcomes, cite passages | First |
| What cardiovascular outcomes were reported after 2022? | Filter by date and study design; report populations, endpoints and limitations | First |
| Do studies disagree on adverse effects? | Compare evidence without implying causality or cross-trial equivalence | First |
| What evidence is missing? | State uncertainty, corpus coverage and unanswered questions | First |
| What does the drug label say? | Retrieve the authoritative label version and distinguish it from literature | Next (needs DailyMed) |

The first release also covers:

- Follow-up questions within a session, with saved history.
- A source viewer for cited passages.
- Execution status showing stages, tool names, latency and estimated cost, without hidden reasoning or raw traces.
- A clear "insufficient evidence" answer when the corpus does not support a claim.

The corpus starts at 50 licensed full-text papers (CC BY or CC0 first), then grows to 200. Brand and generic names resolve to the same drug.

## Success metrics

All values are initial targets from the design blueprint (private), not measured results.

### Answer quality

| Measure | Target |
|---|---|
| Retrieval Recall@10 (also track MRR and nDCG) | 85% or higher |
| Returned citation IDs that resolve to indexed passages | 100% |
| Groundedness on a curated rubric, with human review of judge disagreements | 90% or higher |
| Evaluation set | 30 to 50 human-reviewed questions, including no-answer and adversarial cases |

A citation that resolves shows that the passage exists, not that it supports the claim. Claim support is what the groundedness review measures.

### Service and safety

| Measure | Target |
|---|---|
| Standard runs completing in under 30 seconds | 95% |
| Availability | 99.5% |
| Runs that do not fail | 98% |
| Unauthorised tool use or cross-session leakage in defined tests | None |
| History and interrupted runs after a restart | History survives; retries are idempotent |

### Cost

| Measure | Target |
|---|---|
| Variable cost per baseline RAG question | Average under $0.10; no single run over $0.20 |
| Variable cost per agentic run with subagents | Average under $0.50; no single run over $1.00 |

These exclude idle infrastructure. They need checking against current Claude, embedding and ranking prices.

### Outcomes

- A recruiter can sign in, ask a research question, see citations and limitations, and inspect a sanitised execution summary.
- A reviewer can reproduce ingestion, evaluate retrieval, trace a request and redeploy from source.

## Out of scope

**Not part of this product**

- Patient-specific recommendations or prescribing decisions.
- Regulatory submissions.
- Promotional content, or recommending off-label use.
- PHI, patient records, proprietary data or confidential employer material.
- Arbitrary web browsing.
- Any claim of GxP, 21 CFR Part 11 or ALCOA+ validation.
- Drug safety intelligence, which is a separate future project.

**Later, not in the first release**

- DailyMed drug labels (next), then ClinicalTrials.gov.
- Therapeutic areas beyond the starting one, added through corpus configuration.
- A LangGraph adapter and comparison with the Claude Agent SDK.

## Constraints and assumptions

### Deployment profile

The build follows the lab-based production profile in section 16 of the design blueprint (private):

- One small, always-on production environment for reviewers, with dev paused when idle.
- High availability, cross-region disaster recovery and staging are built in time-boxed labs, measured, recorded and removed. DR targets (RPO 5 minutes, RTO 1 hour) are verified in the lab and are not a standing property of production.
- Cloud Run, Cloud SQL, IAP behind a load balancer with Cloud Armor, CMEK, VPC Service Controls and signed releases.
- Proposed usage limits: 10 questions per user per day, 100 per day overall and 2,000 input characters, with a kill switch.
- The design blueprint (private) estimates $60 to $100 a month for production and paused dev. Confirm with the pricing calculator, including whether Claude usage is extra.

### Claude is called through the Anthropic API

Claude is not called through Vertex AI or Agent Platform. Locally, the API key is read from `.env`. On Cloud Run, the service uses identity federation or a secret in Secret Manager.

| Area | Effect | Default |
|---|---|---|
| Credentials | A stored API key is a static credential, which the design blueprint (private) aims to avoid | Workload identity federation on Cloud Run; Secret Manager only as a fallback |
| Perimeter | VPC Service Controls do not cover calls to Anthropic, so prompts and retrieved passages leave the perimeter | Accepted limit, because the corpus is public and contains no PHI. Users are told not to enter patient or confidential data |
| US residency | The Google US endpoint does not apply to Claude | Request US-only inference (`inference_geo="us"`) **[Confirm]** support for the chosen model and its price. This covers where inference runs, not every residency requirement |
| Cost control | Claude spend does not appear in Google budgets or billing export | Anthropic Console spend limit of $50 a month with auto-reload off; also track spend in per-run telemetry |
| Regulated use | A Google BAA would not cover Claude | A real regulated deployment would need an agreement with Anthropic |

Embeddings and reranking are assumed to stay on Google's Agent Platform, since the constraint applies to Claude only.

## Decisions

- **Claude spend limit (14 December 2026):** Anthropic Console spend limit of $50 a month, with auto-reload off. This departs from section 16, which avoids hard caps in production. If the limit or the prepaid credit runs out, Claude calls fail and the demo stops answering, which also counts against the availability and failed-run targets. At the average cost targets and the 100-question daily cap, $50 covers about 5 days of baseline RAG questions or 1 day of agentic runs.

## Open decisions and follow-ups

- **Reviewer access:** IAP with invited Google accounts is recommended (ADR 0024 in the design blueprint (private)).
- **ADR:** record the move from Agent Platform to the Anthropic API, and update the design blueprint (private) sections that depend on it.
- **To verify:** identity federation from Cloud Run, including token refresh; US-only inference (`inference_geo`) for the chosen model **[Confirm]**; current prices.
