"""Document awareness: the type of document in focus, from its name only."""

from __future__ import annotations

from ..models import Fact
from . import ContextSource, SourceInput
from .window import _extension

TYPE_BY_EXTENSION = {
    "py": "código", "rs": "código", "ts": "código", "tsx": "código", "js": "código",
    "go": "código", "c": "código", "cpp": "código", "java": "código", "lua": "código",
    "md": "documentação", "txt": "documentação", "rst": "documentação",
    "toml": "configuração", "yaml": "configuração", "yml": "configuração", "json": "configuração",
    "pdf": "leitura", "epub": "leitura", "djvu": "leitura",
    "sql": "dados", "csv": "dados",
    "png": "imagem", "jpg": "imagem", "svg": "imagem",
}

TECH_BY_EXTENSION = {
    "py": "Python", "rs": "Rust", "ts": "TypeScript", "tsx": "TypeScript",
    "js": "JavaScript", "jsx": "JavaScript", "go": "Go", "java": "Java",
    "c": "C", "h": "C", "cpp": "C++", "hpp": "C++", "cs": "C#", "rb": "Ruby",
    "lua": "Lua", "ex": "Elixir", "zig": "Zig", "sh": "Shell",
}


class DocumentSource(ContextSource):
    name = "document"
    description = "Tipo e nome do documento em foco (código, documentação, configuração)"
    privacy = "Apenas o nome/extensão que já aparece no título; nenhum conteúdo é lido."

    def collect(self, data: SourceInput) -> list[Fact]:
        facts: list[Fact] = []
        for fact in data.shared:
            if fact.get("kind") == "document":
                facts.append(Fact(
                    "document", str(fact.get("name") or "documento"), self.name,
                    "compartilhado pelo usuário", 0.9,
                ))
        current = data.state.current
        title = data.context.window_title if data.context and data.context.window_title else (current.title if current else "")
        from .window import _filename

        filename = _filename(title or "")
        if not filename:
            return facts
        extension = _extension(filename)
        doc_type = TYPE_BY_EXTENSION.get(extension, "arquivo")
        facts.append(Fact(
            "document", filename, self.name, f"tipo:{doc_type} ({extension or 'sem extensão'})", 0.78,
            meta={"type": doc_type, "extension": extension},
        ))
        technology = TECH_BY_EXTENSION.get(extension)
        if technology:
            facts.append(Fact("technology", technology, self.name, f"extensão:{extension}", 0.7))
        return facts
