from __future__ import annotations


class SnapshotError(Exception):
    """Base class for every error this package raises on purpose."""


class ConfigError(SnapshotError):
    """The query file or a command-line argument is not usable."""


class TokenRejected(SnapshotError):
    """ENTSO-E refused the API token (HTTP 401)."""


class ApiUnavailable(SnapshotError):
    """ENTSO-E kept answering 429 or 5xx, or could not be reached at all."""


class NothingHeld(SnapshotError):
    """The archive holds no copy of the query at the instant asked for."""
