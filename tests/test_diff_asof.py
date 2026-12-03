from __future__ import annotations

import io
import zipfile
from datetime import date, datetime, timezone

import pytest

from entsoe_snapshots.config import QuerySpec
from entsoe_snapshots.diff import diff_bodies
from entsoe_snapshots.errors import ConfigError, NothingHeld
from entsoe_snapshots.parse import content_digest, read_points
from entsoe_snapshots.recorder import Recorder
from entsoe_snapshots.store import Store
from entsoe_snapshots.timeutil import parse_instant

from conftest import Script, fixture

SPEC = QuerySpec("test-load", {"documentType": "A65", "processType": "A16",
                               "outBiddingZone_Domain": "10YTEST-ZONE---X"}, dates=(date(2026, 11, 29),))


def test_diff_lists_changed_values_by_timestamp():
    changes = diff_bodies(fixture("load_v1.xml"), fixture("load_v2.xml"))
    assert [(c.at, c.field, c.before, c.after, c.kind) for c in changes] == [
        ("2026-11-29T01:00Z", "quantity", "40250", "40310", "changed"),
        ("2026-11-29T03:00Z", "quantity", "39720", "39900", "changed"),
    ]
    assert "outBiddingZone_Domain.mRID=10YTEST-ZONE---X" in changes[0].series
    assert "resolution=PT60M" in changes[0].series


def test_same_values_with_new_envelope_show_no_change():
    assert diff_bodies(fixture("load_v1.xml"), fixture("load_v1_again.xml")) == []


def test_numbers_compare_by_value_not_text():
    padded = fixture("load_v1.xml").replace(b"<quantity>41000<", b"<quantity>41000.0<")
    assert diff_bodies(fixture("load_v1.xml"), padded) == []


def test_missing_point_is_reported_as_removed_not_filled():
    body = fixture("load_v1.xml")
    start = body.index(b"      <Point>\n        <position>4<")
    end = body.index(b"</Point>\n", start) + len(b"</Point>\n")
    shorter = body[:start] + body[end:]
    changes = diff_bodies(body, shorter)
    assert [(c.at, c.kind, c.before, c.after) for c in changes] == [("2026-11-29T03:00Z", "removed", "39720", None)]


def test_a03_curve_reads_each_value_until_the_next_position():
    points = read_points(fixture("prices_a03.xml"))
    by_time = {k.at: v for k, v in points.items()}
    assert by_time == {"2026-11-29T00:00Z": "50.00", "2026-11-29T01:00Z": "50.00",
                       "2026-11-29T02:00Z": "61.25", "2026-11-29T03:00Z": "61.25"}


def test_acknowledgement_has_no_values():
    assert read_points(fixture("ack_no_data.xml")) == {}


def zipped(*members: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for i, member in enumerate(members):
            archive.writestr(f"doc_{i}.xml", member)
    return buffer.getvalue()


def test_zip_responses_are_read_member_by_member():
    before = zipped(fixture("load_v1.xml"))
    after = zipped(fixture("load_v2.xml").replace(b"2d2d2d2d2d2d4d2d8d2d2d2d2d2d2d03", b"0f0f0f0f0f0f4f0f8f0f0f0f0f0f0f01"))
    changes = diff_bodies(before, after)
    assert len(changes) == 2 and all(c.series.startswith("document=0f0f") for c in changes)
    again = zipped(fixture("load_v1.xml").replace(b"2026-11-29T06:00:01Z", b"2026-11-29T09:09:09Z"))
    assert content_digest(again) == content_digest(before)


def recorded(tmp_path, clock):
    store = Store(tmp_path)
    recorder = Recorder(store, Script(fixture("load_v1.xml"), fixture("load_v2.xml")), clock)
    query = recorder.resolve([SPEC])[0]
    first = recorder.record_one(query).fetch
    clock.set("2026-11-30T06:00:00+00:00")
    second = recorder.record_one(query).fetch
    return store, query, first, second


def test_as_of_returns_the_copy_held_at_that_instant(tmp_path, clock):
    store, query, first, second = recorded(tmp_path, clock)
    assert store.as_of(query.key, parse_instant("2026-11-29T06:00:00Z")).id == first.id
    assert store.as_of(query.key, parse_instant("2026-11-30T05:59:59Z")).id == first.id
    assert store.as_of(query.key, parse_instant("2026-11-30T07:00:00+01:00")).id == second.id
    assert store.read(store.as_of(query.key, parse_instant("2027-01-01T00:00:00Z"))) == fixture("load_v2.xml")


def test_as_of_before_the_archive_began_refuses(tmp_path, clock):
    store, query, _, _ = recorded(tmp_path, clock)
    with pytest.raises(NothingHeld, match="first copy in this archive was fetched at 2026-11-29T06:00:00"):
        store.as_of(query.key, parse_instant("2026-11-29T05:59:59Z"))


def test_instant_without_offset_is_refused():
    with pytest.raises(ConfigError, match="no UTC offset"):
        parse_instant("2026-11-29T06:00:00")


def test_as_of_for_unknown_query_refuses(tmp_path):
    with pytest.raises(NothingHeld, match="no copy"):
        Store(tmp_path).as_of('{"documentType":"A65"}', datetime(2026, 11, 29, tzinfo=timezone.utc))
