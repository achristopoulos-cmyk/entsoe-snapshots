# entsoe-snapshots

Record what the ENTSO-E Transparency Platform API returned, when it returned it, so you can later see what a series showed on the day.

ENTSO-E publishes many of its series and then changes them. Actual load can be revised as metering comes in, generation figures get corrected, late submissions are backfilled into hours that were empty, and the old values are overwritten. The API serves the current state of a past day. Ask it in March what it showed for a day in November and you get March's answer.

If you backtest a model, explain a forecast miss, or check a report against the numbers that were on screen at the time, you need the earlier answer. This tool keeps it: it calls the API on a schedule you choose, stores each response byte for byte with the time it was fetched, and lets you ask what was held at any instant and which values changed between two fetches.

## What it cannot do

An archive started today holds nothing from before today. The values a series showed last month, before it was revised or backfilled, are gone unless someone recorded them at the time. No tool and no one else can fill that in, and this one never tries: a missed run stays a gap in the index.

Voltstack ([voltstack.energy](https://voltstack.energy)) has kept ENTSO-E day-ahead prices, imbalance prices and cross-border flows as it first read them since 23 September 2026, and outage messages since 14 July 2026.

## Install

```sh
pip install entsoe-snapshots
```

Python 3.10 or later. The core uses only the standard library. On Windows, add the `tz` extra if your query file names a time zone such as `Europe/Brussels`, because Windows ships without time zone data:

```sh
pip install "entsoe-snapshots[tz]"
```

## Your own token

You need your own ENTSO-E API token. ENTSO-E issues them to registered Transparency Platform users who ask for API access. This package ships no token and talks to no server other than ENTSO-E's API.

Set it in the environment:

```sh
export ENTSOE_API_TOKEN=...        # PowerShell: $env:ENTSOE_API_TOKEN = "..."
```

or keep it in a file and pass `--token-file path/to/token`. The query file refuses a `securityToken` parameter, so the token stays out of files you might share. It is never written to the archive, the index or an error message.

## The query file

A JSON file listing what to record. Each query is a set of ENTSO-E API parameters plus the delivery days to fetch, given as offsets from today or as fixed dates. `examples/queries.json`:

```json
{
  "store": "entsoe-archive",
  "min_interval_seconds": 2,
  "queries": [
    {
      "name": "de-lu-day-ahead",
      "timezone": "Europe/Brussels",
      "days": [-1, 0, 1],
      "params": {
        "documentType": "A44",
        "in_Domain": "10Y1001A1001A82H",
        "out_Domain": "10Y1001A1001A82H",
        "contract_MarketAgreement.type": "A01"
      }
    },
    {
      "name": "de-lu-actual-load",
      "timezone": "Europe/Brussels",
      "days": [-2, -1, 0],
      "params": {
        "documentType": "A65",
        "processType": "A16",
        "outBiddingZone_Domain": "10Y1001A1001A82H"
      }
    }
  ]
}
```

- `params` are passed to the API as written. The parameter names and codes are ENTSO-E's; see their API guide.
- `days` are offsets from today in `timezone` (default `UTC`). Each becomes one request covering that local day, so a day in `Europe/Brussels` is 23 or 25 hours long on the clock-change days.
- `dates` lists fixed delivery days instead, as `YYYY-MM-DD`.
- Or give `periodStart` and `periodEnd` yourself in `params` (`yyyyMMddHHmm`, UTC) for one fixed window.
- `store` is the archive folder, relative to the query file. `--store` overrides it.

A query is identified by its resolved parameters, so "yesterday" recorded today and "today" recorded yesterday are the same request and share one history.

## Commands

### record

```sh
entsoe-snapshots record --config queries.json
```

Fetches each request once and prints one line per request. Run it from cron or Task Scheduler as often as you want snapshots; every run adds a row per request to the index.

- **New copy**: the response differs from the last one held for that request, so it is written to the archive.
- **Same as the last copy**: the values have not changed. An index row records the fetch time and points at the copy already held; no second copy is written.
- **Empty**: ENTSO-E answered with an acknowledgement document saying it has no data (it does this for days not yet published and for queries it cannot match). The acknowledgement is kept and flagged, since "nothing was there at 06:00" is part of the record.
- **Failed**: the request was refused, or the API was down. The failure is indexed with its reason and nothing is stored.

Exit codes: 0 when every request was answered, 2 when any failed or was skipped, 3 when ENTSO-E refused the token, 1 for a bad query file or argument.

A note on "the same". Two answers carrying identical values never match byte for byte. ENTSO-E stamps every answer with a fresh document `mRID` and `createdDateTime` (an acknowledgement also with a fresh `received_MarketDocument.createdDateTime`), and it can list the same time series in a different order from one request to the next, numbered in that order. The comparison drops those fields and each series' own `mRID`, sorts the series, and compares the rest in canonical XML form. In a zipped answer, such as outage messages, each document keeps its own `mRID`, since there it names the document, and the documents are compared as a set. Each index row still carries the SHA-256 of the exact bytes received.

### diff

```sh
entsoe-snapshots diff --query de-lu-actual-load --day 2026-11-29
```

Shows which values changed between two fetches of one request, with both fetch times. By default it compares the first copy held with the latest; `--from` and `--to` take a fetch id or an instant. The output below comes from this package's test fixtures, whose values are made up:

```text
query   test-load 2026-11-29
before  fetch 1 at 2026-11-29T06:00:00.000000Z  sha256 5c90153ab071
after   fetch 3 at 2026-11-30T06:00:00.000000Z  sha256 952bb8d7acd4
2 changed, 0 added, 0 removed

businessType=A04 objectAggregation=A01 outBiddingZone_Domain.mRID=10YTEST-ZONE---X quantity_Measure_Unit.name=MAW curveType=A01 resolution=PT60M
  2026-11-29T01:00Z  quantity  40250 -> 40310
  2026-11-29T03:00Z  quantity  39720 -> 39900
```

Values are compared as numbers, so `45.1` and `45.10` are the same. A point present in one fetch and missing from the other is shown as added or removed, never filled in. On curve type A03 a stated value holds until the next stated position, which is how ENTSO-E defines that curve type. `--json` prints the same as JSON.

### as-of

```sh
entsoe-snapshots as-of 2026-11-30T09:00:00Z --query de-lu-actual-load --day 2026-11-29 --out held.xml
```

Writes the response exactly as it was held at that instant: the newest copy fetched at or before it. The instant needs `Z` or a UTC offset. Ask for an instant before the first fetch and it says so and returns nothing, because the archive cannot know what came before it.

### list

```sh
entsoe-snapshots list --query de-lu-actual-load
```

Shows every fetch: id, time, request, and whether it wrote a new copy, matched the last one, came back empty or failed. `--json` gives the full rows, including each query key.

## Being polite to the API

Requests start at least two seconds apart by default (`min_interval_seconds`, never below one). A 429 or 5xx answer, or a network failure, is retried with exponential backoff from five seconds, capped at two minutes, honouring `Retry-After`, up to five attempts. If the API is still down after that, the run stops, says so plainly, indexes the failure and leaves the remaining requests for the next run. A 401 stops at once. The tool fetches only what the query file lists and makes one request per query per run.

It does not page through results. ENTSO-E caps some document types, outages among them, at a number of documents per request; if you need more, add queries with an `offset` parameter.

## The archive

```text
entsoe-archive/
  index.sqlite
  objects/5c/5c90153ab071....xml
```

Each distinct response is stored once under its SHA-256, as received, as `.xml` or `.zip`. `index.sqlite` has one row per fetch in the `fetches` table: the request's name, delivery day and parameters (without the token), the fetch time in UTC, the HTTP status, the kind (`document`, `acknowledgement` or `error`), the SHA-256 of the bytes received, the comparison hash, the copy it points at, and any message. A copy whose bytes no longer match its SHA-256 is refused on read.

## Use it from Python

```python
from entsoe_snapshots import Client, Recorder, Store, load_config, diff_bodies

config = load_config("queries.json")
client = Client(token, min_interval=config.min_interval_seconds)
with Store("entsoe-archive") as store:
    recorder = Recorder(store, client.fetch, redact=client.redact)
    recorder.record(recorder.resolve(config.queries))
```

`Store.as_of(key, instant)`, `Store.fetches(...)`, `Store.read(fetch)` and `diff_bodies(before, after)` give you the same answers as the commands. Parsing the XML into tables is left to you; nothing here needs pandas.

## ENTSO-E's terms

What you fetch and store is ENTSO-E Transparency Platform data, and ENTSO-E's terms of use apply to how you store, use and share it. They require crediting the Transparency Platform as the source, and some data is subject to rights held by the TSOs and others who submit it. Read the [ENTSO-E Transparency Platform legal terms and conditions](https://transparencyplatform.zendesk.com/hc/en-us/articles/40921911218961-Legal-Terms-and-Conditions), including the list of data available for re-use, before you share anything you record. This package keeps copies for you; it gives you no rights to the data.

This project is not affiliated with, endorsed by or sponsored by ENTSO-E.

## Development

```sh
pip install -e ".[test,tz]"
pytest
```

The tests run offline against hand-written fixtures in `tests/fixtures/` whose values are all made up, and they fail if anything tries to open a network connection. One smoke test calls the real API, and only runs when `ENTSOE_API_TOKEN` is set.

## Licence

MIT. See `LICENSE`.
