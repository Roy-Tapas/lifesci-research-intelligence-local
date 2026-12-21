"""ASGI app: the MCP server over stateless streamable HTTP with JSON responses, behind a
shared-token check. The token is for local use; on Cloud Run, IAM replaces it (ADR 0007)."""

import hmac
import json
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager

import psycopg
import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from retrieval import search
from starlette.applications import Starlette
from starlette.types import ASGIApp, Receive, Scope, Send

from lifesci_mcp.settings import TOKEN_HEADER, Settings, load_settings
from lifesci_mcp.tools import build_server


def token_matches(supplied: str | None, expected: str) -> bool:
    """Constant-time comparison. A missing or empty token never matches."""
    if not supplied or not expected:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


HEALTH_PATH = "/healthz"


async def _send_json(send: Send, status: int, payload: dict[str, str]) -> None:
    body = json.dumps(payload).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class TokenMiddleware:
    """Reject every HTTP request that lacks the right token header, before any MCP handling."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["method"] == "GET" and scope["path"] == HEALTH_PATH:
            await _send_json(
                send, 200, {"status": "ok"}
            )  # liveness only: no data, no database
            return
        supplied = None
        wanted = TOKEN_HEADER.lower().encode("latin-1")
        for name, value in scope["headers"]:
            if name == wanted:
                supplied = value.decode("latin-1")
                break
        if token_matches(supplied, self.token):
            await self.app(scope, receive, send)
            return
        await _send_json(send, 401, {"error": "missing or invalid token"})


LOCAL_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"]


def transport_security(extra_hosts: Sequence[str] = ()) -> TransportSecuritySettings:
    """DNS-rebinding protection stays on: the local hosts plus the names listed in
    MCP_ALLOWED_HOSTS (for example "mcp:8001" inside compose). The token check is separate."""
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[*LOCAL_HOSTS, *extra_hosts],
    )


def create_app(
    token: str,
    connect: Callable[[], AbstractContextManager[psycopg.Connection]],
    embed: search.Embed | None = None,
    allowed_hosts: Sequence[str] = (),
) -> Starlette:
    app = build_server(connect, embed).streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=transport_security(allowed_hosts),
    )
    app.add_middleware(TokenMiddleware, token=token)
    return app


def connector(
    settings: Settings,
) -> Callable[[], AbstractContextManager[psycopg.Connection]]:
    """One short-lived connection per tool call, as the read-only MCP role."""
    url = settings.database_url.get_secret_value()
    return lambda: psycopg.connect(url)


def main() -> None:
    settings = load_settings()
    app = create_app(
        settings.token.get_secret_value(),
        connector(settings),
        allowed_hosts=settings.allowed_hosts,
    )
    uvicorn.run(app, host=settings.host, port=settings.port)
