"""Explicit context sharing: the user says what matters.

Accepted kinds: ``text`` (selected text), ``project`` (project name), ``file``
(path), ``url``. Everything stays local; nothing is forwarded anywhere.
"""

from __future__ import annotations

import re
from pathlib import Path

from ...config import SemanticConfig
from ..models import Fact
from . import ContextSource, SourceInput
from .browser import shared_domain

TECH_KEYWORDS = {
    "python": "Python", "rust": "Rust", "javascript": "JavaScript", "typescript": "TypeScript",
    "react": "React", "vue": "Vue", "svelte": "Svelte", "django": "Django", "flask": "Flask",
    "fastapi": "FastAPI", "sqlite": "SQLite", "postgres": "PostgreSQL", "docker": "Docker",
    "kubernetes": "Kubernetes", "linux": "Linux", "wayland": "Wayland", "hyprland": "Hyprland",
    "asyncio": "asyncio", "pytest": "pytest", "git": "Git",
}

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}


class ExplicitSource(ContextSource):
    name = "explicit"
    description = "Contexto enviado por você: texto, projeto, arquivo ou URL"
    privacy = "Só processa o que você compartilha; arquivos são lidos até o limite configurado."

    def __init__(self, config: SemanticConfig, enabled: bool = True) -> None:
        super().__init__(enabled)
        self.config = config

    def available(self) -> tuple[bool, str]:
        return True, "pronto para receber contexto"

    def collect(self, data: SourceInput) -> list[Fact]:
        facts: list[Fact] = []
        for item in data.shared[-6:]:
            kind = str(item.get("kind") or "text")
            age_penalty = 0.05 if item.get("stale") else 0.0
            if kind == "project":
                name = str(item.get("name") or "").strip()
                if name:
                    facts.append(Fact("project", name, self.name, f"compartilhado:projeto {name}", 0.95 - age_penalty))
            elif kind == "text":
                text = str(item.get("text") or "")
                if not text:
                    continue
                facts.append(Fact(
                    "entity", _summarize(text), self.name,
                    f"texto compartilhado ({len(text)} caracteres)", 0.8 - age_penalty,
                    meta={"shared_text": True},
                ))
                for word, technology in TECH_KEYWORDS.items():
                    if re.search(rf"\b{re.escape(word)}\b", text, flags=re.I):
                        facts.append(Fact("technology", technology, self.name, f"texto citou {technology}", 0.7 - age_penalty))
                activity = _activity_from_text(text)
                if activity:
                    facts.append(Fact("activity", activity, self.name, "texto compartilhado descreve a atividade", 0.65 - age_penalty, fact=False))
            elif kind == "file":
                path = Path(str(item.get("path") or "")).expanduser()
                facts.append(Fact("document", path.name, self.name, f"arquivo compartilhado: {path.name}", 0.9 - age_penalty))
                if path.suffix.lower() in IMAGE_SUFFIXES:
                    facts.append(Fact(
                        "entity", f"imagem {path.name}", self.name,
                        "imagem compartilhada (sem captura de tela)", 0.85,
                    ))
            elif kind == "url":
                url = str(item.get("url") or "")
                domain = shared_domain(url)
                if domain:
                    facts.append(Fact("entity", f"referência {domain}", self.name, f"url compartilhada:{domain}", 0.9 - age_penalty))
                    facts.append(Fact("reference", domain, self.name, f"referência:{domain}", 0.85, meta={"domain": domain}))
        return facts

    def read_shared_file(self, raw_path: str) -> dict:
        """Read a shared text file up to ``max_file_bytes``; images only get metadata."""
        path = Path(raw_path).expanduser()
        if not path.is_file():
            raise ValueError("arquivo não encontrado")
        if path.suffix.lower() in IMAGE_SUFFIXES:
            return {"kind": "file", "path": str(path), "name": path.name, "image": True, "text": ""}
        try:
            raw = path.open("rb").read(self.config.max_file_bytes)
        except OSError as exc:
            raise ValueError(f"não foi possível ler o arquivo: {exc}") from exc
        return {
            "kind": "file",
            "path": str(path),
            "name": path.name,
            "image": False,
            "text": raw.decode("utf-8", "replace"),
        }


def _summarize(text: str, limit: int = 160) -> str:
    collapsed = re.sub(r"\s+", " ", text).strip()
    return collapsed[:limit]


def _activity_from_text(text: str) -> str:
    lowered = text.lower()
    if any(word in lowered for word in ("erro", "error", "traceback", "bug", "falha")):
        return "investigação de erro"
    if any(word in lowered for word in ("test", "pytest", "coverage")):
        return "escrita de testes"
    if any(word in lowered for word in ("refator", "refactor", "renomear")):
        return "refatoração"
    if any(word in lowered for word in ("documenta", "readme", "docs")):
        return "documentação"
    return ""
