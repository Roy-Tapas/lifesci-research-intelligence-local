# ui

Gradio page for LifeSci Research Intelligence ([ADR 0017](../../docs/adr/0017-gradio-ui-thin-client.md)). It is a thin client: it only calls the API over HTTP.

Run (the API must be up with `API_LOCAL_IDENTITY=1`):

    uv run ui

Settings: `API_URL` (default `http://127.0.0.1:8000`), `UI_LOCAL_USER`, `UI_HOST`, `UI_PORT` (default 7860).
