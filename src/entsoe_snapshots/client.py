from __future__ import annotations

import http.client
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable, Mapping

from . import __version__
from .config import TOKEN_PARAM
from .errors import ApiUnavailable, ConfigError, TokenRejected

API_URL = "https://web-api.tp.entsoe.eu/api"


@dataclass(frozen=True)
class Response:
    status: int
    content_type: str
    body: bytes


Opener = Callable[[urllib.request.Request, float], "tuple[int, str, bytes]"]


def _default_opener(request: urllib.request.Request, timeout: float) -> tuple[int, str, bytes]:
    with urllib.request.urlopen(request, timeout=timeout) as answer:
        return answer.status, answer.headers.get("Content-Type", ""), answer.read()


class Client:
    """Fetches one ENTSO-E API response at a time, slowly.

    Requests start at least `min_interval` seconds apart. A 429 or 5xx answer,
    or a network failure, is retried with exponential backoff (honouring
    Retry-After) up to `max_attempts` times, then ApiUnavailable is raised.
    A 401 raises TokenRejected at once. Any other answer is returned as it
    came, including 4xx, for the caller to judge.
    """

    def __init__(
        self,
        token: str,
        *,
        base_url: str = API_URL,
        min_interval: float = 2.0,
        max_attempts: int = 5,
        backoff_base: float = 5.0,
        backoff_cap: float = 120.0,
        timeout: float = 60.0,
        opener: Opener | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        token = (token or "").strip()
        if not token:
            raise ConfigError(
                "no ENTSO-E API token. Set ENTSOE_API_TOKEN or pass --token-file. "
                "ENTSO-E issues tokens to registered Transparency Platform users."
            )
        self._token = token
        self.base_url = base_url
        self.min_interval = min_interval
        self.max_attempts = max(1, max_attempts)
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self.timeout = timeout
        self._open = opener or _default_opener
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_start: float | None = None

    def redact(self, text: str) -> str:
        for form in {self._token, urllib.parse.quote(self._token, safe=""), urllib.parse.quote_plus(self._token)}:
            text = text.replace(form, "<token>")
        return text

    def _throttle(self) -> None:
        if self._last_start is not None:
            wait = self.min_interval - (self._monotonic() - self._last_start)
            if wait > 0:
                self._sleep(wait)
        self._last_start = self._monotonic()

    def _backoff(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(self.backoff_cap, max(0.0, float(retry_after)))
            except ValueError:
                pass
        return min(self.backoff_cap, self.backoff_base * (2 ** (attempt - 1)))

    def fetch(self, params: Mapping[str, str]) -> Response:
        if TOKEN_PARAM in params:
            raise ConfigError("securityToken belongs to the client, not to the query parameters")
        query = urllib.parse.urlencode(list(params.items()) + [(TOKEN_PARAM, self._token)])
        request = urllib.request.Request(
            f"{self.base_url}?{query}",
            headers={"User-Agent": f"entsoe-snapshots/{__version__}"},
        )
        last_problem = ""
        for attempt in range(1, self.max_attempts + 1):
            self._throttle()
            retry_after = None
            try:
                status, content_type, body = self._open(request, self.timeout)
            except urllib.error.HTTPError as exc:
                status = exc.code
                headers = exc.headers
                content_type = headers.get("Content-Type", "") if headers else ""
                retry_after = headers.get("Retry-After") if headers else None
                try:
                    body = exc.read() or b""
                except Exception:
                    body = b""
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                reason = getattr(exc, "reason", exc)
                last_problem = self.redact(f"could not reach ENTSO-E ({reason})")
                if attempt < self.max_attempts:
                    self._sleep(self._backoff(attempt, None))
                    continue
                raise ApiUnavailable(
                    f"{last_problem} after {self.max_attempts} attempts. Nothing was stored "
                    "for this query; run record again later."
                ) from None
            if status == 401:
                raise TokenRejected(
                    "ENTSO-E refused the API token (HTTP 401). Check ENTSOE_API_TOKEN, "
                    "and that the token is still active on your Transparency Platform account."
                )
            if status == 429 or status >= 500:
                last_problem = f"HTTP {status}"
                if attempt < self.max_attempts:
                    self._sleep(self._backoff(attempt, retry_after))
                    continue
                kind = "is rate limiting this token" if status == 429 else "looks down"
                raise ApiUnavailable(
                    f"ENTSO-E {kind}: it answered {last_problem} on {self.max_attempts} attempts "
                    "in a row. Nothing was stored for this query; run record again later."
                )
            return Response(status, content_type or "", body)
        raise ApiUnavailable(last_problem or "no answer from ENTSO-E")
