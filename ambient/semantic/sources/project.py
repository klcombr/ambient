"""Project awareness: names, technologies and git metadata of authorized roots.

Only directories listed in ``[semantic] project_roots`` are ever touched. From a
project we read metadata (name, manifest names, git branch, README title up to
``max_file_bytes``); document bodies are never stored.
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ...config import SemanticConfig
from ..models import Fact
from . import ContextSource, SourceInput

log = logging.getLogger("ambient.semantic.project")

MANIFESTS = {
    "pyproject.toml": "Python",
    "setup.py": "Python",
    "requirements.txt": "Python",
    "package.json": "JavaScript",
    "tsconfig.json": "TypeScript",
    "Cargo.toml": "Rust",
    "go.mod": "Go",
    "pom.xml": "Java",
    "build.gradle": "Java",
    "Gemfile": "Ruby",
    "composer.json": "PHP",
    "Makefile": "Make",
    "flake.nix": "Nix",
    "docker-compose.yml": "Docker",
    "Dockerfile": "Docker",
}

EXTENSIONS = {
    ".py": "Python", ".rs": "Rust", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".js": "JavaScript", ".jsx": "JavaScript", ".go": "Go", ".java": "Java",
    ".kt": "Kotlin", ".c": "C", ".h": "C", ".cpp": "C++", ".hpp": "C++",
    ".cs": "C#", ".rb": "Ruby", ".lua": "Lua", ".ex": "Elixir", ".exs": "Elixir",
    ".zig": "Zig", ".sh": "Shell", ".toml": "TOML", ".md": "Markdown",
    ".html": "HTML", ".css": "CSS", ".sql": "SQL",
}

SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__", "target", "dist", "build", ".cache"}


def root_paths(config: SemanticConfig) -> list[Path]:
    roots: list[Path] = []
    for raw in config.project_roots:
        if not isinstance(raw, str) or not raw.strip():
            continue
        path = Path(os.path.expandvars(raw)).expanduser()
        if path.is_dir():
            roots.append(path.resolve())
    return roots


@dataclass
class ProjectInfo:
    name: str
    path: str
    technologies: list[str] = field(default_factory=list)
    branch: str = ""
    readme_title: str = ""
    has_todo: bool = False
    modified_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "technologies": list(self.technologies),
            "branch": self.branch,
            "readme_title": self.readme_title,
            "has_todo": self.has_todo,
            "modified_at": self.modified_at,
        }


class ProjectIndex:
    """Shallow, cached scan of the authorized roots (no recursive content reads)."""

    def __init__(self, config: SemanticConfig, clock: Callable[[], float] = time.time, max_depth: int = 2) -> None:
        self.config = config
        self.clock = clock
        self.max_depth = max_depth
        self._cache: list[ProjectInfo] = []
        self._at = 0.0
        self._ttl = 120.0
        self.last_scan_error = ""

    # -- discovery --------------------------------------------------------
    def roots(self) -> list[Path]:
        return root_paths(self.config)

    def _looks_like_project(self, path: Path) -> bool:
        try:
            if (path / ".git").exists():
                return True
            names = {entry.name for entry in path.iterdir() if entry.is_file()}
        except OSError:
            return False
        return bool(names & set(MANIFESTS)) or "README.md" in names

    def _walk(self, root: Path, depth: int) -> list[Path]:
        if depth <= 0:
            return []
        try:
            entries = [entry for entry in root.iterdir() if entry.is_dir() and not entry.name.startswith(".")]
        except OSError:
            return []
        found: list[Path] = []
        for entry in entries:
            if entry.name in SKIP_DIRS:
                continue
            if self._looks_like_project(entry):
                found.append(entry)
            else:
                found.extend(self._walk(entry, depth - 1))
        return found

    def refresh(self, force: bool = False) -> list[ProjectInfo]:
        now = self.clock()
        if not force and self._cache and now - self._at < self._ttl:
            return self._cache
        paths: list[Path] = []
        for root in self.roots():
            if self._looks_like_project(root):
                paths.append(root)
            paths.extend(self._walk(root, self.max_depth))
        seen: set[str] = set()
        projects: list[ProjectInfo] = []
        for path in paths:
            resolved = str(path)
            if resolved in seen:
                continue
            seen.add(resolved)
            try:
                projects.append(self.describe(path))
            except OSError as exc:
                self.last_scan_error = str(exc)
        projects.sort(key=lambda item: item.modified_at, reverse=True)
        self._cache = projects[:60]
        self._at = now
        return self._cache

    # -- per-project metadata --------------------------------------------
    def _read_text(self, path: Path) -> str:
        try:
            with path.open("rb") as handle:
                raw = handle.read(min(self.config.max_file_bytes, 65536))
        except OSError:
            return ""
        return raw.decode("utf-8", "replace")

    def describe(self, path: Path) -> ProjectInfo:
        name = path.name
        technologies: list[str] = []
        try:
            top = [entry for entry in path.iterdir() if entry.is_file()]
        except OSError:
            top = []
        top_names = {entry.name for entry in top}
        for manifest, technology in MANIFESTS.items():
            if manifest in top_names and technology not in technologies:
                technologies.append(technology)
        # a shallow extension census, capped so a huge repo cannot slow us down
        counts: dict[str, int] = {}
        try:
            for entry in path.iterdir():
                if entry.is_file() and entry.suffix in EXTENSIONS:
                    counts[EXTENSIONS[entry.suffix]] = counts.get(EXTENSIONS[entry.suffix], 0) + 1
        except OSError:
            pass
        if counts:
            dominant = max(counts, key=lambda key: counts[key])
            if dominant not in technologies:
                technologies.append(dominant)

        branch = ""
        head = path / ".git" / "HEAD"
        if head.is_file():
            text = self._read_text(head).strip()
            if text.startswith("ref:"):
                branch = text.rsplit("/", 1)[-1]
        readme_title = ""
        for candidate in ("README.md", "README.rst", "README.txt"):
            readme = path / candidate
            if readme.is_file():
                for line in self._read_text(readme).splitlines():
                    stripped = line.strip()
                    if stripped.startswith("#"):
                        readme_title = stripped.lstrip("#").strip()[:120]
                        break
                break
        try:
            modified_at = path.stat().st_mtime
        except OSError:
            modified_at = 0.0
        return ProjectInfo(
            name=name,
            path=str(path),
            technologies=technologies[:6],
            branch=branch,
            readme_title=readme_title,
            has_todo=(path / "TODO.md").is_file() or (path / "TODO").is_file(),
            modified_at=modified_at,
        )

    def by_name(self, name: str) -> ProjectInfo | None:
        target = name.strip().lower()
        if not target:
            return None
        for project in self.refresh():
            if project.name.lower() == target:
                return project
        return None

    def match_title(self, title: str) -> ProjectInfo | None:
        """Longest project name appearing as a word inside an in-memory title."""
        if not title:
            return None
        lowered = title.lower()
        best: ProjectInfo | None = None
        for project in self.refresh():
            needle = project.name.lower()
            if len(needle) < 3:
                continue
            if re.search(rf"(?<![\w-]){re.escape(needle)}(?![\w-])", lowered):
                if best is None or len(project.name) > len(best.name):
                    best = project
        return best

    def from_path(self, raw: str) -> ProjectInfo | None:
        try:
            candidate = Path(raw).expanduser()
        except (OSError, ValueError):
            return None
        if not candidate.is_dir():
            return None
        resolved = candidate.resolve()
        for root in self.roots():
            try:
                resolved.relative_to(root)
            except ValueError:
                continue
            info = self.describe(resolved)
            self._cache = [info] + [p for p in self._cache if p.path != info.path]
            return info
        return None


class ProjectSource(ContextSource):
    name = "project"
    description = "Projetos autorizados: nome, tecnologias, branch git, README e TODO.md"
    privacy = "Lê apenas metadados dos diretórios configurados em semantinc.project_roots; nunca conteúdo de documentos."

    def __init__(self, index: ProjectIndex, enabled: bool = True) -> None:
        super().__init__(enabled)
        self.index = index

    def available(self) -> tuple[bool, str]:
        roots = self.index.roots()
        if not roots:
            return False, "nenhum diretório de projetos autorizado (semantic.project_roots)"
        return True, f"{len(roots)} diretório(s) autorizado(s)"

    def collect(self, data: SourceInput) -> list[Fact]:
        title = ""
        app = ""
        if data.context is not None:
            title = data.context.window_title or ""
            app = data.context.app or ""
        elif data.state.current is not None:
            title = data.state.current.title
            app = data.state.current.app_class
        facts: list[Fact] = []
        project = self.index.match_title(title)
        if project is None:
            return facts
        facts.append(Fact(
            kind="project",
            value=project.name,
            source=self.name,
            evidence=f"projeto:{project.name} (título da janela)",
            confidence=0.85,
            meta={"path": project.path, "branch": project.branch, "title": project.readme_title},
        ))
        for technology in project.technologies:
            facts.append(Fact(
                kind="technology",
                value=technology,
                source=self.name,
                evidence=f"tech:{technology} ({project.name})",
                confidence=0.8,
            ))
        if project.branch:
            facts.append(Fact(
                kind="entity",
                value=f"branch {project.branch}",
                source=self.name,
                evidence=f"git:{project.branch}",
                confidence=0.9,
                meta={"branch": project.branch},
            ))
        if app:
            facts.append(Fact(
                kind="project_app",
                value=app,
                source=self.name,
                evidence=f"app:{app}→{project.name}",
                confidence=0.75,
            ))
        return facts

    def stats(self) -> dict[str, Any]:
        data = super().stats()
        projects = self.index.refresh()
        data["projects"] = [project.to_dict() for project in projects[:8]]
        data["roots"] = [str(root) for root in self.index.roots()]
        data["last_error"] = self.index.last_scan_error
        return data
