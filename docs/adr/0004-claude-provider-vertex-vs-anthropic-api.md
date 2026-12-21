# 0004: Call Claude through the Anthropic API, not Vertex AI

## Status

Accepted. Supersedes the provider choice in the design blueprint (private).

## Date

2026-12-14 (decision taken 2026-12-13)

## Context

The design blueprint (private) (sections 3, 5, 11 and 16) chose Claude Sonnet on Vertex AI, now called Agent Platform, for Google Cloud identity, billing, residency and perimeter control.

The original open question was which endpoint to use: **global, or US regional at 1.1 times the price**. For Sonnet 5.5 the US option is in fact the `us` multi-region endpoint, at a 10% premium; regional endpoints serve only Sonnet 4.6 and earlier ([Anthropic's Google Cloud guide](https://platform.claude.com/docs/en/build-with-claude/claude-models-on-google-cloud/google-managed), checked 2026-12-14).

### What happened

We enabled Claude Sonnet 5.5 in Model Garden (Standard use cases) and planned to use the global endpoint, which the model supports. Both quota requests on 2026-12-13 were denied:

| Request | Project | Requested | Company details | Result |
|---|---|---|---|---|
| 1 | `lifesci-dev26` | 10 RPM, 50k input TPM, 10k output TPM | Enablement form had placeholders, a likely factor | Denied |
| 2 | `your-gcp-project-id` (new) | 5 RPM, 20k input TPM, 4k output TPM | Real details (Independent) | Denied |

No specific reason was given **[Confirm]**. Automatic denial of requests from zero quota is widely reported on Google's developer forum (December 2026) **[Confirm]**. We have not established why ours were denied.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **Vertex AI, global endpoint** | Google identity and billing; standard price | No quota; inference location not restricted |
| **Vertex AI, US endpoint** | As above, plus US routing | 10% premium; depends on the same quota approval |
| **Keep requesting Vertex quota** | Keeps the design in the design blueprint (private) | No known date or reason; blocks the build |
| **Anthropic API directly** | Available now; US-only inference selectable | Separate credentials and billing; traffic leaves the Google perimeter |

## Decision

Call Claude through the **Anthropic API**, using `claude-sonnet-5-5`. A test call succeeded on 2026-12-13. Embeddings and reranking stay on Agent Platform, since the problem affects Claude only.

## Consequences

### Positive

- The build is no longer blocked by Google quota approval.
- US-only inference is supported for Sonnet 5.5 with `inference_geo="us"`, at 1.1 times the standard token price ([data residency](https://platform.claude.com/docs/en/manage-claude/data-residency), checked 2026-12-14). This settles the brief's open item on support and price.

### Negative

- **VPC Service Controls:** they do not cover calls to Anthropic, so prompts and retrieved passages leave the perimeter. Accepted because the corpus is public and holds no PHI. Users are told not to enter patient or confidential data.
- **Residency:** `inference_geo` covers where inference runs, not every residency requirement. Data at rest follows the workspace geo, where `us` is currently the only value. Application code must send `inference_geo="us"`, since the default is global.
- **Billing:** Claude spend does not appear in Google budgets or billing export. Controls are an Anthropic Console spend limit of $50 a month with auto-reload off, plus per-run cost telemetry.
- **Availability:** if the limit or prepaid credit runs out, the demo stops answering, which counts against the availability and failed-run targets. At the average cost targets and 100 questions a day, $50 covers about 5 days of baseline RAG or 1 day of agentic runs.
- **Credentials:** local development reads `ANTHROPIC_API_KEY` from `.env`, a static key that must stay out of Git and logs. On Cloud Run the default is workload identity federation, with a key in Secret Manager only as a fallback.
- **Regulated use:** a Google BAA would not cover Claude. A real regulated deployment would need an agreement with Anthropic.

### Risks

- **Federation untested.** [Federation from Google Cloud](https://platform.claude.com/docs/en/manage-claude/wif-providers/gcp) is documented, including Cloud Run and a Python token provider, but we have not run it. Its use by the Agent SDK is **[Confirm]** ([ADR 0001](0001-claude-agent-sdk-vs-langgraph.md)).
- **Anthropic data handling.** Retention and terms for prompts on our account are **[Confirm]**.
- **Cost targets.** The 1.1x premium must be included when checking the per-run targets.
- **Lock-in to one route.** Mitigation: keep client construction in one place so that the provider can be changed by configuration and a small adapter.

## Design blueprint (private) sections this supersedes

Where they describe Claude on Agent Platform: the decisions table on page 1, sections 2, 3, 5 (VPC Service Controls), 11 (data leakage and regulated deployment), 14 (kickoff prompt) and 16. The [product brief](../product-brief.md) already takes precedence.

## Evidence (fill in later)

- 2026-12-13: test call to the Anthropic API succeeded.
- `usage.inference_geo` reporting `us` on application requests.
- Federated authentication from Cloud Run, including token refresh.
- Measured cost per run against Console spend.
- Behaviour when the spend limit is reached.
- Copies of the two quota denials.

## Revisit when

- Google grants usable Claude quota.
- Real use requires Claude inside VPC Service Controls, a Google BAA or Google billing.
- Confidential or patient data comes into scope; this needs a new security review first.
- Federation cannot be made to work and a static key is not acceptable.
- Price, limits or US-only inference support change materially.
- We want to assess **Claude Models on Google Cloud (Anthropic managed)**, a separate offering that uses Google Cloud credentials. It was not evaluated for this decision; its quota, billing and perimeter behaviour are **[Confirm]**.
