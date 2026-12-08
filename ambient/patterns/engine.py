"""Activity Patterns: mining recurring behaviour from real focus samples.

Everything here is derived from what actually happened on this machine. A
pattern is only reported as *reliable* after appearing on several distinct days
and with enough occurrences; a one-off evening is a coincidence, not a habit.
"""

from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

from ..models import ActivityContext, Pattern, Prediction
from .store import PatternStore, Workspace

log = logging.getLogger("ambient.patterns")

HOUR_BUCKET_SIZE = 2


@dataclass
class PatternConfig:
    enabled: bool = True
    retention_days: int = 21
    max_samples: int = 4000
    min_support_days: int = 3
    min_occurrences: int = 3
    recompute_seconds: float = 60.0
    min_confidence: float = 0.55


def _bucket(hour: int) -> str:
    start = (hour // HOUR_BUCKET_SIZE) * HOUR_BUCKET_SIZE
    return f"{start:02d}-{start + HOUR_BUCKET_SIZE:02d}"


class PatternEngine:
    """Records focus samples and derives sequence / temporal / context patterns."""

    def __init__(
        self,
        store: PatternStore,
        config: PatternConfig | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.config = config or PatternConfig()
        self.clock = clock
        self._cache: list[Pattern] = []
        self._cache_at = 0.0
        self._last_sample_at = 0.0
        self._last_app = ""
        self._since_prune = 0
        self._paused = False

    # -- ingestion --------------------------------------------------------
    def set_paused(self, paused: bool, reason: str = "idle") -> None:
        """Pause sampling while the human is away: gaps must not become habits."""
        self._paused = paused
        if paused:
            self._last_app = ""   # resuming starts a fresh sequence

    def record_context(self, context: ActivityContext) -> None:
        """Sample inferred context (not titles). Throttled to avoid noise."""
        if not self.config.enabled or self._paused or not context.app:
            return
        now = self.clock()
        if context.app == self._last_app and now - self._last_sample_at < 30:
            return
        prev = self._last_app or None
        if prev and now - self._last_sample_at > 1800:
            prev = None   # a long gap breaks the sequence; do not invent transitions
        self.store.add_sample(now, context.app, context.category, prev)
        self._last_app = context.app
        self._last_sample_at = now
        self._since_prune += 1
        if self._since_prune >= 200:
            self._since_prune = 0
            self.store.prune(self.config.retention_days, self.config.max_samples)

    # -- mining -----------------------------------------------------------
    def patterns(self, force: bool = False) -> list[Pattern]:
        now = self.clock()
        if not force and now - self._cache_at < self.config.recompute_seconds:
            return self._cache
        if not self.config.enabled:
            return []
        found: list[Pattern] = []
        found.extend(self._sequence_patterns())
        found.extend(self._temporal_patterns())
        found.sort(key=lambda p: p.confidence, reverse=True)
        self._cache = found
        self._cache_at = now
        return found

    def _sequence_patterns(self) -> list[Pattern]:
        config = self.config
        pairs = self.store.pair_counts()
        hours: dict[tuple[str, str], Counter] = defaultdict(Counter)
        for row in self.store.pair_hours():
            hours[(row["src"], row["dst"])][int(row["hour"])] += int(row["n"])

        out: list[Pattern] = []
        for row in pairs:
            src, dst = str(row["src"]), str(row["dst"])
            occurrences = int(row["n"])
            days = int(row["days"])
            if occurrences < config.min_occurrences or days < config.min_support_days:
                continue
            consistency = days / occurrences
            if consistency < 0.35:
                continue   # many repeats inside one day: not a habit yet
            hour_counter = hours.get((src, dst), Counter())
            total_hours = sum(hour_counter.values()) or 1
            top_hour, top_count = (hour_counter.most_common(1) or [(None, 0)])[0]
            hour_share = top_count / total_hours
            confidence = 0.4 + 0.2 * min(days, 5) / 5 + 0.2 * min(occurrences, 10) / 10 + 0.1 * hour_share
            confidence = round(min(0.93, confidence), 3)
            out.append(Pattern(
                kind="sequence",
                key=f"seq:{src}->{dst}",
                description=f"depois de {src}, você costuma usar {dst}",
                confidence=confidence,
                support_days=days,
                occurrences=occurrences,
                apps=[src, dst],
                hour=top_hour,
                category="",
                reliable=confidence >= config.min_confidence,
                data={"hour_share": round(hour_share, 2)},
            ))
        return out

    def _temporal_patterns(self) -> list[Pattern]:
        config = self.config
        totals = {str(row["app"]): (int(row["n"]), int(row["days"])) for row in self.store.app_totals()}
        per_app_hour: dict[str, dict[int, tuple[int, int]]] = defaultdict(dict)
        for row in self.store.app_hours():
            per_app_hour[str(row["app"])][int(row["hour"])] = (int(row["n"]), int(row["days"]))

        out: list[Pattern] = []
        for app, (total, total_days) in totals.items():
            if total < config.min_occurrences or total_days < config.min_support_days:
                continue
            buckets: Counter = Counter()
            bucket_day_count: dict[str, int] = defaultdict(int)
            for hour, (count, days) in per_app_hour[app].items():
                bucket = _bucket(hour)
                buckets[bucket] += count
                # distinct days per hour; the bucket supports at most the largest one
                bucket_day_count[bucket] = max(bucket_day_count[bucket], days)
            bucket, count = buckets.most_common(1)[0]
            share = count / total
            days = min(total_days, max(bucket_day_count.get(bucket, 0), 1))
            if share < 0.6 or days < config.min_support_days:
                continue
            confidence = round(min(0.9, 0.45 + 0.4 * share + 0.1 * min(days, 5) / 5), 3)
            out.append(Pattern(
                kind="temporal",
                key=f"time:{app}:{bucket}",
                description=f"{app} costuma aparecer entre {bucket}h",
                confidence=confidence,
                support_days=days,
                occurrences=total,
                apps=[app],
                hour=int(bucket.split("-")[0]),
                category="",
                reliable=confidence >= config.min_confidence,
                data={"share": round(share, 2)},
            ))
        return out

    def hourly_prediction_matches(self, app: str, hour: int) -> float:
        """0..1 time-of-day affinity for `app` (used to weight predictions)."""
        for pattern in self.patterns():
            if pattern.kind == "temporal" and pattern.apps == [app] and pattern.hour is not None:
                if _bucket(hour) == f"{pattern.hour:02d}-{pattern.hour + HOUR_BUCKET_SIZE:02d}":
                    return float(pattern.data.get("share", 0.0))
        return 0.0

    # -- workspaces -------------------------------------------------------
    def save_workspace(self, name: str, category: str, apps: list[str]) -> Workspace:
        return self.store.create_workspace(name, category or "unknown", apps)

    def workspaces(self) -> list[Workspace]:
        return self.store.workspaces()

    def workspace(self, workspace_id: int) -> Workspace | None:
        return self.store.workspace(workspace_id)

    def delete_workspace(self, workspace_id: int) -> bool:
        return self.store.delete_workspace(workspace_id)

    # -- feedback ---------------------------------------------------------
    def record_feedback(self, key: str, accepted: bool) -> dict[str, int]:
        return self.store.record_feedback(key, accepted)

    def feedback(self, key: str) -> tuple[int, int]:
        return self.store.feedback(key)

    def feedback_summary(self) -> list[dict[str, Any]]:
        return self.store.all_feedback()

    def feedback_prefixes(self) -> dict[str, dict[str, Any]]:
        """Aggregate feedback by suggestion family (the part before the first ':')."""
        families: dict[str, dict[str, Any]] = {}
        for row in self.store.all_feedback():
            key = str(row.get("key") or "")
            prefix = key.split(":", 1)[0] if key else ""
            if not prefix:
                continue
            bucket = families.setdefault(
                prefix, {"accepted": 0, "rejected": 0, "keys": 0, "last_at": 0.0}
            )
            bucket["accepted"] += int(row.get("accepted", 0))
            bucket["rejected"] += int(row.get("rejected", 0))
            bucket["keys"] += 1
            bucket["last_at"] = max(bucket["last_at"], float(row.get("last_at", 0.0)))
        return families

    def stats(self) -> dict[str, Any]:
        return {
            "samples": self.store.count(),
            "paused": self._paused,
            "patterns": len(self._cache),
            "reliable": sum(1 for p in self._cache if p.reliable),
            "workspaces": len(self.workspaces()),
        }
