"""UI settings, read from the environment. The UI knows only the API's URL and who the local user is."""

import os
from collections.abc import Mapping

from pydantic import BaseModel, Field

DEFAULT_API_URL = "http://127.0.0.1:8000"
DEFAULT_LOCAL_USER = "local-dev"


class UiSettings(BaseModel):
    api_url: str = DEFAULT_API_URL
    local_user: str = Field(default=DEFAULT_LOCAL_USER, min_length=1, max_length=255)
    host: str = "127.0.0.1"
    port: int = Field(default=7860, ge=1, le=65535)


def load_ui_settings(env: Mapping[str, str] | None = None) -> UiSettings:
    """Read API_URL, UI_LOCAL_USER (ADR 0005 local identity), UI_HOST, UI_PORT."""
    env = os.environ if env is None else env
    return UiSettings(
        api_url=env.get("API_URL") or DEFAULT_API_URL,
        local_user=(env.get("UI_LOCAL_USER") or "").strip() or DEFAULT_LOCAL_USER,
        host=env.get("UI_HOST") or "127.0.0.1",
        port=int(env.get("UI_PORT") or "7860"),
    )
