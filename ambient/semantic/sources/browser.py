"""Browser awareness: page topic from the title, domain only when shared.

Domains are intentionally *not* derived from titles: a title alone cannot prove
a domain, and guessing one would be recording browsing history. The user can
share a URL explicitly (see ``explicit.py``), which yields a real domain.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from ..models import Fact
from . import ContextSource, SourceInput

BROWSER_CLASSES = (
    "brave", "firefox", "chromium", "chrome", "zen", "vivaldi",
    "qutebrowser", "epiphany", "librewolf", "floorp", "waterfox",
)

REFERENCE_MARKERS = (
    "docs", "documentation", "readthedocs", "developer.mozilla", "github",
    "stackoverflow", "stack exchange", "manual", "reference", "api",
    "wiki", "rfc", "crates.io", "npmjs", "pypi", "arxiv",
)


def is_browser(app_class: str) -> bool:
    lowered = (app_class or "").lower()
    return any(token in lowered for token in BROWSER_CLASSES)


def looks_like_reference(title: str) -> bool:
    lowered = (title or "").lower()
    return any(marker in lowered for marker in REFERENCE_MARKERS)


class BrowserSource(ContextSource):
    name = "browser"
    description = "Navegador ativo: tópico da página; domínio apenas se compartilhado"
    privacy = "Não lê histórico nem URL da barra; domínio só entra com compartilhamento explícito."

    def collect(self, data: SourceInput) -> list[Fact]:
        facts: list[Fact] = []
        app = data.context.app if data.context else (data.state.current.app_class if data.state.current else "")
        title = (
            data.context.window_title if data.context and data.context.window_title
            else (data.state.current.title if data.state.current else "")
        )
        for shared in data.shared:
            domain = str(shared.get("domain") or "")
            if domain:
                facts.append(Fact("entity", f"domínio {domain}", self.name, f"compartilhado:{domain}", 0.9, meta={"domain": domain}))
        if not is_browser(app):
            return facts
        topic = _topic(title)
        if topic:
            facts.append(Fact("entity", f"página: {topic}", self.name, f"título:{topic[:60]}", 0.6, fact=True))
        if looks_like_reference(title):
            facts.append(Fact(
                kind="reference",
                value=topic or title[:80],
                source=self.name,
                evidence="referência técnica aberta no navegador",
                confidence=0.7,
                fact=False,
                meta={"topic": topic},
            ))
        return facts


def _topic(title: str) -> str:
    if not title:
        return ""
    cleaned = re.sub(r"\s+[—|-]\s+(brave|firefox|chromium|chrome|zen|vivaldi|librewolf|floorp)\b.*$", "", title, flags=re.I)
    cleaned = re.sub(r"^\(\d+\)\s*", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:100]


def shared_domain(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""
