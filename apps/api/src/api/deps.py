"""The ports the API runs on, bundled. Routes and gates see these Protocols, never an adapter."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from core.ports import (
    AgentOrchestrator,
    AuditLog,
    EvidenceRepository,
    QuotaRepository,
    RunEventRepository,
    RunRepository,
    Screener,
    SessionRepository,
    UserRepository,
)

from api.settings import Settings


@dataclass
class Deps:
    settings: Settings
    users: UserRepository
    sessions: SessionRepository
    quota: QuotaRepository
    runs: RunRepository
    run_events: RunEventRepository
    evidence: EvidenceRepository
    audit: AuditLog
    screener: Screener
    orchestrator: AgentOrchestrator
    ready: Callable[[], Awaitable[bool]]
