"""Suggestion scoring: usefulness before volume.

A suggestion is not just its contextual confidence. The score combines:

* contextual confidence (from the decision that produced it);
* acceptance rate for this exact suggestion key and for its family (prefix);
* rejection pressure (repeatedly ignored families score lower);
* a small familiarity bonus, so a proven-useful family is not drowned out;
* confirmed preferences (for example "no, I do not want references associated").

The result is advisory: the ProactiveEngine still owns every gate. A score only
reorders/suppresses candidates below the floor, it never creates a suggestion.
"""

from __future__ import annotations

import time
from typing import Any, Callable


def _rate(accepted: int, rejected: int) -> float:
    """Smoothed acceptance rate with a neutral prior (Laplace)."""
    return (accepted + 1.0) / (accepted + rejected + 2.0)


class SuggestionScorer:
    def __init__(
        self,
        feedback_provider: Callable[[str], tuple[int, int]],
        prefix_provider: Callable[[], dict[str, dict[str, Any]]] | None = None,
        preference_provider: Callable[[], dict[str, dict[str, Any]]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.feedback_provider = feedback_provider
        self.prefix_provider = prefix_provider
        self.preference_provider = preference_provider
        self.clock = clock

    def score(self, suggestion) -> dict[str, Any]:
        key = str(getattr(suggestion, "key", "") or "")
        prefix = key.split(":", 1)[0] if key else ""
        reasons: list[str] = []

        accepted, rejected = (0, 0)
        if self.feedback_provider is not None:
            try:
                accepted, rejected = self.feedback_provider(key)
            except Exception:  # noqa: BLE001 - scoring must never break a suggestion
                accepted, rejected = 0, 0

        prefix_accepted = prefix_rejected = 0
        if self.prefix_provider is not None and prefix:
            try:
                family = (self.prefix_provider() or {}).get(prefix) or {}
                prefix_accepted = int(family.get("accepted", 0))
                prefix_rejected = int(family.get("rejected", 0))
            except Exception:  # noqa: BLE001
                prefix_accepted = prefix_rejected = 0

        base = float(getattr(suggestion, "confidence", 0.5) or 0.0)
        exact_rate = _rate(accepted, rejected)
        family_rate = _rate(prefix_accepted, prefix_rejected)
        adjust = (exact_rate - 0.5) * 0.24 + (family_rate - 0.5) * 0.16
        if accepted:
            reasons.append(f"aceita {accepted}x")
        if rejected:
            reasons.append(f"rejeitada {rejected}x")
        if prefix_accepted or prefix_rejected:
            reasons.append(f"família {prefix} +{prefix_accepted}/-{prefix_rejected}")

        if rejected >= 3 and rejected > accepted:
            adjust -= 0.15
            reasons.append("rejeições repetidas")
        if prefix_rejected >= 4 and prefix_rejected > prefix_accepted:
            adjust -= 0.08
            reasons.append("família rejeitada com frequência")

        familiarity = accepted + rejected + prefix_accepted + prefix_rejected
        if familiarity:
            adjust += 0.03 * min(familiarity, 5) / 5
            reasons.append(f"histórico {familiarity} interações")

        preference_adjust = self._preference_adjust(key, reasons)
        adjust += preference_adjust

        score = max(0.0, min(1.0, base + adjust))
        return {
            "score": round(score, 3),
            "base": round(base, 3),
            "adjustment": round(adjust, 3),
            "accepted": accepted,
            "rejected": rejected,
            "prefix": prefix,
            "reasons": reasons,
        }

    def _preference_adjust(self, key: str, reasons: list[str]) -> float:
        if self.preference_provider is None:
            return 0.0
        try:
            preferences = self.preference_provider() or {}
        except Exception:  # noqa: BLE001
            return 0.0
        reference = preferences.get("reference_association")
        if reference and reference.get("status") == "confirmed" and key.startswith("semantic:reference"):
            if reference.get("value") == "no":
                reasons.append("preferência: não associar referências")
                return -0.3
            if reference.get("value") == "yes":
                reasons.append("preferência: associar referências")
                return 0.06
        return 0.0
