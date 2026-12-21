"""Gate G1: who is asking.

Phase 5 has only the local test identity of ADR 0005 (IAP JWT verification comes in Phase 6):
the headers X-Local-User-Sub and X-Local-User-Email, honoured only when API_LOCAL_IDENTITY=1.
The user is the sub. The email is for display and audit only and never identifies anyone. The
x-goog-authenticated-user-* headers and any user ID in the body or query are ignored.
"""

from fastapi import Request
from pydantic import BaseModel, Field

from api.deps import Deps
from api.errors import unauthenticated

SUB_HEADER = "X-Local-User-Sub"
EMAIL_HEADER = "X-Local-User-Email"
MAX_SUB = 255


class AuthenticatedUser(BaseModel):
    user_id: str = Field(min_length=1)  # the verified `sub`
    email: str


def local_identity(sub: str | None, email: str | None) -> AuthenticatedUser | None:
    """Return the user for the headers, or None if they do not name one."""
    sub = (sub or "").strip()
    if not sub or len(sub) > MAX_SUB:
        return None
    return AuthenticatedUser(
        user_id=sub, email=(email or "").strip() or f"{sub}@local.invalid"
    )


async def get_user(request: Request) -> AuthenticatedUser:
    """FastAPI dependency for every /v1 route. Runs before any parameter or body validation."""
    deps: Deps = request.app.state.deps
    user = None
    if deps.settings.local_identity:
        user = local_identity(
            request.headers.get(SUB_HEADER), request.headers.get(EMAIL_HEADER)
        )
    if user is None:
        await deps.audit.record("authentication_failed")
        raise unauthenticated()
    await deps.users.upsert(user.user_id, user.email)
    return user
