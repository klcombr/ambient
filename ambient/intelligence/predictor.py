"""Intent Prediction: estimate the next plausible need, with honest confidence.

Predictions are advisory. They never trigger an action on their own; a rule in
the intelligence engine must also see a stable, sufficiently confident context.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass
from typing import Callable, Iterable

from ..models import ActivityContext, Pattern, Prediction


@dataclass
class PredictorConfig:
    min_confidence: float = 0.6
    max_predictions: int = 3
    min_pattern_days: int = 3


class IntentPredictor:
    def __init__(self, clock: Callable[[], float] = time.time, config: PredictorConfig | None = None) -> None:
        self.clock = clock
        self.config = config or PredictorConfig()

    def predict(
        self,
        context: ActivityContext | None,
        patterns: Iterable[Pattern],
        open_apps: Iterable[str] = (),
        hour: int | None = None,
    ) -> list[Prediction]:
        if context is None:
            return []
        hour = self.clock() and (hour if hour is not None else time.localtime(self.clock()).tm_hour)
        open_set = set(open_apps)
        predictions: list[Prediction] = []

        for pattern in patterns:
            if not pattern.reliable or pattern.confidence < self.config.min_confidence:
                continue
            if pattern.kind == "sequence" and pattern.apps:
                src, dst = pattern.apps[0], pattern.apps[1]
                if src != context.app:
                    continue
                time_bonus = 0.0
                if pattern.hour is not None and abs(pattern.hour - hour) <= 1:
                    time_bonus = 0.05
                confidence = min(0.95, pattern.confidence + time_bonus)
                predictions.append(Prediction(
                    next_app=dst,
                    category=context.category,
                    label=f"voltar para {dst}",
                    confidence=round(confidence, 3),
                    rationale=(
                        f"sequência observada {pattern.occurrences}x em {pattern.support_days} dias"
                        + (" no mesmo horário" if time_bonus else "")
                    ),
                    pattern_key=pattern.key,
                ))
            elif pattern.kind == "temporal" and pattern.apps:
                app = pattern.apps[0]
                if app == context.app or pattern.hour is None:
                    continue
                if _hour_distance(pattern.hour, hour) > 1:
                    continue
                confidence = round(min(0.85, pattern.confidence * 0.9), 3)
                predictions.append(Prediction(
                    next_app=app,
                    category=context.category,
                    label=f"abrir {app} (horário habitual)",
                    confidence=confidence,
                    rationale=f"aparece entre {pattern.hour:02d}h e {pattern.hour + 2:02d}h em "
                              f"{pattern.support_days} dias",
                    pattern_key=pattern.key,
                ))

        # merge duplicates, keeping the strongest evidence
        merged: dict[str, Prediction] = {}
        for prediction in predictions:
            current = merged.get(prediction.next_app)
            if current is None or prediction.confidence > current.confidence:
                merged[prediction.next_app] = prediction
        ranked = sorted(merged.values(), key=lambda p: p.confidence, reverse=True)
        for prediction in ranked:
            prediction.already_open = prediction.next_app in open_set
        return ranked[: self.config.max_predictions]


def _hour_distance(a: int, b: int) -> int:
    diff = abs(a - b)
    return min(diff, 24 - diff)
