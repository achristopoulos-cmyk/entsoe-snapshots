from __future__ import annotations

import hashlib
import sqlite3
from datetime import date

import pytest

from entsoe_snapshots.client import Response
from entsoe_snapshots.config import QuerySpec, ResolvedQuery
from entsoe_snapshots.errors import ApiUnavailable, NothingHeld
from entsoe_snapshots.parse import content_digest
from entsoe_snapshots.recorder import Recorder
from entsoe_snapshots.store import Store
from entsoe_snapshots.timeutil import parse_instant

from conftest import DUMMY_TOKEN, Script, fixture

LOAD = QuerySpec("test-load", {"documentType": "A65", "processType": "A16",
                               "outBiddingZone_Domain": "10YTEST-ZONE---X"},
                 dates=(date(2026, 11, 29),))


def one_query() -> ResolvedQuery:
    from datetime import datetime, timezone
    return LOAD.resolve(datetime(2026, 11, 29, tzinfo=timezone.utc))[0]


def object_files(store: Store) -> list:
    return sorted(p for p in store.objects.rglob("*") if p.is_file())


def test_first_fetch_stores_raw_bytes_with_time_query_and_sha(tmp_path, clock):
    body = fixture("load_v1.xml")
    store = Store(tmp_path)
    outcome = Recorder(store, Script(body), clock).record_one(one_query())
    f = outcome.fetch
    assert f.kind == "document" and f.new_copy
    assert f.fetched_at == "2026-11-29T06:00:00.000000Z"
    assert f.received_sha256 == hashlib.sha256(body).hexdigest() == f.object_sha256
    assert f.query == {"documentType": "A65", "processType": "A16", "outBiddingZone_Domain": "10YTEST-ZONE---X",
                       "periodStart": "202611290000", "periodEnd": "202611300000"}
    assert f.delivery_day == "2026-11-29"
    files = object_files(store)
    assert len(files) == 1 and files[0].read_bytes() == body
    assert files[0].name == f"{f.object_sha256}.xml"


def test_identical_answer_adds_index_row_but_no_second_copy(tmp_path, clock):
    store = Store(tmp_path)
    recorder = Recorder(store, Script(fixture("load_v1.xml"), fixture("load_v1_again.xml")), clock)
    first = recorder.record_one(one_query()).fetch
    clock.advance(hours=1)
    second = recorder.record_one(one_query()).fetch
    assert fixture("load_v1.xml") != fixture("load_v1_again.xml")
    assert not second.new_copy
    assert second.object_sha256 == first.object_sha256
    assert second.received_sha256 != first.received_sha256
    assert len(object_files(store)) == 1
    assert len(store.fetches(one_query().key)) == 2


def test_changed_answer_gets_its_own_copy(tmp_path, clock):
    store = Store(tmp_path)
    recorder = Recorder(store, Script(fixture("load_v1.xml"), fixture("load_v2.xml")), clock)
    recorder.record_one(one_query())
    clock.advance(days=1)
    second = recorder.record_one(one_query()).fetch
    assert second.new_copy
    assert len(object_files(store)) == 2


def test_dedupe_compares_with_the_last_copy_only(tmp_path, clock):
    store = Store(tmp_path)
    script = Script(fixture("load_v1.xml"), fixture("load_v2.xml"), fixture("load_v1_again.xml"))
    recorder = Recorder(store, script, clock)
    for _ in range(3):
        recorder.record_one(one_query())
        clock.advance(hours=1)
    rows = store.fetches(one_query().key)
    assert [r.new_copy for r in rows] == [True, True, True]


def test_no_data_acknowledgement_is_kept_and_flagged(tmp_path, clock):
    store = Store(tmp_path)
    outcome = Recorder(store, Script(fixture("ack_no_data.xml")), clock).record_one(one_query())
    assert outcome.fetch.kind == "acknowledgement"
    assert "No matching data" in outcome.fetch.message
    assert store.read(outcome.fetch) == fixture("ack_no_data.xml")


def test_refused_query_is_indexed_as_error_without_a_copy(tmp_path, clock):
    store = Store(tmp_path)
    answer = Response(400, "text/html", b"<html>Bad request</html>")
    outcome = Recorder(store, Script(answer), clock).record_one(one_query())
    assert outcome.failed and outcome.fetch.http_status == 400
    assert outcome.fetch.object_sha256 is None
    assert object_files(store) == []


def test_api_down_stops_the_run_and_fills_nothing(tmp_path, clock):
    store = Store(tmp_path)
    spec = QuerySpec("test-load", LOAD.params, dates=(date(2026, 11, 28), date(2026, 11, 29), date(2026, 11, 30)))
    recorder = Recorder(store, Script(fixture("load_v1.xml"), ApiUnavailable("ENTSO-E looks down")), clock)
    queries = recorder.resolve([spec])
    outcomes = recorder.record(queries)
    assert [o.note.split(":")[0] for o in outcomes] == ["new copy", "ENTSO-E looks down", "not attempted"]
    assert outcomes[1].fetch.kind == "error" and outcomes[2].fetch is None
    assert len(object_files(store)) == 1
    with pytest.raises(NothingHeld):
        store.as_of(queries[1].key, parse_instant("2026-11-30T00:00:00Z"))


