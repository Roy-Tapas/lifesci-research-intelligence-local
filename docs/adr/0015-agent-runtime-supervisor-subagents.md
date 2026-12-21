# 0015: Agent runtime on the Claude Agent SDK with a supervisor, two subagents and code-enforced limits

## Status

Accepted

## Date

2026-12-20

## Context

[ADR 0001](0001-claude-agent-sdk-vs-langgraph.md) chose the Claude Agent SDK. Step 5.3 builds the runtime in `services/agent`: a supervisor that delegates to a research and a review subagent, with the retrieval tools coming from the MCP server ([ADR 0014](0014-mcp-readonly-role-and-transport.md)). Claude is called through the Anthropic API ([ADR 0004](0004-claude-provider-vertex-vs-anthropic-api.md)). Controls must live in code, not prompts, and retrieved text is untrusted.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **SDK with `tools=[]`, `setting_sources=[]`, `permission_mode="dontAsk"`, explicit allow-list** | Nothing runs that we did not list; no host files or settings are read | The SDK discovers no filesystem skills in this mode |
| Default SDK tools and settings | Skills and built-in tools work | Bash, file and web tools reachable by a prompt-injected model |
| Skill as a discovered `.claude/skills` file | Native Skill tool | Needs `setting_sources` or the `skills` option, which loads settings |
| **Skill text appended to the supervisor system prompt** | Deterministic, works with settings off | Always in context (it is short) |

## Decision

1. Options: `tools=[]`, `setting_sources=[]`, `permission_mode="dontAsk"`, `allowed_tools` = five `mcp__kb__*` tools plus the subagent tool (`Agent`, or `Task` in older CLIs), `max_turns` and `max_budget_usd` from `AGENT_MAX_TURNS` (8) and `AGENT_MAX_BUDGET_USD` (0.50). The API key is passed explicitly in `options.env`.
2. Subagents: `research` (search, metadata, section, related) and `review` (validate_citation, get_article_section), with the prompts from `lifesci_agent.prompts`.
3. Hooks, in trusted code: `PreToolUse` denies any tool not on the list, `top_k` over 20 and queries over 500 characters; `PostToolUse` on `mcp__kb__*` records every returned passage id as a `RetrievedEvent`.
4. The Skill is loaded with `load_skill` and appended to the supervisor prompt.
5. Output is a `DraftResult` through `output_format` (passage id plus exact quote; no model-built citation fields), parsed with Pydantic. A draft that does not validate becomes an `error` event. The `result` event carries `final: false`: gates G6 and G7 have not run, so a draft is never shown as final.
6. `POST /runs` streams NDJSON: `progress` (tool names, subagent start/stop, no draft text), `retrieved`, then `result` (draft, cost, turns, usage) or `error`.

## Consequences

### Positive

- A prompt-injected model cannot reach Bash, files or the web, and cannot exceed the limits.
- The retrieved-id record comes from the hook, not from the model, so G6 can compare citations with it.

### Negative

- The Skill is not a separately loaded Skill: it costs its tokens on every run.
- The API streams the draft text in the `result` event; the caller must treat it as internal until G6/G7.

### Risks

- **`tools=[]` may also hide the subagent tool.** Checked in the live run; fallback is `tools=["Agent"]`.
- **SDK message shapes change between versions.** Parsing is tolerant and covered by tests; the SDK version is pinned in `uv.lock`.

## Step 5.3b: enforced flow (research, review, final)

Live diagnosis of outcome-01 showed the supervisor launched research as a background task and wrote a final abstention before the subagent returned, so review never ran. Decision: subagents are defined with `background=False`; PreToolUse hooks (`check_flow`) deny background subagent calls, a review call before research, a third review call, and any `StructuredOutput` (abstentions included) when research retrieved passages and no review has completed. An abstention with no research (out-of-scope request) or zero retrieved passages is still allowed. The prompt only describes this order. `max_turns` stays 8: live runs used 2 to 4 turns.

## Evidence (fill in later)

Two live runs (outcome-01, adversarial-01) are recorded in the Step 5.3 report. No quality claim yet.

## Revisit when

- G6/G7 are wired in and the draft can be released.
- The SDK offers skill loading that works with `setting_sources=[]`.
