"""A publisher that refused three car reads in a row is not asked again for a day.

CarMax answered HTTP 403 to every car search on 2026-11-26, and the ten-minute memory
(offer_refusals.py) asked it again on each search after that. The record lives under the
hearth home, so a daemon restart keeps it. A successful read starts the count over, and a
refusal after the day has passed holds the publisher again at once. Nothing here tries to get
past a refusal: it only stops asking.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from hearth.system.files import replace

log = logging.getLogger(__name__)

STREAK = 3
HORIZON = timedelta(hours=24)
_MAX_PUBLISHERS = 256


@dataclass(frozen=True, slots=True)
class Streak:
    refusals: int = 0
    until: datetime | None = None


def next_streak(previous: Streak, *, refused: bool, now: datetime) -> Streak:
    """Three refusals with no success between them hold the publisher for a day."""
    if not refused:
        return Streak()
    count = previous.refusals + 1
    return Streak(count, now + HORIZON if count >= STREAK else None)


def _streak(value: object) -> Streak | None:
    if not isinstance(value, dict) or type(count := value.get("refusals")) is not int:
        return None
    until = value.get("until")
    try:
        held = datetime.fromisoformat(until) if isinstance(until, str) else None
    except ValueError:
        return None
    if held is not None and held.utcoffset() is None:
        return None
    return Streak(count, held)


class RefusalHorizon:
    """The per-publisher refusal streaks in one JSON file; without a file, nothing is held."""

    def __init__(self, path: Path | None) -> None:
        self._path = path

    def until(self, keys: tuple[str, ...], now: datetime) -> datetime | None:
        """When the latest hold on any of these keys ends, if one is in force."""
        streaks = self._load()
        held = [s.until for key in keys if (s := streaks.get(key)) and s.until and s.until > now]
        return max(held, default=None)

    def record(self, keys: tuple[str, ...], *, refused: bool, now: datetime) -> None:
        if self._path is None:
            return
        streaks = self._load()
        updated = {key: value for key, value in streaks.items() if key not in keys}
        for key in keys:
            streak = next_streak(streaks.get(key, Streak()), refused=refused, now=now)
            if streak.refusals:  # a cleared count is dropped from the file
                updated[key] = streak
        if updated != streaks:
            self._save(dict(list(updated.items())[-_MAX_PUBLISHERS:]))

    def _load(self) -> dict[str, Streak]:
        if self._path is None or not self._path.exists():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("Car refusal record unreadable (%s); starting over", type(exc).__name__)
            return {}
        if not isinstance(data, dict):
            return {}
        return {key: s for key, value in data.items() if (s := _streak(value)) is not None}

    def _save(self, streaks: dict[str, Streak]) -> None:
        assert self._path is not None
        data = {
            key: {"refusals": s.refusals, "until": s.until.isoformat() if s.until else None}
            for key, s in streaks.items()
        }
        partial = self._path.with_name(self._path.name + ".partial")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            partial.write_text(json.dumps(data), encoding="utf-8")
            replace(partial, self._path)
        except OSError as exc:
            log.warning("Car refusal record not saved (%s)", type(exc).__name__)
