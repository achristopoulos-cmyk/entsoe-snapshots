from __future__ import annotations

import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from entsoe_snapshots.client import Response

FIXTURES = Path(__file__).parent / "fixtures"
DUMMY_TOKEN = "00000000-dead-beef-0000-tokenfortests"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture(autouse=True)
def no_network(request, monkeypatch):
    if request.node.get_closest_marker("live"):
        return

    def refuse(*args, **kwargs):
        raise AssertionError("offline test tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


class Clock:
    def __init__(self, start: str = "2026-11-29T06:00:00+00:00") -> None:
        self.now = datetime.fromisoformat(start)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta) -> None:
        self.now = self.now + timedelta(**delta)

    def set(self, text: str) -> None:
        self.now = datetime.fromisoformat(text).astimezone(timezone.utc)


class Script:
    """A fake fetch that answers from a list of responses or exceptions, in order."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.calls: list[dict] = []

    def __call__(self, params):
        self.calls.append(dict(params))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, bytes):
            return Response(200, "text/xml", answer)
        return answer


@pytest.fixture
def clock():
    return Clock()
