"""Shared API contracts. See docs/api.md for the endpoints that use them.

String length limits count Unicode code points.
"""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    model_validator,
)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    ABSTAINED = "abstained"


class CreateSessionResponse(Contract):
    session_id: UUID
    created_at: AwareDatetime


class MessageRequest(Contract):
    content: str = Field(min_length=1, max_length=2000)
    mode: Literal["baseline", "agentic"] = "agentic"
    idempotency_key: str = Field(min_length=8, max_length=64)


class MessageAccepted(Contract):
    run_id: UUID
    status: RunStatus


class Run(Contract):
    run_id: UUID
    session_id: UUID
    idempotency_key: str = Field(min_length=8, max_length=64)
    mode: Literal["baseline", "agentic"]
    status: RunStatus = RunStatus.QUEUED
    screened: bool = False  # True once gate G5 has given a verdict
    attempts: int = Field(default=0, ge=0)  # times the run has been claimed
    tokens: int = Field(default=0, ge=0)
    est_cost_usd: Decimal = Field(default=Decimal(0), ge=0)
    created_at: AwareDatetime
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None


class Claim(Contract):
    """The right to execute a run, until the lease expires."""

    run: Run
    lease_token: UUID
    question: str = Field(min_length=1, max_length=2000)


class Citation(Contract):
    document_id: str
    passage_id: int = Field(gt=0)
    source_url: HttpUrl
    section: str
    quote: str = Field(max_length=500)


class CitablePassage(Contract):
    """A passage as stored, used by gate G6 to check and build citations."""

    passage_id: int = Field(gt=0)
    document_id: str
    section: str
    source_url: HttpUrl
    text: str = Field(max_length=4000)


class ResearchResult(Contract):
    """What a user may see of a run. Built by the API, never by the agent."""

    run_id: UUID
    status: RunStatus
    answer: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_content_matches_status(self) -> Self:
        if self.status is RunStatus.SUCCEEDED:
            if not self.answer or not self.citations:
                raise ValueError("a succeeded result needs an answer and at least one citation")
        elif self.status is RunStatus.ABSTAINED:
            if not self.answer or self.citations or self.limitations:
                raise ValueError("an abstained result has an answer and nothing else")
        elif self.answer is not None or self.citations or self.limitations:
            raise ValueError(f"a {self.status} result cannot carry content")
        return self


class SessionMessage(Contract):
    """A stored message. An assistant message carries the result that was released."""

    role: Literal["user", "assistant"]
    content: str
    created_at: AwareDatetime
    result: ResearchResult | None = None

    @model_validator(mode="after")
    def check_result_matches_role(self) -> Self:
        if (self.role == "assistant") != (self.result is not None):
            raise ValueError("an assistant message, and only an assistant message, has a result")
        return self


class LoadedSession(Contract):
    session_id: UUID
    user_id: str = Field(min_length=1)  # verified IAP `sub`
    created_at: AwareDatetime
    summary: str | None = None
    messages: list[SessionMessage] = Field(default_factory=list)


class SessionResponse(Contract):
    """Response of GET /v1/sessions/{id}."""

    session_id: UUID
    created_at: AwareDatetime
    messages: list[SessionMessage]


class AgentMessage(Contract):
    role: Literal["user", "assistant"]
    content: str


class AgentContext(Contract):
    """Conversation history that may be given to the agent runtime.

    Deliberately a different type from LoadedSession, which holds every message.
    """

    summary: str | None = None
    messages: list[AgentMessage] = Field(default_factory=list)


class RunLimits(Contract):
    """Ceilings for one run, set by the API from configuration."""

    max_cost_usd: Decimal = Field(gt=0)
    max_tokens: int = Field(gt=0)
    max_turns: int = Field(gt=0)
    timeout_seconds: int = Field(gt=0)


class Stage(StrEnum):
    PLANNING = "planning"
    SEARCHING = "searching"
    READING = "reading"
    REVIEWING = "reviewing"
    DRAFTING = "drafting"


class ToolName(StrEnum):
    SEARCH_LITERATURE = "search_literature"
    GET_ARTICLE_METADATA = "get_article_metadata"
    GET_ARTICLE_SECTION = "get_article_section"
    GET_RELATED_ARTICLES = "get_related_articles"
    VALIDATE_CITATION = "validate_citation"


class RunEvent(Contract):
    """An event streamed to the user. Only the API constructs these.

    Progress events carry enum values and numbers only, because they are sent
    before gate G7. Model-written text appears only in the final result.
    """

    run_id: UUID
    seq: int = Field(ge=0)
    type: Literal["stage", "tool", "warning", "final", "error"]
    stage: Stage | None = None
    tool: ToolName | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    est_cost_usd: Decimal | None = Field(default=None, ge=0)
    result: ResearchResult | None = None

    @model_validator(mode="after")
    def check_result_only_on_final(self) -> Self:
        if (self.type == "final") != (self.result is not None):
            raise ValueError("a final event, and only a final event, carries a result")
        return self


# Events from the agent runtime to the API. Internal and untrusted: they are
# never forwarded to the user. None carries a run_id or a status; the API knows
# which run it called, and decides the outcome.


class StageEvent(Contract):
    kind: Literal["stage"] = "stage"
    stage: Stage


class ToolEvent(Contract):
    kind: Literal["tool"] = "tool"
    tool: ToolName
    latency_ms: int = Field(ge=0)


class RetrievedEvent(Contract):
    """Passage IDs returned by a tool. Created by the tool-call handler only."""

    kind: Literal["retrieved"] = "retrieved"
    passage_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1)


class UsageEvent(Contract):
    """Tokens and cost of one model or retrieval call. An increment, not a total."""

    kind: Literal["usage"] = "usage"
    tokens: int = Field(ge=0)
    est_cost_usd: Decimal = Field(ge=0)


class DraftCitation(Contract):
    """A citation as the model proposes it: an ID and the words it relies on."""

    passage_id: int = Field(gt=0)
    quote: str = Field(min_length=1, max_length=500)


class DraftResult(Contract):
    """The model's proposed answer. Nothing in it has passed G6 or G7."""

    kind: Literal["draft"] = "draft"
    answer: str
    citations: list[DraftCitation] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


AgentEvent = Annotated[
    StageEvent | ToolEvent | RetrievedEvent | UsageEvent | DraftResult,
    Field(discriminator="kind"),
]
