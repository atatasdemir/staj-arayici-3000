"""Pacing across runs for sites that block clients which search too much.

A run sends only a few of the configured searches, those that have gone longest
without a success first, and leaves the site alone for a while after a block.
This only ever sends fewer requests; it never works around a block.

State lives in the ``source_state`` table under the source's id. Without a
database nothing is limited or remembered (imports, simple tests).
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

# source_state keys (table in db.py).
STATE_QUERY_HISTORY = "query_history"
STATE_BLOCKED_UNTIL = "blocked_until"

Pair = tuple[str, str]  # (keyword, city)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def local_time(moment: datetime) -> str:
    """"25.12 14:02" in the computer's time zone, for messages shown in the UI."""
    return moment.astimezone().strftime("%d.%m %H:%M")


def _key(pair: Pair) -> str:
    return " | ".join(pair)


class SearchPacer:
    def __init__(
        self,
        source_id: str,
        db,
        *,
        max_searches: int,
        cooldown_hours: float,
        now: Callable[[], datetime] = utc_now,
        shuffle=random.shuffle,
    ) -> None:
        self.source_id = source_id
        self.db = db
        self.max_searches = max_searches
        self.cooldown_hours = cooldown_hours
        self._now = now
        self._shuffle = shuffle
        self.start_run()

    def start_run(self) -> None:
        self._completed: list[str] = []
        self._failed: list[str] = []
        self._cooldown_started = False

    # -------------------------------------------------------------- cooldown

    def blocked_until(self) -> datetime | None:
        """End of the current cooldown, or None when the site may be contacted."""
        raw = self._get(STATE_BLOCKED_UNTIL)
        if not raw:
            return None
        try:
            until = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return until if until > self._now() else None

    def start_cooldown(self) -> datetime | None:
        """Remember a block. Returns its end the first time in a run, else None."""
        if self._cooldown_started or self.db is None or self.cooldown_hours <= 0:
            return None
        self._cooldown_started = True
        until = self._now() + timedelta(hours=self.cooldown_hours)
        self._set(STATE_BLOCKED_UNTIL, until.isoformat(timespec="seconds"))
        return until

    # -------------------------------------------------------------- searches

    def pick(self, pairs: list[Pair]) -> list[Pair]:
        """This run's searches: the longest without a success first, ties shuffled.

        Searches the last run failed on go to the back for this one run, so a
        search that keeps getting blocked cannot hold up the others.
        """
        if self.db is None:
            return pairs
        history = self._load_history()
        ordered = list(pairs)
        self._shuffle(ordered)
        # Stable sort: the shuffled order survives among equals. Never done = "".
        ordered.sort(
            key=lambda pair: (_key(pair) in history["failed"], history["done"].get(_key(pair), ""))
        )
        return ordered[: self.max_searches]

    def completed(self, pair: Pair) -> None:
        self._completed.append(_key(pair))

    def failed(self, pair: Pair) -> None:
        self._failed.append(_key(pair))

    def save(self, all_pairs: list[Pair]) -> None:
        """Remember what this run's searches did, for the next run's order."""
        done = self._load_history()["done"] | dict.fromkeys(
            self._completed, self._now().isoformat(timespec="seconds")
        )
        current = {_key(pair) for pair in all_pairs}
        history = {
            "done": {key: when for key, when in done.items() if key in current},
            "failed": self._failed,
        }
        self._set(STATE_QUERY_HISTORY, json.dumps(history, ensure_ascii=False))

    def _load_history(self) -> dict:
        """{"done": {query: when it last worked}, "failed": [queries the last run failed on]}."""
        try:
            history = json.loads(self._get(STATE_QUERY_HISTORY) or "{}")
            return {"done": dict(history.get("done", {})), "failed": list(history.get("failed", []))}
        except (ValueError, TypeError, AttributeError):
            return {"done": {}, "failed": []}

    # ----------------------------------------------------------------- state

    def _get(self, key: str) -> str | None:
        return self.db.get_source_state(self.source_id, key) if self.db is not None else None

    def _set(self, key: str, value: str) -> None:
        if self.db is not None:
            self.db.set_source_state(self.source_id, key, value)
