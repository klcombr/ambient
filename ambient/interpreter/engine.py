"""Context Interpreter: raw window facts -> labelled activity with confidence.

Deliberately deterministic and local. Every output carries `evidence` strings
and a confidence value: an inference is never presented as a fact.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable

from ..context.engine import WindowState
from ..models import ActivityContext

CATEGORY_LABELS = {
    "coding": "Desenvolvimento de software",
    "terminal": "Trabalho em terminal",
    "browsing": "Navegação / pesquisa",
    "study": "Estudo e leitura",
    "notes": "Anotações",
    "communication": "Comunicação",
    "media": "Mídia e entretenimento",
    "design": "Design e criação visual",
    "office": "Documentos e escritório",
    "unknown": "Atividade não identificada",
}

# (substring of app class, category)
APP_RULES: list[tuple[tuple[str, ...], str]] = [
    (("code", "codium", "cursor", "zed", "sublime", "jetbrains", "pycharm", "webstorm",
      "idea", "clion", "goland", "rustrover", "android-studio", "neovide", "emacs"), "coding"),
    (("kitty", "alacritty", "foot", "wezterm", "ghostty", "konsole", "xterm", "tmux",
      "uranium", "blackbox"), "terminal"),
    (("brave", "firefox", "chromium", "chrome", "zen", "vivaldi", "qutebrowser", "epiphany",
      "librewolf", "floorp"), "browsing"),
    (("zathura", "evince", "okular", "mupdf", "sioyek", "foliate", "calibre", "papers"), "study"),
    (("obsidian", "logseq", "joplin", "notion", "xournalpp", "notes", "anytype"), "notes"),
    (("discord", "element", "telegram", "signal", "slack", "thunderbird", "whatsapp",
      "teams", "zoom", "telegram-desktop"), "communication"),
    (("mpv", "vlc", "spotify", "celluloid", "rhythmbox", "amberol", "spotify-client"), "media"),
    (("gimp", "inkscape", "krita", "blender", "figma", "penpot", "darktable"), "design"),
    (("libreoffice", "onlyoffice", "soffice", "wps", "zathura-djvu"), "office"),
]

# (regex on title, category, evidence tag, weight)
TITLE_RULES: list[tuple[str, str, str, float]] = [
    (r"\.(py|rs|ts|tsx|js|jsx|go|java|kt|c|h|hpp|cpp|cs|rb|lua|ex|exs|zig|sh)\b",
     "coding", "title:source-file", 2.0),
    # Config/markdown files are work, but weaker evidence than source code.
    (r"\.(toml|yaml|yml|json|ini|conf|cfg)\b", "coding", "title:config-file", 0.9),
    (r"\.md\b|\breadme\b", "notes", "title:markdown", 0.8),
    (r"\b(nvim|neovim|vim|helix|emacs|pytest|cargo|cmake|git|npm|pnpm)\b",
     "coding", "title:dev-tool", 1.2),
    (r"(github|gitlab|stackoverflow|developer\.mozilla|docs\.|readthedocs|docs\.python|doc\.rust-lang|crates\.io|npmjs)",
     "coding", "title:dev-docs", 1.6),
    (r"\b(pdf|epub|djvu)\b|chapter|cap[ií]tulo|lecture|aula", "study", "title:reading", 1.6),
    (r"(arxiv|scholar|paper|coursera|udemy|khan academy|classroom|notion\.so)",
     "study", "title:learning", 1.5),
    (r"youtube|netflix|twitch|prime video|spotify|music", "media", "title:media", 2.0),
    (r"gmail|outlook|mail|slack|discord|telegram|whatsapp", "communication", "title:messaging", 1.8),
]

STUDY_APPS = {"study", "notes"}
DEV_APPS = {"coding", "terminal"}

# Word-boundary detection for "a reference was open", used by the decision rules.
# Substring matching here used to turn words like "capital" into an API reference.
_REFERENCE_PATTERN = re.compile(
    r"\b(docs?|documentation|github|gitlab|stackoverflow|readthedocs|man\s?page|manual|reference)\b"
    r"|\bapi\s+(docs?|reference)\b",
    re.IGNORECASE,
)


def reference_signal(title: str) -> bool:
    """True when a window title looks like technical documentation."""
    return bool(title) and bool(_REFERENCE_PATTERN.search(title))

CONTEXT_LABELS = {
    "coding": "Desenvolvendo software",
    "terminal": "Operando o terminal",
    "browsing": "Pesquisando na web",
    "study": "Estudando",
    "notes": "Escrevendo anotações",
    "communication": "Em comunicação",
    "media": "Consumindo mídia",
    "design": "Criando design",
    "office": "Editando documentos",
    "unknown": "Atividade incerta",
}


@dataclass
class _Candidate:
    category: str
    score: float
    evidence: list[str]


def app_category(app_class: str) -> str:
    app = app_class.lower()
    for needles, category in APP_RULES:
        if any(needle in app for needle in needles):
            return category
    return "unknown"


def _title_category(title: str) -> tuple[str | None, str, float]:
    lowered = title.lower()
    best: tuple[str | None, str, float] = (None, "", 0.0)
    for pattern, category, tag, weight in TITLE_RULES:
        if re.search(pattern, lowered) and weight > best[2]:
            best = (category, tag, weight)
    return best


class ContextInterpreter:
    """Weighted evidence scoring over the recent focus window."""

    RECENCY_WEIGHTS = (3.0, 2.2, 1.6, 1.1, 0.8, 0.6)   # current window first

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock

    def interpret(self, state: WindowState) -> ActivityContext:
        candidates: dict[str, _Candidate] = {}

        def add(category: str, score: float, evidence: str) -> None:
            bucket = candidates.setdefault(category, _Candidate(category, 0.0, []))
            bucket.score += score
            if evidence not in bucket.evidence:
                bucket.evidence.append(evidence)

        recent: list[tuple[str, str]] = [(item["app"], item["title"]) for item in state.history[-6:]]
        if state.current is not None:
            # history already contains the current window; avoid double counting
            if not recent or recent[-1][0] != state.current.app_class or recent[-1][1] != state.current.title:
                recent.append((state.current.app_class, state.current.title))

        ordered = list(reversed(recent))   # newest first
        for index, (app, title) in enumerate(ordered):
            weight = self.RECENCY_WEIGHTS[index] if index < len(self.RECENCY_WEIGHTS) else 0.4
            category = app_category(app)
            add(category, weight, f"app:{app}")
            title_category, tag, title_weight = _title_category(title)
            if title_category:
                add(title_category, title_weight * (0.6 if index else 1.0), tag)

        # Cross-application sequence inference (study + notes, coding + docs).
        categories = {name for name, cand in candidates.items() if cand.score >= 1.0}
        if {"study", "notes"} <= categories:
            add("study", 2.0, "sequence:reading+notes")
        if {"coding"} <= categories and {"browsing", "terminal"} & categories:
            add("coding", 1.0, "sequence:code+reference")
        if state.switch_count_10m >= 8 and len(categories) > 1:
            if "coding" in categories:
                add("coding", 0.5, "behavior:frequent-switching")

        if not candidates:
            return self._unknown(state)

        ranked = sorted(candidates.values(), key=lambda c: c.score, reverse=True)
        winner = ranked[0]
        total = sum(c.score for c in ranked)
        share = winner.score / total if total else 0.0
        evidence_strength = min(1.0, len(winner.evidence) / 3.0)
        confidence = 0.25 + 0.45 * share + 0.25 * evidence_strength
        if state.session and state.session.duration >= 120:
            confidence += 0.05
        confidence = max(0.15, min(0.92, confidence))
        if winner.category == "unknown":
            confidence = min(confidence, 0.15)

        apps = sorted({app for app, _ in recent}) or ([state.current.app_class] if state.current else [])
        label = CONTEXT_LABELS.get(winner.category, CATEGORY_LABELS["unknown"])
        if winner.category == "coding" and state.session:
            label = "Desenvolvendo software"
        return ActivityContext(
            category=winner.category,
            label=label,
            confidence=round(confidence, 3),
            app=state.current.app_class if state.current else "",
            apps=apps,
            window_title=state.current.title if state.current else "",
            evidence=winner.evidence,
            since=(state.session.started_at if state.session else self.clock()),
            updated_at=self.clock(),
        )

    def _unknown(self, state: WindowState) -> ActivityContext:
        app = state.current.app_class if state.current else ""
        return ActivityContext(
            category="unknown",
            label=CATEGORY_LABELS["unknown"],
            confidence=0.1,
            app=app,
            apps=[app] if app else [],
            window_title=state.current.title if state.current else "",
            evidence=[f"app:{app}"] if app else [],
            updated_at=self.clock(),
        )
