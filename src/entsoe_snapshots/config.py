from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping

from .errors import ConfigError
from .timeutil import day_window, entsoe_period, get_zone, parse_day, today_in

TOKEN_PARAM = "securityToken"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_PERIOD = re.compile(r"^\d{12}$")


@dataclass(frozen=True)
class ResolvedQuery:
    """One concrete request: a name, the delivery day it covers, and every parameter but the token."""

    name: str
    params: tuple[tuple[str, str], ...]
    delivery_day: str | None = None

    @property
    def key(self) -> str:
        return query_key(dict(self.params))

    def as_dict(self) -> dict[str, str]:
        return dict(self.params)


@dataclass(frozen=True)
class QuerySpec:
    """A query from the query file. `days` are offsets from today in `timezone`."""

    name: str
    params: Mapping[str, str]
    days: tuple[int, ...] = ()
    dates: tuple[date, ...] = ()
    timezone: str = "UTC"

    def resolve(self, now: datetime) -> list[ResolvedQuery]:
        base = dict(self.params)
        if "periodStart" in base:
            return [ResolvedQuery(self.name, _sorted(base), None)]
        wanted: list[date] = list(self.dates)
        if self.days:
            today = today_in(self.timezone, now)
            wanted.extend(today + timedelta(days=offset) for offset in self.days)
        seen: set[date] = set()
        resolved = []
        for day in wanted:
            if day in seen:
                continue
            seen.add(day)
            start, end = day_window(day, self.timezone)
            params = dict(base, periodStart=entsoe_period(start), periodEnd=entsoe_period(end))
            resolved.append(ResolvedQuery(self.name, _sorted(params), day.isoformat()))
        return resolved


@dataclass(frozen=True)
class Config:
    queries: tuple[QuerySpec, ...]
    store: str | None = None
    min_interval_seconds: float = 2.0


def query_key(params: Mapping[str, str]) -> str:
    """Canonical text of a query. Two requests with the same parameters share one key."""
    clean = {k: v for k, v in params.items() if k != TOKEN_PARAM}
    return json.dumps(clean, sort_keys=True, separators=(",", ":"))


def _sorted(params: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((str(k), str(v)) for k, v in params.items()))


def parse_query(raw: Any, position: int) -> QuerySpec:
    where = f"query {position + 1}"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} must be an object")
    name = raw.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        raise ConfigError(
            f"{where} needs a name of letters, digits, dots, dashes or underscores (at most 80)"
        )
    where = f"query {name!r}"
    unknown = set(raw) - {"name", "params", "days", "dates", "timezone"}
    if unknown:
        raise ConfigError(f"{where} has unknown fields: {', '.join(sorted(unknown))}")
    params = raw.get("params")
    if not isinstance(params, dict) or not params:
        raise ConfigError(f"{where} needs params, an object of ENTSO-E API parameters")
    clean: dict[str, str] = {}
    for key, value in params.items():
        if key == TOKEN_PARAM:
            raise ConfigError(
                f"{where} puts securityToken in the query file. Keep the token out of files "
                "you might share: set ENTSOE_API_TOKEN or use --token-file"
            )
        if not isinstance(value, (str, int)) or isinstance(value, bool):
            raise ConfigError(f"{where}: parameter {key} must be text")
        clean[str(key)] = str(value)
    if "documentType" not in clean:
        raise ConfigError(f"{where} needs a documentType parameter, for example A65")
    has_start, has_end = "periodStart" in clean, "periodEnd" in clean
    days = raw.get("days", [])
    dates = raw.get("dates", [])
    zone = raw.get("timezone", "UTC")
    if not isinstance(zone, str):
        raise ConfigError(f"{where}: timezone must be text such as Europe/Brussels")
    get_zone(zone)
    if has_start or has_end:
        if not (has_start and has_end):
            raise ConfigError(f"{where} gives only one of periodStart and periodEnd")
        for key in ("periodStart", "periodEnd"):
            if not _PERIOD.match(clean[key]):
                raise ConfigError(f"{where}: {key} must be yyyyMMddHHmm in UTC")
        if days or dates:
            raise ConfigError(f"{where} gives both a fixed period and days or dates; use one")
        return QuerySpec(name, clean, (), (), zone)
    if not isinstance(days, list) or not all(
        isinstance(d, int) and not isinstance(d, bool) and -400 <= d <= 400 for d in days
    ):
        raise ConfigError(f"{where}: days must be a list of whole numbers, such as [-1, 0, 1]")
    if not isinstance(dates, list) or not all(isinstance(d, str) for d in dates):
        raise ConfigError(f"{where}: dates must be a list of YYYY-MM-DD")
    if not days and not dates:
        raise ConfigError(f"{where} needs days, dates, or periodStart and periodEnd")
    return QuerySpec(name, clean, tuple(days), tuple(parse_day(d) for d in dates), zone)


def parse_config(raw: Any) -> Config:
    if not isinstance(raw, dict):
        raise ConfigError("the query file must hold a JSON object with a queries list")
    queries = raw.get("queries")
    if not isinstance(queries, list) or not queries:
        raise ConfigError("the query file needs a non-empty queries list")
    specs = tuple(parse_query(item, i) for i, item in enumerate(queries))
    names = [spec.name for spec in specs]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise ConfigError(f"query names must be unique: {', '.join(duplicates)}")
    interval = raw.get("min_interval_seconds", 2.0)
    if not isinstance(interval, (int, float)) or isinstance(interval, bool) or interval < 1:
        raise ConfigError("min_interval_seconds must be a number of at least 1")
    store = raw.get("store")
    if store is not None and not isinstance(store, str):
        raise ConfigError("store must be a folder path")
    extra = {k: v for k, v in raw.items() if k not in ("queries", "store", "min_interval_seconds")}
    if extra:
        raise ConfigError(f"unknown top-level fields: {', '.join(sorted(extra))}")
    return Config(specs, store, float(interval))


def load_config(path: str | Path) -> Config:
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read the query file {file}: {exc.strerror}") from None
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{file} is not valid JSON: line {exc.lineno}: {exc.msg}") from None
    return parse_config(raw)
