"""Shared data contracts between modules.

All cross-module values are dataclasses defined here so that context,
interpreter, memory, intelligence, proactive and actions never need to import
one another.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

DecisionKind = Literal["IGNORE", "SUGGEST", "ASK", "ACT"]
RiskLevel = Literal["low", "medium", "high"]


def now() -> float:
    return time.time()


@dataclass
class WindowInfo:
    address: str
    app_class: str
    title: str
    pid: int = 0
    workspace: str = ""
    monitor: str = ""
    xwayland: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WindowInfo":
        return cls(
            address=str(data.get("address", "")),
            app_class=str(data.get("app_class") or data.get("class") or ""),
            title=str(data.get("title", "")),
            pid=int(data.get("pid") or 0),
            workspace=str(data.get("workspace", "")),
            monitor=str(data.get("monitor", "")),
            xwayland=bool(data.get("xwayland", False)),
        )


@dataclass
class AppSession:
    """Continuous span of focus on one window."""

    app_class: str
    title: str
    address: str
    started_at: float
    last_seen: float
    switches: int = 0

    @property
    def duration(self) -> float:
        return max(0.0, self.last_seen - self.started_at)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["duration"] = round(self.duration, 1)
        return data


@dataclass
class ActivityContext:
    """Interpreted state of the user's work, with explicit confidence."""

    category: str                       # e.g. "coding", "studying", "unknown"
    label: str                          # human-readable summary
    confidence: float                   # 0..1 — inference, never a fact
    app: str = ""                       # foreground application class
    apps: list[str] = field(default_factory=list)
    window_title: str = ""
    evidence: list[str] = field(default_factory=list)
    since: float = field(default_factory=now)
    updated_at: float = field(default_factory=now)

    def key(self) -> str:
        return f"{self.category}:{self.app}:{','.join(sorted(self.apps))}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MemoryRecord:
    """A persisted observation (fact we saw) or inference (what we think)."""

    kind: Literal["observation", "inference", "preference", "project", "context"]
    category: str
    key: str
    value: str
    confidence: float = 1.0
    source: str = "ambient"
    tags: list[str] = field(default_factory=list)
    ttl_seconds: int | None = None
    id: int | None = None
    fingerprint: str = ""
    created_at: float = 0.0          # 0 -> filled with the store's clock on insert
    updated_at: float = 0.0
    hits: int = 0

    @property
    def expires_at(self) -> float | None:
        return None if self.ttl_seconds is None else self.created_at + self.ttl_seconds

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["expires_at"] = self.expires_at
        return data


@dataclass
class ActionRequest:
    tool: str
    params: dict[str, Any]
    reason: str = ""
    risk: RiskLevel = "low"
    requires_confirmation: bool = True
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: float = field(default_factory=now)
    status: Literal["pending", "approved", "rejected", "completed", "failed"] = "pending"
    result: dict[str, Any] | None = None
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Suggestion:
    key: str                    # dedupe key, e.g. "context:studying:note-app"
    title: str
    body: str
    category: str
    confidence: float = 0.5
    source: str = "rules"       # "rules" | "pattern" | provider name
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: float = field(default_factory=now)
    expires_at: float | None = None
    dismissed: bool = False
    action: ActionRequest | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["action"] = self.action.to_dict() if self.action else None
        return data


@dataclass
class Decision:
    kind: DecisionKind
    rationale: str
    confidence: float = 0.0
    suggestion: Suggestion | None = None
    question: str = ""
    action: ActionRequest | None = None
    provider: str = "local"
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "rationale": self.rationale,
            "confidence": round(self.confidence, 3),
            "suggestion": self.suggestion.to_dict() if self.suggestion else None,
            "question": self.question,
            "action": self.action.to_dict() if self.action else None,
            "provider": self.provider,
            "latency_ms": round(self.latency_ms, 1),
        }


@dataclass
class Pattern:
    """A learned regularity. Only `reliable` patterns may drive suggestions."""

    kind: Literal["sequence", "temporal", "context"]
    key: str
    description: str
    confidence: float
    support_days: int
    occurrences: int
    apps: list[str] = field(default_factory=list)
    hour: int | None = None
    category: str = ""
    reliable: bool = False
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Prediction:
    """An estimated next need. Advisory only; never executes anything."""

    next_app: str
    category: str
    label: str
    confidence: float
    rationale: str
    pattern_key: str
    already_open: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
