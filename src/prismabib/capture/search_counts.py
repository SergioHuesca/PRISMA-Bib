"""#499: the counts a STANDARD search keeps when it stops before its first page (spec #490, Decision 11).

A counts file lives directly under ``raw/``, never in a directory, so no scan of ``raw/`` for
search runs takes it for one (they all look at directories only). It holds the query, the view,
the endpoint, and the total of each counted query: the whole query and each year range. It holds
no key. It is read for one query, view and endpoint, and an unreadable file is as good as none.

The whole query is always counted live; the kept ranges are used only if that count is unchanged.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path

from prismabib.capture.layout import atomic_write_bytes
from prismabib.sources.scopus import ScopusClient

COUNTS_VERSION = 1
_VIEW = "STANDARD"


class KeptCounts:
    """The kept totals of one query. ``writable=False`` (a dry run) reads and never writes."""

    def __init__(self, raw_dir: Path, query: str, *, writable: bool = True) -> None:
        key = f"{query}\n{_VIEW}\n{ScopusClient.SEARCH_ENDPOINT}".encode()
        self.path = raw_dir / f"_counts-{hashlib.sha256(key).hexdigest()[:16]}.json"
        self.query, self.writable = query, writable
        self.totals = self._read()

    def _read(self) -> dict[str, int]:
        """The kept totals; ``{}`` for a missing, unreadable or foreign file."""
        try:
            record = json.loads(self.path.read_text(encoding="utf-8"))
            totals = record["counts"]
            same = record["query"] == self.query and record["version"] == COUNTS_VERSION
            ok = same and all(isinstance(v, int) and isinstance(k, str) for k, v in totals.items())
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}
        return dict(totals) if ok else {}

    def _save(self) -> None:
        if not self.writable:
            return
        record = {
            "version": COUNTS_VERSION,
            "query": self.query,
            "view": _VIEW,
            "endpoint": ScopusClient.SEARCH_ENDPOINT,
            "counts": self.totals,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(self.path, json.dumps(record, indent=2, sort_keys=True).encode() + b"\n")

    def remove(self) -> None:
        """Forget the kept totals and delete the file (a dry run forgets only in memory)."""
        self.totals = {}
        if self.writable:
            self.path.unlink(missing_ok=True)

    def count(self, query: str, live: Callable[[str], int]) -> int:
        """The total of ``query``: kept if held, else counted live and kept.

        The whole query is counted live every time; if its total differs from the kept one, every
        kept total is dropped.
        """
        whole = query == self.query
        if not whole and query in self.totals:
            return self.totals[query]
        total = live(query)
        if whole and self.totals.get(query, total) != total:
            self.remove()
        self.totals[query] = total
        self._save()
        return total
