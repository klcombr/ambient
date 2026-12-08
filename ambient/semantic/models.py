"""Shared semantic data contracts (facts are separated from inferences)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Fact:
    """One statement contributed by one source.

    ``fact=True`` means it was observed (app class, file name, git branch);
    ``fact=False`` means a source inferred it (activity category, intent).
    """

    kind: str               # app | activity | intent | project | technology | document | reference
    value: str
    source: str             # window | project | document | browser | explicit
    evidence: str
    confidence: float = 0.6
    fact: bool = True
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SemanticContext:
    """What the user is doing, with evidence and confidence — never a claim."""

    activity: str
    intent: str
    project: str
    application: str
    category: str
    technologies: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    inferences: list[str] = field(default_factory=list)
    source_types: list[str] = field(default_factory=list)
    confidence: float = 0.0
    timestamp: float = 0.0
    branch: str = ""
    reference: str = ""
    shared: bool = False
    project_gap_days: float = 0.0
    base_category: str = ""

    def key(self) -> str:
        return f"{self.category}:{self.project}:{self.activity}:{','.join(self.technologies)}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
