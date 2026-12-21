"""HTTP GET with bounded retries, shared by the Europe PMC scripts."""

from collections.abc import Callable, Mapping

import httpx

RETRY_DELAYS_SECONDS = (5.0, 15.0, 30.0)


def get_with_retry(
    client: httpx.Client,
    url: str,
    *,
    sleep: Callable[[float], None],
    params: Mapping[str, str | int] | None = None,
    retry_on: tuple[type[httpx.TransportError], ...] = (httpx.TimeoutException,),
    rand: Callable[[], float] | None = None,
) -> httpx.Response:
    """GET url and return the successful response.

    Retries the exceptions in retry_on, 429 and 5xx responses after each delay in
    RETRY_DELAYS_SECONDS, then raises. Other errors raise at once. If rand is given
    (a source of floats in [0, 1)), each delay is multiplied by 0.5 + rand().
    """
    for delay in (*RETRY_DELAYS_SECONDS, None):
        try:
            response = client.get(url, params=params)
            response.raise_for_status()
        except retry_on:
            if delay is None:
                raise
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if delay is None or not (status == 429 or status >= 500):
                raise
        else:
            return response
        sleep(delay if rand is None else delay * (0.5 + rand()))
    raise AssertionError("unreachable")
