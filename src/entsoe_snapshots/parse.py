"""Reading ENTSO-E documents: what counts as the same answer, and the values in it."""

from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from xml.etree import ElementTree as ET

from .timeutil import parse_entsoe_instant, parse_resolution, short_instant

PER_REQUEST_FIELDS = ("createdDateTime", "received_MarketDocument.createdDateTime")
_ZIP_MAGIC = b"PK\x03\x04"


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def is_zip(body: bytes) -> bool:
    return body[:4] == _ZIP_MAGIC


def documents(body: bytes) -> list[tuple[str | None, bytes]]:
    """The XML documents in a response: the body itself, or each member of a zip."""
    if not is_zip(body):
        return [(None, body)]
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        names = sorted(info.filename for info in archive.infolist() if not info.is_dir())
        return [(name, archive.read(name)) for name in names]


def _root(xml: bytes) -> ET.Element | None:
    try:
        return ET.fromstring(xml)
    except ET.ParseError:
        return None


def is_acknowledgement(body: bytes) -> bool:
    """True for ENTSO-E's Acknowledgement_MarketDocument, its answer for no data or a bad query."""
    if is_zip(body):
        return False
    root = _root(body)
    return root is not None and local(root.tag) == "Acknowledgement_MarketDocument"


def acknowledgement_text(body: bytes) -> str:
    root = _root(body)
    if root is None:
        return ""
    texts = [el.text.strip() for el in root.iter() if local(el.tag) == "text" and el.text]
    return " ".join(texts)[:500]


def _canonical(element: ET.Element) -> str:
    return ET.canonicalize(ET.tostring(element, encoding="unicode"), strip_text=True)


def _normalised(xml: bytes, drop_root_mrid: bool) -> bytes:
    root = _root(xml)
    if root is None:
        return xml
    series = []
    for child in list(root):
        name = local(child.tag)
        if name in PER_REQUEST_FIELDS or (drop_root_mrid and name == "mRID"):
            root.remove(child)
        elif name == "TimeSeries":
            root.remove(child)
            for part in list(child):
                if local(part.tag) == "mRID":
                    child.remove(part)
            series.append(_canonical(child))
    return "\n".join([_canonical(root)] + sorted(series)).encode("utf-8")


def content_digest(body: bytes) -> str:
    """SHA-256 of a response with what ENTSO-E changes on every request taken out.

    Two answers carrying the same values never match byte for byte: ENTSO-E
    gives each one a fresh document mRID and createdDateTime (an acknowledgement
    also a fresh received_MarketDocument.createdDateTime), and it can list the
    same time series in a different order, numbered in that order. This digest
    drops those fields and the series' own mRID, sorts the series, and hashes
    the rest in canonical XML form. In a zip, each member keeps its root mRID,
    since there it names the document carried, and members are compared as a
    set. Anything that is not XML is hashed as it came.
    """
    digest = hashlib.sha256()
    if is_zip(body):
        digest.update(b"zip\n")
        parts = sorted(hashlib.sha256(_normalised(member, False)).hexdigest() for _, member in documents(body))
        for part in parts:
            digest.update(part.encode("ascii") + b"\n")
        return digest.hexdigest()
    digest.update(_normalised(body, True))
    return digest.hexdigest()


@dataclass(frozen=True)
class PointKey:
    series: str
    at: str
    field: str


def _leaves(element: ET.Element, prefix: str = "") -> list[tuple[str, str]]:
    found = []
    for child in element:
        name = prefix + local(child.tag)
        if len(child):
            found.extend(_leaves(child, name + "."))
        else:
            found.append((name, (child.text or "").strip()))
    return found


def _is_period(element: ET.Element) -> bool:
    return local(element.tag).endswith("Period") and any(
        local(child.tag) == "timeInterval" for child in element
    )


def _child_text(element: ET.Element, *path: str) -> str | None:
    current = element
    for name in path:
        nxt = next((c for c in current if local(c.tag) == name), None)
        if nxt is None:
            return None
        current = nxt
    return (current.text or "").strip()


def _series_label(series: ET.Element, resolution: str, document_id: str | None) -> str:
    parts = []
    if document_id:
        parts.append(("document", document_id))
    for child in series:
        if _is_period(child) or local(child.tag) == "mRID":
            continue
        if len(child):
            parts.extend(_leaves(child, local(child.tag) + "."))
        else:
            parts.append((local(child.tag), (child.text or "").strip()))
    parts.append(("resolution", resolution))
    return " ".join(f"{k}={v}" for k, v in parts if v)


def _point_fields(point: ET.Element) -> dict[str, str]:
    values = {}
    for child in point:
        name = local(child.tag)
        if name == "position" or len(child):
            continue
        values[name] = (child.text or "").strip()
    return values


def read_points(body: bytes) -> dict[PointKey, str]:
    """Every value in a response, keyed by series, timestamp and field name.

    Positions become UTC timestamps from the period start and resolution. On a
    curve of type A03 a stated value holds until the next stated position or
    the end of the period, which is how ENTSO-E defines that curve type; this
    is reading the document, not filling a gap. Values stay as the text ENTSO-E
    sent. Acknowledgement documents have no values.
    """
    points: dict[PointKey, str] = {}
    for member, xml in documents(body):
        root = _root(xml)
        if root is None or local(root.tag) == "Acknowledgement_MarketDocument":
            continue
        document_id = _child_text(root, "mRID") if member is not None else None
        seen_labels: dict[str, int] = {}
        for series in root.iter():
            if local(series.tag) != "TimeSeries":
                continue
            curve = _child_text(series, "curveType") or "A01"
            for period in (c for c in series if _is_period(c)):
                start_text = _child_text(period, "timeInterval", "start")
                end_text = _child_text(period, "timeInterval", "end")
                resolution = _child_text(period, "resolution") or ""
                label = _series_label(series, resolution, document_id)
                count = seen_labels.get(label, 0) + 1
                seen_labels[label] = count
                if count > 1:
                    label = f"{label} #{count}"
                stated: dict[int, dict[str, str]] = {}
                for point in (c for c in period if local(c.tag) == "Point"):
                    position = _child_text(point, "position")
                    if position and position.isdigit():
                        stated[int(position)] = _point_fields(point)
                if not stated:
                    continue
                step = parse_resolution(resolution)
                start = parse_entsoe_instant(start_text) if start_text else None
                end = parse_entsoe_instant(end_text) if end_text else None
                slots = _expand(stated, curve, start, end, step)
                for position, values in slots.items():
                    at = _stamp(start, step, position)
                    for name, value in values.items():
                        points[PointKey(label, at, name)] = value
    return points


def _expand(
    stated: dict[int, dict[str, str]],
    curve: str,
    start: datetime | None,
    end: datetime | None,
    step: timedelta | None,
) -> dict[int, dict[str, str]]:
    if curve != "A03" or start is None or end is None or step is None:
        return stated
    last_slot = int((end - start) / step)
    filled: dict[int, dict[str, str]] = {}
    positions = sorted(stated)
    for index, position in enumerate(positions):
        stop = positions[index + 1] if index + 1 < len(positions) else last_slot + 1
        for slot in range(position, max(stop, position + 1)):
            filled[slot] = stated[position]
    return filled


def _stamp(start: datetime | None, step: timedelta | None, position: int) -> str:
    if start is None or step is None:
        return f"position {position}"
    return short_instant(start + step * (position - 1))
