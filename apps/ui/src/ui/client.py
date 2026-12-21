"""The UI's only door to the system: the API over HTTP. No database, model or business logic here."""

import uuid
from collections.abc import AsyncIterator
from typing import Literal

import httpx
from core.contracts import (
    CreateSessionResponse,
    MessageAccepted,
    MessageRequest,
    RunEvent,
)
from pydantic import BaseModel, ValidationError

from ui.settings import UiSettings
from ui.sse import iter_events

SUB_HEADER = "X-Local-User-Sub"
EMAIL_HEADER = "X-Local-User-Email"

FailureKind = Literal[
    "quota",
    "kill_switch",
    "screening_unavailable",
    "validation",
    "conflict",
    "unauthenticated",
    "not_found",
    "network",
    "other",
]

_CODES: dict[str, FailureKind] = {
    "quota_exceeded": "quota",
    "kill_switch": "kill_switch",
    "screening_unavailable": "screening_unavailable",
    "validation_error": "validation",
    "idempotency_conflict": "conflict",
    "unauthenticated": "unauthenticated",
    "not_found": "not_found",
}
_STATUS: dict[int, FailureKind] = {
    401: "unauthenticated",
    404: "not_found",
    409: "conflict",
    422: "validation",
    503: "screening_unavailable",
}


class ApiFailure(Exception):
    def __init__(self, kind: FailureKind, status: int | None = None) -> None:
        super().__init__(kind)
        self.kind: FailureKind = kind
        self.status = status


def failure_from_response(response: httpx.Response) -> ApiFailure:
    """Map an error response to a failure, by the API's `detail.code`, else by status."""
    code: object = None
    try:
        body = response.json()
        detail = body.get("detail") if isinstance(body, dict) else None
        code = detail.get("code") if isinstance(detail, dict) else None
    except ValueError:
        pass
    if isinstance(code, str) and code in _CODES:
        return ApiFailure(_CODES[code], response.status_code)
    return ApiFailure(_STATUS.get(response.status_code, "other"), response.status_code)


class ApiClient:
    def __init__(
        self, settings: UiSettings, http: httpx.AsyncClient | None = None
    ) -> None:
        self._headers = {
            SUB_HEADER: settings.local_user,
            EMAIL_HEADER: f"{settings.local_user}@local.invalid",
        }
        self._http = http or httpx.AsyncClient(
            base_url=settings.api_url, timeout=httpx.Timeout(None, connect=5)
        )

    async def create_session(self) -> uuid.UUID:
        response = await self._send("POST", "/v1/sessions")
        return self._parse(CreateSessionResponse, response).session_id

    async def post_message(
        self, session_id: uuid.UUID, content: str, mode: Literal["baseline", "agentic"]
    ) -> MessageAccepted:
        """Submit a question with a fresh idempotency key."""
        try:
            body = MessageRequest(
                content=content, mode=mode, idempotency_key=uuid.uuid4().hex
            )
        except ValidationError:
            raise ApiFailure("validation") from None
        response = await self._send(
            "POST", f"/v1/sessions/{session_id}/messages", json=body.model_dump()
        )
        return self._parse(MessageAccepted, response)

    async def stream_events(self, run_id: uuid.UUID) -> AsyncIterator[RunEvent]:
        try:
            async with self._http.stream(
                "GET", f"/v1/runs/{run_id}/events", headers=self._headers
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise failure_from_response(response)
                async for event in iter_events(response.aiter_text()):
                    yield event
        except httpx.HTTPError:
            raise ApiFailure("network") from None

    async def _send(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        try:
            response = await self._http.request(
                method,
                path,
                headers=self._headers,
                **kwargs,  # type: ignore[arg-type]
            )
        except httpx.HTTPError:
            raise ApiFailure("network") from None
        if response.status_code >= 400:
            raise failure_from_response(response)
        return response

    @staticmethod
    def _parse[T: BaseModel](model: type[T], response: httpx.Response) -> T:
        try:
            return model.model_validate_json(response.content)
        except ValidationError:
            raise ApiFailure("other", response.status_code) from None
