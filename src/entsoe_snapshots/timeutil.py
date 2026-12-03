from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone, tzinfo

from .errors import ConfigError

UTC = timezone.utc
_INSTANT_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def utc_now() -> datetime:
    return datetime.now(UTC)


def format_instant(moment: datetime) -> str:
    """Fixed-width UTC text, so instants sort correctly as strings in SQLite."""
    if moment.tzinfo is None:
        raise ValueError("instant has no time zone")
    return moment.astimezone(UTC).strftime(_INSTANT_FORMAT)


def parse_instant(text: str) -> datetime:
    """Read an ISO 8601 instant. A UTC offset or a trailing Z is required."""
    value = text.strip()
    if value[-1:] in ("Z", "z"):
        value = value[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ConfigError(
            f"{text!r} is not an ISO 8601 instant, for example 2026-11-30T12:00:00Z"
        ) from None
    if moment.tzinfo is None:
        raise ConfigError(
            f"{text!r} has no UTC offset. Add Z or an offset, for example 2026-11-30T12:00:00Z"
        )
    return moment.astimezone(UTC)


def parse_day(text: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        raise ConfigError(f"{text!r} is not a date in the form YYYY-MM-DD") from None


def entsoe_period(moment: datetime) -> str:
    """The yyyyMMddHHmm UTC form the ENTSO-E API takes for periodStart and periodEnd."""
    return moment.astimezone(UTC).strftime("%Y%m%d%H%M")


def get_zone(name: str) -> tzinfo:
    if name.upper() in ("UTC", "Z", "ETC/UTC"):
        return UTC
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:
        raise ConfigError(
            f"time zone {name!r} is not available on this machine. "
            "On Windows install the tz extra: pip install \"entsoe-snapshots[tz]\""
        ) from None


def day_window(day: date, zone_name: str) -> tuple[datetime, datetime]:
    """Start and end of a delivery day in the given zone, as UTC instants.

    A day in Europe/Brussels is 23 or 25 hours long on the clock-change days,
    and the window follows that.
    """
    zone = get_zone(zone_name)
    start = datetime(day.year, day.month, day.day, tzinfo=zone)
    following = day + timedelta(days=1)
    end = datetime(following.year, following.month, following.day, tzinfo=zone)
    return start.astimezone(UTC), end.astimezone(UTC)


def today_in(zone_name: str, now: datetime) -> date:
    return now.astimezone(get_zone(zone_name)).date()


_DURATION = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$")


def parse_resolution(text: str) -> timedelta | None:
    """PT15M, PT60M, P1D and the like. Calendar steps such as P1M or P1Y give None."""
    match = _DURATION.match(text.strip())
    if not match or not any(match.groups()):
        return None
    days, hours, minutes = (int(part) if part else 0 for part in match.groups())
    step = timedelta(days=days, hours=hours, minutes=minutes)
    return step if step > timedelta(0) else None


def parse_entsoe_instant(text: str) -> datetime:
    """Instants inside ENTSO-E documents, such as 2026-11-28T23:00Z."""
    value = text.strip()
    if value[-1:] in ("Z", "z"):
        value = value[:-1] + "+00:00"
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def short_instant(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ")
