from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .client import Client
from .config import load_config
from .diff import diff_bodies
from .errors import ConfigError, NothingHeld, SnapshotError, TokenRejected
from .recorder import Outcome, Recorder
from .store import Fetch, Store
from .timeutil import parse_day, parse_instant

TOKEN_ENV = "ENTSOE_API_TOKEN"
STORE_ENV = "ENTSOE_SNAPSHOTS_STORE"
DEFAULT_STORE = "entsoe-archive"


def make_client(token: str, min_interval: float) -> Client:
    return Client(token, min_interval=min_interval)


def _store_path(arg: str | None, from_config: str | None = None, config_dir: Path | None = None) -> Path:
    if arg:
        return Path(arg)
    if from_config:
        path = Path(from_config)
        return path if path.is_absolute() or config_dir is None else config_dir / path
    return Path(os.environ.get(STORE_ENV) or DEFAULT_STORE)


def _open_existing(path: Path) -> Store:
    if not (path / "index.sqlite").exists():
        raise ConfigError(f"no archive at {path}. Run record first, or pass --store")
    return Store(path)


def _token(args: argparse.Namespace) -> str:
    if args.token_file:
        try:
            return Path(args.token_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ConfigError(f"cannot read the token file: {exc.strerror}") from None
    return os.environ.get(TOKEN_ENV, "").strip()


def _out(text: str = "") -> None:
    print(text)


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _describe(outcome: Outcome) -> str:
    q = outcome.query
    label = f"{q.name} {q.delivery_day}" if q.delivery_day else q.name
    if outcome.fetch is None:
        return f"skip   {label}: {outcome.note}"
    f = outcome.fetch
    if f.kind == "error":
        return f"FAIL   {label}: {outcome.note}"
    if f.kind == "acknowledgement":
        return f"empty  {label}: fetch {f.id}, {outcome.note}"
    return f"ok     {label}: fetch {f.id}, {outcome.note}, sha256 {f.received_sha256[:12]}"


def cmd_record(args: argparse.Namespace) -> int:
    config_path = Path(args.config)
    config = load_config(config_path)
    specs = list(config.queries)
    if args.only:
        known = {s.name for s in specs}
        missing = sorted(set(args.only) - known)
        if missing:
            raise ConfigError(f"no query named {', '.join(missing)} in {config_path}")
        specs = [s for s in specs if s.name in args.only]
    client = make_client(_token(args), config.min_interval_seconds)
    store_path = _store_path(args.store, config.store, config_path.resolve().parent)
    with Store(store_path) as store:
        recorder = Recorder(store, client.fetch, redact=client.redact)
        queries = recorder.resolve(specs)
        _err(f"recording {len(queries)} request(s) into {store_path}")
        outcomes = recorder.record(queries, on_outcome=lambda o: _out(_describe(o)))
    failed = [o for o in outcomes if o.failed]
    stored = sum(1 for o in outcomes if o.fetch is not None and o.fetch.new_copy)
    _err(f"done: {len(outcomes) - len(failed)} answered, {stored} new copies, {len(failed)} failed or skipped")
    return 2 if failed else 0


def _pick_key(store: Store, args: argparse.Namespace) -> str:
    if args.key:
        return args.key
    if not args.query:
        raise ConfigError("name the query with --query (and --day for a delivery day), or pass --key")
    day = parse_day(args.day).isoformat() if args.day else None
    keys = store.query_keys(name=args.query, delivery_day=day)
    if not keys:
        where = f" for {day}" if day else ""
        raise NothingHeld(f"no fetches of {args.query!r}{where} in {store.root}")
    if len(keys) > 1:
        options = {}
        for fetch in store.fetches(name=args.query, delivery_day=day):
            options.setdefault(fetch.query_key, fetch.delivery_day)
        lines = "\n".join(f"  --day {d}" if d else f"  --key '{k}'" for k, d in options.items())
        raise ConfigError(f"{args.query!r} matches more than one request; pick one:\n{lines}")
    return keys[0]


def _resolve_fetch(store: Store, key: str, ref: str) -> Fetch:
    if ref.isdigit():
        fetch = store.get(int(ref))
        if fetch.query_key != key:
            raise ConfigError(f"fetch {ref} belongs to a different query")
        if not fetch.held:
            raise NothingHeld(f"fetch {ref} brought back nothing to compare ({fetch.message})")
        return fetch
    return store.as_of(key, parse_instant(ref))


def _fetch_json(fetch: Fetch) -> dict:
    return {
        "id": fetch.id, "fetched_at": fetch.fetched_at, "kind": fetch.kind,
        "http_status": fetch.http_status, "received_sha256": fetch.received_sha256,
        "object_sha256": fetch.object_sha256, "new_copy": fetch.new_copy,
        "query_name": fetch.query_name, "delivery_day": fetch.delivery_day,
        "query": fetch.query, "message": fetch.message,
    }


def cmd_diff(args: argparse.Namespace) -> int:
    with _open_existing(_store_path(args.store)) as store:
        key = _pick_key(store, args)
        held = store.held(key)
        if not held:
            raise NothingHeld("this archive holds no copy of that query")
        before = _resolve_fetch(store, key, args.from_ref) if args.from_ref else held[0]
        after = _resolve_fetch(store, key, args.to_ref) if args.to_ref else held[-1]
        changes = diff_bodies(store.read(before), store.read(after))
        if args.json:
            _out(json.dumps({
                "before": _fetch_json(before), "after": _fetch_json(after),
                "changes": [{"series": c.series, "at": c.at, "field": c.field, "kind": c.kind,
                             "before": c.before, "after": c.after} for c in changes],
            }, indent=2))
            return 0
        label = f"{before.query_name} {before.delivery_day}" if before.delivery_day else before.query_name
        _out(f"query   {label}")
        _out(f"before  fetch {before.id} at {before.fetched_at}  sha256 {before.object_sha256[:12]}")
        _out(f"after   fetch {after.id} at {after.fetched_at}  sha256 {after.object_sha256[:12]}")
        if before.id == after.id:
            _out("only one copy is held for this query, so there is nothing to compare yet")
            return 0
        counts = {k: sum(1 for c in changes if c.kind == k) for k in ("changed", "added", "removed")}
        _out(f"{counts['changed']} changed, {counts['added']} added, {counts['removed']} removed")
        series = None
        for change in changes:
            if change.series != series:
                series = change.series
                _out("")
                _out(series)
            old = "(absent)" if change.before is None else change.before
            new = "(absent)" if change.after is None else change.after
            _out(f"  {change.at}  {change.field}  {old} -> {new}")
    return 0


def cmd_as_of(args: argparse.Namespace) -> int:
    instant = parse_instant(args.instant)
    with _open_existing(_store_path(args.store)) as store:
        key = _pick_key(store, args)
        fetch = store.as_of(key, instant)
        data = store.read(fetch)
        if args.out:
            Path(args.out).write_bytes(data)
        else:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        _err(f"held at {args.instant}: fetch {fetch.id}, fetched {fetch.fetched_at}, "
             f"sha256 {fetch.object_sha256}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    with _open_existing(_store_path(args.store)) as store:
        day = parse_day(args.day).isoformat() if args.day else None
        rows = store.fetches(args.key, name=args.query, delivery_day=day)
        if args.json:
            _out(json.dumps([_fetch_json(f) for f in rows], indent=2))
            return 0
        if not rows:
            _out("no fetches match")
            return 0
        for f in rows:
            label = f"{f.query_name} {f.delivery_day}" if f.delivery_day else f.query_name
            if f.kind == "error":
                state = f"failed: {f.message}"
            elif f.new_copy:
                state = f"new copy {f.object_sha256[:12]}"
            else:
                state = f"same as {f.object_sha256[:12]}"
            if f.kind == "acknowledgement":
                state += " (no data)"
            _out(f"{f.id:>6}  {f.fetched_at}  {label}  {state}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="entsoe-snapshots",
        description="Record ENTSO-E Transparency Platform API responses as dated snapshots.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    record = sub.add_parser("record", help="fetch every query in the query file once and store the answers")
    record.add_argument("--config", required=True, help="the JSON query file")
    record.add_argument("--store", help=f"archive folder (default: the file's store, ${STORE_ENV}, or ./{DEFAULT_STORE})")
    record.add_argument("--token-file", help=f"read the API token from this file instead of ${TOKEN_ENV}")
    record.add_argument("--only", action="append", metavar="NAME", help="record only this query; repeatable")
    record.set_defaults(handler=cmd_record)

    def selectors(p: argparse.ArgumentParser) -> None:
        p.add_argument("--store", help=f"archive folder (default: ${STORE_ENV} or ./{DEFAULT_STORE})")
        p.add_argument("--query", help="query name from the query file")
        p.add_argument("--day", help="delivery day, YYYY-MM-DD")
        p.add_argument("--key", help="the exact query key, as list --json prints it")

    listing = sub.add_parser("list", help="show the fetches in the archive")
    selectors(listing)
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(handler=cmd_list)

    diff = sub.add_parser("diff", help="show which values changed between two fetches of one query")
    selectors(diff)
    diff.add_argument("--from", dest="from_ref", metavar="ID|INSTANT", help="earlier fetch id, or an instant (default: first copy)")
    diff.add_argument("--to", dest="to_ref", metavar="ID|INSTANT", help="later fetch id, or an instant (default: latest copy)")
    diff.add_argument("--json", action="store_true")
    diff.set_defaults(handler=cmd_diff)

    as_of = sub.add_parser("as-of", help="write out the response as it was held at an instant")
    as_of.add_argument("instant", help="ISO 8601 instant with Z or an offset, e.g. 2026-11-30T09:00:00Z")
    selectors(as_of)
    as_of.add_argument("--out", help="write to this file instead of standard output")
    as_of.set_defaults(handler=cmd_as_of)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.handler(args)
    except TokenRejected as exc:
        _err(f"error: {exc}")
        return 3
    except SnapshotError as exc:
        _err(f"error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
