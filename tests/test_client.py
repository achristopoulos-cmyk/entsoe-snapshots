from __future__ import annotations

import io
import urllib.error
import urllib.parse
from email.message import Message

import pytest

from entsoe_snapshots.client import Client
from entsoe_snapshots.errors import ApiUnavailable, ConfigError, TokenRejected

from conftest import DUMMY_TOKEN, fixture

PARAMS = {"documentType": "A65", "processType": "A16", "outBiddingZone_Domain": "10YTEST-ZONE---X",
          "periodStart": "202611282300", "periodEnd": "202611292300"}


def http_error(code: int, body: bytes = b"", retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = Message()
    headers["Content-Type"] = "text/xml"
    if retry_after:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://example.invalid/api", code, "error", headers, io.BytesIO(body))


class FakeOpener:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.urls: list[str] = []

    def __call__(self, request, timeout):
        self.urls.append(request.full_url)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class FakeTime:
    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self):
        return self.now


def make(opener, **kw):
    t = FakeTime()
    client = Client(DUMMY_TOKEN, opener=opener, sleep=t.sleep, monotonic=t.monotonic, **kw)
    return client, t


def test_sends_params_and_token_and_returns_body():
    body = fixture("load_v1.xml")
    opener = FakeOpener((200, "text/xml", body))
    client, _ = make(opener)
    response = client.fetch(PARAMS)
    assert response.status == 200 and response.body == body
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(opener.urls[0]).query))
    assert query == dict(PARAMS, securityToken=DUMMY_TOKEN)
    assert opener.urls[0].startswith("https://web-api.tp.entsoe.eu/api?")


def test_refuses_missing_token():
    with pytest.raises(ConfigError, match="ENTSOE_API_TOKEN"):
        Client("  ")


def test_refuses_token_inside_params():
    client, _ = make(FakeOpener())
    with pytest.raises(ConfigError):
        client.fetch(dict(PARAMS, securityToken="x"))


def test_requests_are_spaced_by_min_interval():
    body = fixture("load_v1.xml")
    opener = FakeOpener((200, "text/xml", body), (200, "text/xml", body))
    client, t = make(opener, min_interval=3.0)
    client.fetch(PARAMS)
    t.now += 0.5
    client.fetch(PARAMS)
    assert t.sleeps == [pytest.approx(2.5)]


def test_429_backs_off_honouring_retry_after_then_succeeds():
    body = fixture("load_v1.xml")
    opener = FakeOpener(http_error(429, retry_after="7"), (200, "text/xml", body))
    client, t = make(opener, min_interval=0)
    assert client.fetch(PARAMS).body == body
    assert 7.0 in t.sleeps
    assert len(opener.urls) == 2


def test_5xx_backs_off_exponentially_then_gives_up_with_clear_message():
    opener = FakeOpener(*[http_error(503) for _ in range(4)])
    client, t = make(opener, min_interval=0, max_attempts=4, backoff_base=5)
    with pytest.raises(ApiUnavailable, match="looks down"):
        client.fetch(PARAMS)
    assert [s for s in t.sleeps if s > 0] == [5, 10, 20]


def test_backoff_is_capped():
    opener = FakeOpener(*[http_error(500) for _ in range(6)])
    client, t = make(opener, min_interval=0, max_attempts=6, backoff_base=50, backoff_cap=120)
    with pytest.raises(ApiUnavailable):
        client.fetch(PARAMS)
    assert max(t.sleeps) == 120


def test_401_is_not_retried():
    opener = FakeOpener(http_error(401), http_error(401))
    client, _ = make(opener)
    with pytest.raises(TokenRejected):
        client.fetch(PARAMS)
    assert len(opener.urls) == 1


def test_400_is_returned_not_retried():
    opener = FakeOpener(http_error(400, b"<bad/>"))
    client, _ = make(opener)
    response = client.fetch(PARAMS)
    assert response.status == 400 and response.body == b"<bad/>"
    assert len(opener.urls) == 1


def test_network_failure_message_never_contains_token():
    reason = f"failed for https://web-api.tp.entsoe.eu/api?securityToken={DUMMY_TOKEN}"
    opener = FakeOpener(*[urllib.error.URLError(reason) for _ in range(3)])
    client, _ = make(opener, min_interval=0, max_attempts=3)
    with pytest.raises(ApiUnavailable) as caught:
        client.fetch(PARAMS)
    assert DUMMY_TOKEN not in str(caught.value)
    assert "<token>" in str(caught.value)


def test_offline_guard_blocks_real_connections():
    import urllib.request

    with pytest.raises(AssertionError, match="offline test"):
        urllib.request.urlopen("https://web-api.tp.entsoe.eu/api", timeout=5)


def test_truncated_response_is_retried_then_reported_cleanly():
    import http.client

    opener = FakeOpener(*[http.client.IncompleteRead(b"<Publi") for _ in range(2)])
    client, _ = make(opener, min_interval=0, max_attempts=2)
    with pytest.raises(ApiUnavailable, match="could not reach ENTSO-E"):
        client.fetch(PARAMS)
    assert len(opener.urls) == 2