def test_gap_is_not_bridged_by_an_earlier_copy(tmp_path, clock):
    store = Store(tmp_path)
    recorder = Recorder(store, Script(fixture("load_v1.xml"), ApiUnavailable("down"), fixture("load_v2.xml")), clock)
    first = recorder.record_one(one_query()).fetch
    clock.advance(hours=1)
    failed = recorder.record_one(one_query()).fetch
    clock.advance(hours=1)
    third = recorder.record_one(one_query()).fetch
    assert failed.kind == "error" and failed.object_sha256 is None
    assert store.as_of(one_query().key, parse_instant("2026-11-29T07:30:00Z")).id == first.id
    assert store.as_of(one_query().key, parse_instant("2026-11-29T08:00:00Z")).id == third.id


def test_token_never_reaches_index_or_files(tmp_path, clock):
    store = Store(tmp_path)
    message = f"could not reach https://x/api?securityToken={DUMMY_TOKEN}"
    recorder = Recorder(store, Script(fixture("load_v1.xml"), ApiUnavailable(message)), clock,
                        redact=lambda text: text.replace(DUMMY_TOKEN, "<token>"))
    recorder.record_one(one_query())
    recorder.record_one(one_query())
    store.close()
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert DUMMY_TOKEN.encode() not in path.read_bytes(), path
    rows = sqlite3.connect(tmp_path / "index.sqlite").execute("SELECT * FROM fetches").fetchall()
    assert all(DUMMY_TOKEN not in str(row) for row in rows)


def test_content_digest_ignores_only_the_per_request_envelope():
    assert content_digest(fixture("load_v1.xml")) == content_digest(fixture("load_v1_again.xml"))
    assert content_digest(fixture("load_v1.xml")) != content_digest(fixture("load_v2.xml"))
    changed_revision = fixture("load_v1.xml").replace(b"<revisionNumber>1<", b"<revisionNumber>2<")
    assert content_digest(changed_revision) != content_digest(fixture("load_v1.xml"))


def test_copy_that_no_longer_matches_its_hash_is_refused(tmp_path, clock):
    store = Store(tmp_path)
    f = Recorder(store, Script(fixture("load_v1.xml")), clock).record_one(one_query()).fetch
    store.object_path(f).write_bytes(b"tampered")
    with pytest.raises(NothingHeld, match="no longer matches"):
        store.read(f)


def two_series(first: str, second: str, mrids=("1", "2"), value_b16: str = "120") -> bytes:
    series = {
        "B10": f"<TimeSeries><mRID>{{m}}</mRID><MktPSRType><psrType>B10</psrType></MktPSRType>"
               "<curveType>A01</curveType><Period><timeInterval><start>2026-11-29T00:00Z</start>"
               "<end>2026-11-29T01:00Z</end></timeInterval><resolution>PT60M</resolution>"
               "<Point><position>1</position><quantity>310</quantity></Point></Period></TimeSeries>",
        "B16": f"<TimeSeries><mRID>{{m}}</mRID><MktPSRType><psrType>B16</psrType></MktPSRType>"
               "<curveType>A01</curveType><Period><timeInterval><start>2026-11-29T00:00Z</start>"
               "<end>2026-11-29T01:00Z</end></timeInterval><resolution>PT60M</resolution>"
               f"<Point><position>1</position><quantity>{value_b16}</quantity></Point></Period></TimeSeries>",
    }
    body = series[first].format(m=mrids[0]) + series[second].format(m=mrids[1])
    return ("<GL_MarketDocument xmlns=\"urn:test\"><mRID>abc</mRID>"
            f"<createdDateTime>2026-11-29T06:00:00Z</createdDateTime>{body}</GL_MarketDocument>").encode()


def test_content_digest_ignores_series_order_and_numbering():
    assert content_digest(two_series("B10", "B16")) == content_digest(two_series("B16", "B10"))
    assert content_digest(two_series("B10", "B16")) == content_digest(two_series("B16", "B10", mrids=("2", "1")))
    assert content_digest(two_series("B10", "B16")) != content_digest(two_series("B16", "B10", value_b16="121"))


def test_repeated_acknowledgements_share_one_copy(tmp_path, clock):
    later = fixture("ack_no_data.xml").replace(b"2026-11-29T06:00:01Z", b"2026-11-29T07:15:42Z")
    assert later != fixture("ack_no_data.xml")
    store = Store(tmp_path)
    recorder = Recorder(store, Script(fixture("ack_no_data.xml"), later), clock)
    recorder.record_one(one_query())
    clock.advance(hours=1)
    second = recorder.record_one(one_query()).fetch
    assert second.kind == "acknowledgement" and not second.new_copy
    assert len(object_files(store)) == 1


def test_zip_members_compare_as_a_set():
    import io
    import zipfile

    def zipped(*members):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for i, member in enumerate(members):
                archive.writestr(f"doc_{i}.xml", member)
        return buffer.getvalue()

    a, b = fixture("load_v1.xml"), fixture("load_v2.xml")
    assert content_digest(zipped(a, b)) == content_digest(zipped(b, a))
    assert content_digest(zipped(a, b)) != content_digest(zipped(a, fixture("load_v1_again.xml")))
