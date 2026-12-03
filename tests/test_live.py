"""One smoke test against the real API. It runs only when ENTSOE_API_TOKEN is set."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from entsoe_snapshots import Client, QuerySpec, Recorder, Store

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("ENTSOE_API_TOKEN"), reason="ENTSOE_API_TOKEN is not set"),
]


def test_records_one_load_document_twice_and_keeps_one_copy(tmp_path):
    client = Client(os.environ["ENTSOE_API_TOKEN"], min_interval=2.0)
    yesterday = (datetime.now(timezone.utc) - timedelta(days=2)).date()
    spec = QuerySpec("live-load", {"documentType": "A65", "processType": "A16",
                                   "outBiddingZone_Domain": "10Y1001A1001A82H"}, dates=(yesterday,))
    with Store(tmp_path) as store:
        recorder = Recorder(store, client.fetch, redact=client.redact)
        query = recorder.resolve([spec])[0]
        first = recorder.record_one(query).fetch
        second = recorder.record_one(query).fetch
        assert first.kind == "document", first.message
        assert second.kind == "document"
        assert not second.new_copy
        assert len([p for p in store.objects.rglob("*") if p.is_file()]) == 1
