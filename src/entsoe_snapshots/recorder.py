from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Iterable, Mapping

from .client import Response
from .config import QuerySpec, ResolvedQuery
from .errors import ApiUnavailable
from .parse import acknowledgement_text, content_digest, is_acknowledgement
from .store import Fetch, Store
from .timeutil import utc_now

Fetcher = Callable[[Mapping[str, str]], Response]


@dataclass(frozen=True)
class Outcome:
    query: ResolvedQuery
    fetch: Fetch | None
    note: str

    @property
    def failed(self) -> bool:
        return self.fetch is None or self.fetch.kind == "error"


class Recorder:
    """Runs each query once and indexes what came back. It never invents or carries a value forward."""

    def __init__(self, store: Store, fetch: Fetcher, clock: Callable[[], datetime] = utc_now,
                 redact: Callable[[str], str] = lambda text: text) -> None:
        self.store = store
        self._fetch = fetch
        self._clock = clock
        self._redact = redact

    def resolve(self, specs: Iterable[QuerySpec]) -> list[ResolvedQuery]:
        now = self._clock()
        resolved: list[ResolvedQuery] = []
        for spec in specs:
            resolved.extend(spec.resolve(now))
        return resolved

    def record_one(self, query: ResolvedQuery) -> Outcome:
        params = query.as_dict()
        common = dict(query_key=query.key, query=params, name=query.name, delivery_day=query.delivery_day)
        try:
            response = self._fetch(params)
        except ApiUnavailable as exc:
            message = self._redact(str(exc))
            fetch = self.store.add_error(fetched_at=self._clock(), message=message, **common)
            return Outcome(query, fetch, message)
        fetched_at = self._clock()
        body = response.body
        if is_acknowledgement(body):
            reason = acknowledgement_text(body)
            fetch = self.store.add_response(
                fetched_at=fetched_at, kind="acknowledgement", http_status=response.status,
                content_type=response.content_type, body=body, content_sha256=content_digest(body),
                message=reason or None, **common,
            )
            return Outcome(query, fetch, f"no data: {reason}" if reason else "no data")
        if response.status != 200:
            snippet = body[:300].decode("utf-8", "replace").strip()
            message = self._redact(f"HTTP {response.status}: {snippet}" if snippet else f"HTTP {response.status}")
            fetch = self.store.add_error(
                fetched_at=fetched_at, message=message, http_status=response.status,
                content_type=response.content_type, **common,
            )
            return Outcome(query, fetch, message)
        fetch = self.store.add_response(
            fetched_at=fetched_at, kind="document", http_status=response.status,
            content_type=response.content_type, body=body, content_sha256=content_digest(body), **common,
        )
        note = "new copy" if fetch.new_copy else "same as the last copy, index row only"
        return Outcome(query, fetch, note)

    def record(self, queries: Iterable[ResolvedQuery],
               on_outcome: Callable[[Outcome], None] | None = None) -> list[Outcome]:
        """Fetch each query in turn. If ENTSO-E is down, stop: the rest are left for the next run."""
        outcomes: list[Outcome] = []
        pending = list(queries)
        for index, query in enumerate(pending):
            outcome = self.record_one(query)
            outcomes.append(outcome)
            if on_outcome:
                on_outcome(outcome)
            if outcome.fetch is not None and outcome.fetch.kind == "error" and outcome.fetch.http_status is None:
                for skipped in pending[index + 1:]:
                    left = Outcome(skipped, None, "not attempted: ENTSO-E was unavailable earlier in this run")
                    outcomes.append(left)
                    if on_outcome:
                        on_outcome(left)
                break
        return outcomes
