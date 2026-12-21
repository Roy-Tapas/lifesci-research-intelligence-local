"""API errors. Every error body is {"detail": {"code": ...}}: no message text, no input echoed."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class ApiError(Exception):
    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


def unauthenticated() -> ApiError:
    return ApiError(401, "unauthenticated")


def not_found() -> ApiError:
    return ApiError(404, "not_found")


def kill_switch() -> ApiError:
    return ApiError(429, "kill_switch")


def quota_exceeded() -> ApiError:
    return ApiError(429, "quota_exceeded")


def validation_error() -> ApiError:
    return ApiError(422, "validation_error")


def idempotency_conflict() -> ApiError:
    return ApiError(409, "idempotency_conflict")


def screening_unavailable() -> ApiError:
    return ApiError(503, "screening_unavailable")


async def handle_api_error(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return JSONResponse(
        status_code=exc.status_code, content={"detail": {"code": exc.code}}
    )


def install(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, handle_api_error)
