"""Tests for ingestion.retry. All HTTP is mocked."""

import httpx
import pytest
from ingestion.retry import get_with_retry

Outcome = int | type[httpx.TransportError]


def client_for(outcomes: list[Outcome], calls: list[int]) -> httpx.Client:
    """A client that returns each status, or raises each exception type, in turn."""
    remaining = iter(outcomes)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        outcome = next(remaining)
        if isinstance(outcome, int):
            return httpx.Response(outcome, text="body")
        raise outcome("simulated", request=request)

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "failure", [429, 500, 503, httpx.ReadTimeout, httpx.ConnectTimeout]
)
def test_retries_timeouts_429_and_5xx(failure: Outcome) -> None:
    calls: list[int] = []
    pauses: list[float] = []
    client = client_for([failure, failure, 200], calls)
    response = get_with_retry(client, "https://example.test", sleep=pauses.append)
    assert response.text == "body"
    assert len(calls) == 3
    assert pauses == [5.0, 15.0]


@pytest.mark.parametrize(
    ("rand", "expected"), [(0.0, [2.5, 7.5, 15.0]), (0.75, [6.25, 18.75, 37.5])]
)
def test_jitter_scales_each_delay(rand: float, expected: list[float]) -> None:
    pauses: list[float] = []
    client = client_for([503, 503, 503, 200], [])
    get_with_retry(
        client, "https://example.test", sleep=pauses.append, rand=lambda: rand
    )
    assert pauses == pytest.approx(expected)


@pytest.mark.parametrize(
    ("failure", "error"),
    [(503, httpx.HTTPStatusError), (httpx.ReadTimeout, httpx.ReadTimeout)],
)
def test_gives_up_after_three_retries(failure: Outcome, error: type[Exception]) -> None:
    calls: list[int] = []
    client = client_for([failure] * 4, calls)
    with pytest.raises(error):
        get_with_retry(client, "https://example.test", sleep=lambda _: None)
    assert len(calls) == 4


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (400, httpx.HTTPStatusError),
        (404, httpx.HTTPStatusError),
        (httpx.ConnectError, httpx.ConnectError),
        (httpx.RemoteProtocolError, httpx.RemoteProtocolError),
    ],
)
def test_does_not_retry_anything_else_by_default(
    failure: Outcome, error: type[Exception]
) -> None:
    calls: list[int] = []
    pauses: list[float] = []
    with pytest.raises(error):
        get_with_retry(
            client_for([failure], calls), "https://example.test", sleep=pauses.append
        )
    assert len(calls) == 1
    assert pauses == []


def test_retry_on_can_be_widened() -> None:
    calls: list[int] = []
    client = client_for([httpx.RemoteProtocolError, 200], calls)
    get_with_retry(
        client,
        "https://example.test",
        sleep=lambda _: None,
        retry_on=(httpx.RemoteProtocolError,),
    )
    assert len(calls) == 2
