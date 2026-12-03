# Changelog

## 0.1.0 (unreleased)

First version.

- `record` fetches the requests in a JSON query file and stores each response as received, with its fetch time in UTC, its parameters and its SHA-256, in a folder plus a SQLite index. An answer whose values match the last copy held adds an index row and no second copy.
- `diff` shows which values changed between two fetches of one request, with both fetch times.
- `as-of` writes out the response as it was held at an instant, and refuses an instant before the first fetch.
- `list` shows every fetch, including empty answers and failures.
- Requests are spaced two seconds apart by default, with backoff on 429, 5xx and network failures.
- Standard library only; the optional `tz` extra adds time zone data on Windows.
