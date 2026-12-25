"""Checks on the container files (ADR 0018). Plain text checks: no Docker, no YAML library."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "deploy" / "docker"
SERVICES = ("api", "ui", "agent", "mcp", "ingestion")
ADC_SERVICES = {"api", "agent", "mcp", "ingestion"}


def dockerfile(name: str) -> str:
    return (DOCKER / f"{name}.Dockerfile").read_text(encoding="utf-8")


def compose_services() -> dict[str, str]:
    """The text of each top-level service in compose.yaml."""
    text = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    body = text.split("\nservices:\n", 1)[1].split("\nvolumes:\n", 1)[0]
    parts = re.split(r"\n  (?=[a-z]+:\n)", "\n" + body)
    return {p.split(":", 1)[0].strip(): p for p in parts if p.strip()}


def test_every_service_has_a_two_stage_uv_dockerfile() -> None:
    for name in SERVICES:
        text = dockerfile(name)
        assert "FROM python:3.12-slim AS runtime" in text, name
        assert re.search(r"uv sync --frozen --no-dev --package \S+", text), name
        assert "ghcr.io/astral-sh/uv:" in text, name


def test_images_run_as_a_non_root_user() -> None:
    for name in SERVICES:
        text = dockerfile(name)
        assert "USER app" in text and text.index("USER app") > text.index(
            "AS runtime"
        ), name


def test_images_hold_no_credentials_and_no_test_identity() -> None:
    for name in SERVICES:
        text = dockerfile(name).lower()
        for forbidden in (
            "api_local_identity",
            "adc.json",
            "credentials",
            "api_key",
            "copy .env",
        ):
            assert forbidden not in text, (name, forbidden)


def test_ports_come_from_the_port_variable() -> None:
    for name in ("api", "ui", "agent", "mcp"):
        text = dockerfile(name)
        assert re.search(r"PORT_VAR=\w+_PORT", text) and "PORT=" in text, name
        assert re.search(r"\w+_HOST=0\.0\.0\.0", text), name
    entry = (DOCKER / "entrypoint.sh").read_text(encoding="utf-8")
    assert '"${PORT_VAR}=${PORT:-}"' in entry and "exec" in entry
    assert "\r" not in entry


def test_dockerignore_keeps_secrets_and_bulk_out_of_the_context() -> None:
    lines = set((ROOT / ".dockerignore").read_text(encoding="utf-8").split())
    for wanted in (
        ".env",
        ".venv",
        "data/raw",
        ".git",
        "**/__pycache__",
        ".mypy_cache",
    ):
        assert wanted in lines, wanted
    assert "*credentials*.json" in lines


def test_compose_mounts_adc_read_only_only_where_allowed() -> None:
    services = compose_services()
    for name, text in services.items():
        # agent and api reuse the mount and environment that mcp defines (YAML anchors from the x-adc-* blocks)
        has_adc = "/gcloud/adc.json" in text or "*adc_volume" in text
        assert has_adc == (name in ADC_SERVICES), name
        if has_adc:
            assert "GOOGLE_APPLICATION_CREDENTIALS" in text or "*adc_env" in text, name
    head = (
        (ROOT / "compose.yaml").read_text(encoding="utf-8").split("\nservices:\n", 1)[0]
    )
    assert "read_only: true" in head and "/gcloud/adc.json" in head  # the shared mount
    assert "read_only: true" in services["ingestion"]
    assert "MCP_ALLOWED_HOSTS: mcp:8001" in services["mcp"]
    assert "db" not in ADC_SERVICES and "ui" not in ADC_SERVICES


def test_test_identity_is_set_only_for_the_api_in_compose() -> None:
    services = compose_services()
    holders = [n for n, t in services.items() if "API_LOCAL_IDENTITY" in t]
    assert holders == ["api"]


def test_compose_wires_services_by_name_with_health_ordering() -> None:
    s = compose_services()
    assert "http://mcp:8001/mcp" in s["agent"] and "http://agent:8002" in s["api"]
    assert "@db:5432/" in s["api"] and "http://api:8000" in s["ui"]
    for service, needs in {
        "mcp": "db",
        "agent": "mcp",
        "api": "agent",
        "ui": "api",
    }.items():
        assert f"{needs}: {{ condition: service_healthy }}" in s[service], service
        assert "healthcheck:" in s[service], service
    assert 'profiles: ["ingest"]' in s["ingestion"]


def test_only_the_ui_and_api_are_published_and_only_on_localhost() -> None:
    ports = re.findall(
        r'- "([^"]+:\d+:\d+)"', (ROOT / "compose.yaml").read_text(encoding="utf-8")
    )
    assert sorted(p for p in ports if p.startswith("127.0.0.1:")) == sorted(ports)
    published = {p.split(":")[1] for p in ports}
    assert published == {"5432", "8000", "7860"}


def test_gitattributes_keeps_container_files_lf() -> None:
    text = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    for rule in ("*.sh text eol=lf", "*.Dockerfile text eol=lf"):
        assert rule in text


def test_raised_local_quotas_are_set_in_compose_for_the_api_only() -> None:
    services = compose_services()
    holders = [n for n, t in services.items() if "API_USER_DAILY_LIMIT" in t]
    assert holders == ["api"]
    assert 'API_USER_DAILY_LIMIT: "50"' in services["api"]
    assert 'API_GLOBAL_DAILY_LIMIT: "200"' in services["api"]
    for name in SERVICES:  # never baked into an image
        assert "DAILY_LIMIT" not in dockerfile(name)


# Variables each service may receive (ADR 0018). Anything else, including a whole env_file, fails.
ALLOWED_ENV: dict[str, set[str]] = {
    "mcp": {
        "DB_HOST",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "PORT",
        "MCP_ALLOWED_HOSTS",
        "MCP_DATABASE_URL",
        "MCP_TOKEN",
        "GCP_PROJECT_ID",
        "EMBED_MODEL",
        "EMBED_DIM",
    },
    "agent": {
        "DB_HOST",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "PORT",
        "MCP_URL",
        "ANTHROPIC_API_KEY",
        "MCP_TOKEN",
        "DATABASE_URL",  # the read-only lifesci_mcp role, for baseline mode
        "CLAUDE_MODEL",
        "GCP_PROJECT_ID",
        "EMBED_MODEL",
        "EMBED_DIM",
    },
    "api": {
        "DB_HOST",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "PORT",
        "DATABASE_URL",
        "AGENT_URL",
        "API_LOCAL_IDENTITY",
        "API_USER_DAILY_LIMIT",
        "API_GLOBAL_DAILY_LIMIT",
    },
    "ui": {"PORT", "API_URL", "UI_LOCAL_USER"},
}
FORBIDDEN_ENV: dict[str, set[str]] = {
    "mcp": {"DATABASE_URL", "POSTGRES_PASSWORD", "ANTHROPIC_API_KEY", "CLAUDE_MODEL"},
    "agent": {"POSTGRES_PASSWORD", "MCP_DATABASE_URL"},
    "api": {
        "MCP_DATABASE_URL",
        "MCP_TOKEN",
        "POSTGRES_PASSWORD",
        "ANTHROPIC_API_KEY",
        "CLAUDE_MODEL",
    },
    "ui": {
        "DATABASE_URL",
        "MCP_DATABASE_URL",
        "MCP_TOKEN",
        "ANTHROPIC_API_KEY",
        "CLAUDE_MODEL",
    },
}


def service_env_names(name: str) -> set[str]:
    """Names set under `environment:`, plus those the shared adc_env block adds."""
    text = compose_services()[name]
    block = text.split("    environment:\n", 1)[1].split("\n    volumes:", 1)[0]
    block = re.split(r"\n    (?:ports|depends_on|healthcheck):", block)[0]
    names = set(re.findall(r"^      ([A-Z][A-Z0-9_]*):", block, flags=re.MULTILINE))
    if "<<: *adc_env" in block:
        head = (
            (ROOT / "compose.yaml")
            .read_text(encoding="utf-8")
            .split("\nservices:\n", 1)[0]
        )
        shared = head.split("x-adc-env: &adc_env\n", 1)[1].split("\nx-adc-volume", 1)[0]
        names |= set(re.findall(r"^  ([A-Z][A-Z0-9_]*):", shared, flags=re.MULTILINE))
    return names


def test_services_get_only_their_allowed_variables_and_no_env_file() -> None:
    for name, allowed in ALLOWED_ENV.items():
        text = re.sub(
            r"(?m)^\s*#.*$", "", compose_services()[name]
        )  # comments may name it
        assert "env_file" not in text, name
        names = service_env_names(name)
        assert names <= allowed, (name, sorted(names - allowed))
        assert not names & FORBIDDEN_ENV[name], name


def test_agent_database_url_is_the_read_only_mcp_url() -> None:
    text = compose_services()["agent"]
    match = re.search(r"^      DATABASE_URL: \"([^\"]*)\"", text, flags=re.MULTILINE)
    assert match is not None
    assert match.group(1).startswith("${MCP_DATABASE_URL:?")
    assert "POSTGRES_PASSWORD" not in re.sub(r"#.*", "", text)  # comments may name it


def test_required_secrets_fail_clearly_when_missing() -> None:
    services = compose_services()
    required = {
        "mcp": ("MCP_DATABASE_URL", "MCP_TOKEN", "GCP_PROJECT_ID"),
        "agent": (
            "ANTHROPIC_API_KEY",
            "MCP_TOKEN",
            "MCP_DATABASE_URL",
            "GCP_PROJECT_ID",
        ),
        "api": ("POSTGRES_PASSWORD",),
    }
    for name, keys in required.items():
        for key in keys:
            assert f"${{{key}:?" in services[name], (name, key)


def test_agent_model_setting_never_passes_an_empty_value() -> None:
    """CLAUDE_MODEL unset in .env must give the code's own default, not an empty string."""
    text = compose_services()["agent"]
    match = re.search(
        r'^      CLAUDE_MODEL: "\$\{CLAUDE_MODEL:-([^}]+)\}"', text, re.MULTILINE
    )
    assert match is not None, "CLAUDE_MODEL needs a non-empty default"
    source = (ROOT / "services/agent/src/lifesci_agent/baseline.py").read_text(
        encoding="utf-8"
    )
    default = re.search(r'^DEFAULT_MODEL = "([^"]+)"', source, re.MULTILINE)
    assert default is not None
    assert match.group(1) == default.group(1)
