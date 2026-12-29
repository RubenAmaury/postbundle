"""What every network's adapter does with an HTTP request and its answer."""

import logging
import re
from typing import Any

import httpx2

from postbundle.ports import PublishError, TransientError

TRANSIENT_STATUSES = (429, 500, 502, 503, 504)

# At INFO it logs every URL, and an upload's URL is as good as a key to it.
logging.getLogger("httpx2").setLevel(logging.WARNING)


class Refused(PublishError):
    """The network answered no. Trying the same again would not help."""

    def __init__(self, message: str, status: int, reason: str) -> None:
        super().__init__(message)
        self.status, self.reason = status, reason


def send(http: httpx2.Client, method: str, url: str, **options: Any) -> httpx2.Response:
    try:
        response = http.request(method, url, **options)
    except httpx2.HTTPError as error:
        host = httpx2.URL(url).host
        raise TransientError(f"no answer from {host} ({type(error).__name__})") from error
    if response.status_code in TRANSIENT_STATUSES:
        raise TransientError(
            f"{response.url.host} answered {response.status_code}", retry_after_seconds(response)
        )
    return response


def is_the_networks(url: str, api_url: str, domain: str) -> bool:
    """Whether a URL that came in an answer is HTTPS on the network's `domain` ('.example.com').

    With an API that is not on that domain (a test's fake server), only the API's own address is.
    """
    try:
        target, api = httpx2.URL(url), httpx2.URL(api_url)
    except httpx2.InvalidURL:
        return False
    if (target.scheme, target.netloc) == (api.scheme, api.netloc):
        return True
    return (
        api.host.endswith(domain)
        and target.scheme == "https"
        and target.port is None
        and target.host.endswith(domain)
    )


def json_of(response: httpx2.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def retry_after_seconds(response: httpx2.Response) -> float:
    value = response.headers.get("Retry-After", "")
    return float(value) if re.fullmatch(r"\d{1,6}", value) else 0
