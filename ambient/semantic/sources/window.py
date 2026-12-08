"""Window metadata source: the only always-on provider."""

from __future__ import annotations

import re

from ...interpreter.engine import CATEGORY_LABELS
from ..models import Fact
from . import ContextSource, SourceInput

ACTIVITY_HINTS = {
    "coding": "desenvolvimento de software",
    "terminal": "trabalho em terminal",
    "browsing": "pesquisa na web",
    "study": "estudo e leitura",
    "notes": "anotações",
    "communication": "comunicação",
    "media": "consumo de mídia",
    "design": "design",
    "office": "documentos",
}


class WindowSource(ContextSource):
    name = "window"
    description = "Aplicativo ativo, título e categoria inferida da janela"
    privacy = "Títulos vivem apenas em memória durante a sessão; nunca são gravados no banco."

    def available(self) -> tuple[bool, str]:
        return True, "sempre disponível"

    def collect(self, data: SourceInput) -> list[Fact]:
        facts: list[Fact] = []
        context = data.context
        window = data.state.current
        app = (context.app if context and context.app else (window.app_class if window else "")) or ""
        title = (context.window_title if context and context.window_title else (window.title if window else "")) or ""
        if not app and not title:
            return facts
        if app:
            facts.append(Fact("app", app, self.name, f"app:{app}", 0.95))
        if context is not None:
            hint = ACTIVITY_HINTS.get(context.category, context.category)
            facts.append(Fact(
                kind="activity",
                value=hint,
                source=self.name,
                evidence=f"inferência:{context.category} ({context.confidence:.2f})",
                confidence=float(context.confidence),
                fact=False,
                meta={"category": context.category, "label": CATEGORY_LABELS.get(context.category, hint)},
            ))
        # A file name in the title is observed metadata, not document content.
        filename = _filename(title)
        if filename:
            facts.append(Fact(
                "document", filename, self.name, f"arquivo:{filename}", 0.8,
                meta={"extension": _extension(filename), "title": title},
            ))
        return facts


def _filename(title: str) -> str:
    match = re.search(r"([\w.\-]{1,80}\.(?:py|rs|ts|tsx|js|jsx|go|java|kt|c|h|hpp|cpp|cs|rb|lua|ex|exs|zig|sh|toml|yaml|yml|json|md|txt|css|html|sql))", title)
    return match.group(1) if match else ""


def _extension(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
