from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from entsoe_snapshots.config import load_config, parse_config
from entsoe_snapshots.errors import ConfigError

BASE = {"name": "load", "params": {"documentType": "A65", "processType": "A16",
                                   "outBiddingZone_Domain": "10YTEST-ZONE---X"}}


def config(**query):
    return {"queries": [dict(BASE, **query)]}


def test_relative_days_resolve_to_absolute_utc_windows():
    spec = parse_config(config(days=[-1, 0, 1])).queries[0]
    resolved = spec.resolve(datetime(2026, 11, 30, 19, 0, tzinfo=timezone.utc))
    assert [(q.delivery_day, q.as_dict()["periodStart"], q.as_dict()["periodEnd"]) for q in resolved] == [
        ("2026-11-29", "202611290000", "202611300000"),
        ("2026-11-30", "202611300000", "202612010000"),
        ("2026-12-01", "202612010000", "202612020000"),
    ]


def test_same_day_resolved_twice_has_the_same_key():
    spec = parse_config(config(days=[0])).queries[0]
    morning = spec.resolve(datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc))[0]
    evening = parse_config(config(dates=["2026-11-30"])).queries[0].resolve(
        datetime(2026, 12, 5, tzinfo=timezone.utc))[0]
    assert morning.key == evening.key


def test_delivery_day_follows_the_clock_change_in_brussels():
    pytest.importorskip("zoneinfo")
    try:
        spec = parse_config(config(dates=["2026-10-25", "2026-03-29"], timezone="Europe/Brussels")).queries[0]
    except ConfigError:
        pytest.skip("no time zone data on this machine; install the tz extra")
    long_day, short_day = spec.resolve(datetime(2026, 11, 30, tzinfo=timezone.utc))
    assert (long_day.as_dict()["periodStart"], long_day.as_dict()["periodEnd"]) == ("202610242200", "202610252300")
    assert (short_day.as_dict()["periodStart"], short_day.as_dict()["periodEnd"]) == ("202603282300", "202603292200")


def test_fixed_period_is_kept_as_given():
    spec = parse_config(config(params=dict(BASE["params"], periodStart="202611282300",
                                           periodEnd="202611292300"))).queries[0]
    [query] = spec.resolve(datetime(2026, 11, 30, tzinfo=timezone.utc))
    assert query.delivery_day is None and query.as_dict()["periodStart"] == "202611282300"


@pytest.mark.parametrize("bad, message", [
    (config(days=[0], params=dict(BASE["params"], securityToken="abc")), "ENTSOE_API_TOKEN"),
    (config(), "needs days"),
    (config(days=[0], params={"processType": "A16"}), "documentType"),
    (config(days=[0], dates=["2026-11-30"], params=dict(BASE["params"], periodStart="202611282300",
                                                       periodEnd="202611292300")), "both"),
    (config(days=["today"]), "whole numbers"),
    (config(days=[0], name="bad name"), "name"),
    (config(days=[0], timezone="Mars/Olympus"), "not available"),
    ({"queries": [dict(BASE, days=[0]), dict(BASE, days=[1])]}, "unique"),
    (dict(config(days=[0]), min_interval_seconds=0.1), "at least 1"),
    (dict(config(days=[0]), extra=True), "unknown top-level"),
])
def test_bad_query_files_are_refused_with_a_reason(bad, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(bad)


def test_load_config_reports_json_errors(tmp_path):
    path = tmp_path / "q.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid JSON"):
        load_config(path)
    path.write_text(json.dumps(config(days=[0])), encoding="utf-8")
    assert load_config(path).queries[0].name == "load"


def test_example_query_file_is_valid():
    from pathlib import Path
    example = Path(__file__).parent.parent / "examples" / "queries.json"
    try:
        loaded = load_config(example)
    except ConfigError as exc:
        if "not available" in str(exc):
            pytest.skip("no time zone data on this machine; install the tz extra")
        raise
    assert loaded.queries
