import tempfile
import unittest
from pathlib import Path

from ambient.config import Config, SemanticConfig
from ambient.context.engine import WindowState
from ambient.events import EventBus
from ambient.memory.engine import MemoryEngine
from ambient.memory.store import MemoryStore
from ambient.models import ActivityContext, AppSession, WindowInfo
from ambient.semantic.engine import SemanticEngine
from ambient.semantic.graph import ContextGraph
from ambient.semantic.interpreter import SemanticInterpreter
from ambient.semantic.models import Fact
from ambient.semantic.sources import ContextSource, SourceInput, SourceRegistry
from ambient.semantic.sources.browser import BrowserSource, is_browser, looks_like_reference
from ambient.semantic.sources.document import DocumentSource
from ambient.semantic.sources.explicit import ExplicitSource
from ambient.semantic.sources.project import ProjectIndex
from ambient.semantic.sources.window import WindowSource


def make_project(root: Path, name="ambient") -> Path:
    project = root / name
    (project / ".git").mkdir(parents=True)
    (project / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (project / "pyproject.toml").write_text("[project]\nname='ambient'\n")
    (project / "README.md").write_text("# Ambient\n\ncontexto local\n")
    (project / "TODO.md").write_text("- item\n")
    (project / "core.py").write_text("print('x')\n")
    return project


def window_state(app="code", title="core.py — ambient") -> WindowState:
    window = WindowInfo(address="0x1", app_class=app, title=title)
    return WindowState(
        current=window,
        session=AppSession(app_class=app, title=title, address="0x1", started_at=0.0, last_seen=100.0),
        open_apps=[app],
        history=[{"app": app, "title": title, "ts": 100.0}],
    )


def context(category="coding", app="code", title="core.py — ambient") -> ActivityContext:
    return ActivityContext(
        category=category, label="Desenvolvendo software", confidence=0.82,
        app=app, apps=[app], window_title=title,
    )


class ProjectIndexTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = make_project(self.root)
        self.config = SemanticConfig(project_roots=[str(self.root)])
        self.index = ProjectIndex(self.config)

    def test_describe_reads_metadata_only(self):
        info = self.index.describe(self.project)
        self.assertEqual(info.name, "ambient")
        self.assertIn("Python", info.technologies)
        self.assertEqual(info.branch, "main")
        self.assertEqual(info.readme_title, "Ambient")
        self.assertTrue(info.has_todo)
        self.assertTrue(info.path.endswith("/ambient"))

    def test_match_title_finds_project_and_ignores_unknown(self):
        self.assertEqual(self.index.match_title("core.py — ambient").name, "ambient")
        self.assertIsNone(self.index.match_title("planilha de gastos"))

    def test_roots_are_the_only_authorized_paths(self):
        outside = Path(self.tmp.name).parent / "outside-project"
        self.assertIsNone(self.index.from_path(str(outside)))
        self.assertIsNotNone(self.index.from_path(str(self.project)))

    def test_no_roots_means_no_projects(self):
        index = ProjectIndex(SemanticConfig(project_roots=["/caminho/que/nao/existe"]))
        self.assertEqual(index.refresh(force=True), [])


class SourceTest(unittest.TestCase):
    def test_window_source_reports_app_and_file(self):
        facts = WindowSource().collect(SourceInput(context=context(), state=window_state()))
        kinds = {fact.kind for fact in facts}
        self.assertIn("app", kinds)
        self.assertIn("activity", kinds)
        self.assertIn("document", kinds)
        activity = next(fact for fact in facts if fact.kind == "activity")
        self.assertFalse(activity.fact)     # inference, not a fact
        self.assertEqual(activity.value, "desenvolvimento de software")

    def test_document_source_classifies_type_and_technology(self):
        facts = DocumentSource().collect(SourceInput(context=context(), state=window_state()))
        document = next(fact for fact in facts if fact.kind == "document")
        self.assertEqual(document.value, "core.py")
        self.assertEqual(document.meta["type"], "código")
        self.assertIn("Python", [fact.value for fact in facts if fact.kind == "technology"])

    def test_browser_source_never_invents_a_domain(self):
        facts = BrowserSource().collect(SourceInput(
            context=context(category="browsing", app="brave-browser", title="docs.rs — raft consensus — Brave"),
            state=window_state(app="brave-browser", title="docs.rs — raft consensus — Brave"),
        ))
        self.assertTrue(any(fact.kind == "reference" for fact in facts))
        # The topic stays in memory; no domain entity is ever derived from a title.
        self.assertFalse(any(str(fact.value).startswith("domínio") for fact in facts))
        self.assertTrue(all("domain" not in fact.meta for fact in facts))

    def test_browser_helpers(self):
        self.assertTrue(is_browser("brave-browser"))
        self.assertFalse(is_browser("code"))
        self.assertTrue(looks_like_reference("Developer documentation — Firefox"))
        self.assertFalse(looks_like_reference("Fotos de viagem"))

    def test_explicit_source_derives_technology_and_activity(self):
        shared = [{"kind": "text", "text": "erro de asyncio no python", "at": 0.0}]
        facts = ExplicitSource(SemanticConfig()).collect(SourceInput(context=None, state=window_state(), shared=shared))
        values = [fact.value for fact in facts]
        self.assertIn("Python", values)
        self.assertIn("investigação de erro", values)

    def test_explicit_file_read_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "grande.txt"
            path.write_text("x" * 5000)
            source = ExplicitSource(SemanticConfig(max_file_bytes=100))
            info = source.read_shared_file(str(path))
            self.assertEqual(len(info["text"]), 100)

    def test_registry_respects_disabled_sources(self):
        class Stub(ContextSource):
            name = "stub"

            def collect(self, data):
                return [Fact("app", "x", "stub", "e", 0.9)]

        registry = SourceRegistry([Stub(enabled=False)])
        self.assertEqual(registry.collect(SourceInput(None, window_state())), [])
        self.assertFalse(registry.set_enabled("desconhecida", True))
        self.assertTrue(registry.set_enabled("stub", True))
        self.assertEqual(len(registry.collect(SourceInput(None, window_state()))), 1)


class InterpreterTest(unittest.TestCase):
    def test_combines_facts_with_confidence_and_separation(self):
        facts = [
            Fact("app", "code", "window", "app:code", 0.95),
            Fact("activity", "desenvolvimento de software", "window", "inferência", 0.82,
                 fact=False, meta={"category": "coding", "label": "Desenvolvimento de software"}),
            Fact("document", "core.py", "document", "tipo:código", 0.78, meta={"title": "core.py — ambient"}),
            Fact("technology", "Python", "document", "extensão:py", 0.7),
            Fact("project", "ambient", "project", "projeto:ambient", 0.85, meta={"branch": "main"}),
        ]
        interpreter = SemanticInterpreter(clock=lambda: 1000.0)
        semantic = interpreter.interpret(facts, base_category="coding")
        self.assertIsNotNone(semantic)
        self.assertEqual(semantic.project, "ambient")
        self.assertEqual(semantic.application, "code")
        self.assertEqual(semantic.branch, "main")
        self.assertGreaterEqual(semantic.confidence, 0.45)
        self.assertTrue(semantic.facts)
        self.assertTrue(any("padrão da categoria" in line or "palavra-chave" in line for line in semantic.inferences))
        self.assertIn("project", semantic.source_types)

    def test_refuses_without_enough_evidence(self):
        interpreter = SemanticInterpreter()
        self.assertIsNone(interpreter.interpret([]))
        weak = [Fact("activity", "algo", "window", "e", 0.3, fact=False)]
        self.assertIsNone(interpreter.interpret(weak))

    def test_intent_detects_debugging_from_document_name(self):
        facts = [
            Fact("technology", "Python", "document", "ext", 0.8),
            Fact("document", "test_parser.py", "document", "tipo:código", 0.8, meta={"title": "test_parser.py — app"}),
            Fact("app", "code", "window", "app:code", 0.95),
        ]
        semantic = SemanticInterpreter().interpret(facts, base_category="coding")
        self.assertIsNotNone(semantic)
        self.assertIn("testes", semantic.intent)


class SemanticEngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_project(self.root)
        self.db = self.root / "sem.db"
        self.graph = ContextGraph(self.db)
        self.addCleanup(self.graph.close)
        self.store = MemoryStore(self.db)
        self.addCleanup(self.store.close)
        self.bus = EventBus()
        self.memory = MemoryEngine(self.store, self.bus, Config().memory)
        self.config = SemanticConfig(project_roots=[str(self.root)])
        self.engine = SemanticEngine(self.config, self.graph, memory=self.memory)

    def test_update_identifies_project_technology_and_graph(self):
        semantic = self.engine.update(context(), window_state(), force=True)
        self.assertIsNotNone(semantic)
        self.assertEqual(semantic.project, "ambient")
        self.assertIn("Python", semantic.technologies)
        self.assertEqual(semantic.application, "code")
        self.assertGreaterEqual(semantic.confidence, 0.5)

        graph = self.engine.graph_snapshot()
        names = {node["name"] for node in graph["nodes"]}
        self.assertIn("ambient", names)
        self.assertIn("Python", names)
        relations = {(edge["src"], edge["relation"], edge["dst"]) for edge in graph["edges"]}
        self.assertIn(("project:ambient", "usa", "technology:python"), relations)

    def test_project_is_remembered_without_window_titles(self):
        self.engine.update(context(), window_state(), force=True)
        records = self.memory.recall("ambient", limit=10)
        projects = [record for record in records if record.kind == "project"]
        self.assertTrue(projects)
        serialized = " ".join(record.value for record in self.store.search(limit=50))
        self.assertNotIn("core.py — ambient", serialized)

    def test_shared_context_changes_the_description(self):
        self.engine.update(context(), window_state(), force=True)
        result = self.engine.share("text", {"text": "preciso corrigir um erro de asyncio no python"})
        self.assertTrue(result["accepted"])
        semantic = self.engine.update(context(), window_state(), force=True)
        self.assertIsNotNone(semantic)
        self.assertTrue(semantic.shared)
        self.assertTrue(any(item["kind"] == "text" for item in self.engine.shared_items()))

    def test_share_rejects_invalid_input(self):
        with self.assertRaises(ValueError):
            self.engine.share("text", {"text": "  "})
        with self.assertRaises(ValueError):
            self.engine.share("url", {"url": "file:///etc/passwd"})
        with self.assertRaises(ValueError):
            self.engine.share("desconhecido", {})

    def test_sources_can_be_disabled_individually(self):
        sources = self.engine.set_source_enabled("project", False)
        project = next(item for item in sources if item["name"] == "project")
        self.assertFalse(project["enabled"])
        self.assertNotIn("project", self.config.sources)
        semantic = self.engine.update(context(), window_state(), force=True)
        if semantic is not None:
            self.assertEqual(semantic.project, "")
        self.engine.set_source_enabled("project", True)

    def test_disabled_semantics_returns_nothing(self):
        self.config.enabled = False
        self.assertIsNone(self.engine.update(context(), window_state(), force=True))

    def test_graph_explain_returns_relations(self):
        self.engine.update(context(), window_state(), force=True)
        explained = self.engine.explain("project", "ambient")
        self.assertIsNotNone(explained)
        self.assertTrue(explained["relations"])

    def test_project_gap_days_is_measured_from_graph(self):
        semantic = self.engine.update(context(), window_state(), force=True, now=1_700_000_000.0)
        self.assertIsNotNone(semantic)
        later = self.engine.update(context(), window_state(), force=True, now=1_700_000_000.0 + 3 * 86400)
        self.assertGreaterEqual(later.project_gap_days, 2.9)


if __name__ == "__main__":
    unittest.main()
