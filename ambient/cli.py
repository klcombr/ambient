"""Command line interface for Ambient."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__, config as config_mod, paths
from .api import ApiServer
from .integrations.hyprland import is_available, socket_dir
from .memory.store import MemoryStore
from .runtime import AmbientRuntime
from .system.lock import InstanceLock
from .system.service_manager import ServiceError, ServiceManager

log = logging.getLogger("ambient")

DEMO_PROFILE = {
    "debounce_seconds": 0.4,
    "cooldown_seconds": 0.0,
    "max_suggestions_per_hour": 20,
    "min_confidence": 0.2,
}


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-22s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("ambient.api").setLevel(logging.WARNING)


def _load(args) -> config_mod.Config:
    config = config_mod.load(getattr(args, "config", None))
    if getattr(args, "demo", False):
        config.monitor.backend = "demo"
        for key, value in DEMO_PROFILE.items():
            setattr(config.proactive, key, value)
        config.memory.db_path = config.memory.db_path or str(paths.data_dir() / "ambient-demo.db")
    if getattr(args, "port", None):
        config.api.port = args.port
    return config


def _print_event(event) -> None:
    payload = event.payload
    if event.name == "context_changed":
        context = payload.get("context", {})
        print(f"[contexto] {context.get('category')} ({context.get('confidence')}) · {context.get('label')}")
    elif event.name == "decision_made":
        decision = payload.get("decision", {})
        print(f"[decisão] {decision.get('kind')} · {decision.get('rationale')} ({round(decision.get('latency_ms', 0), 1)} ms)")
    elif event.name == "suggestion_created":
        suggestion = payload.get("suggestion", {})
        print(f"[sugestão] {suggestion.get('title')}")
    elif event.name == "action_requested":
        action = payload.get("action", {})
        print(f"[ação pendente] {action.get('tool')} id={action.get('id')} params={action.get('params')}")
    elif event.name == "action_completed":
        print(f"[ação executada] {payload.get('action', {}).get('tool')}")
    elif event.name == "system_error":
        print(f"[erro] {payload}")


def cmd_run(args) -> int:
    config = _load(args)
    paths.ensure_dirs()
    lock = InstanceLock(paths.state_dir() / "ambient.pid")
    acquired, detail = lock.acquire()
    if not acquired:
        print(f"Ambient já está em execução: {detail}", file=sys.stderr)
        print("Use `ambient service status` ou pare a instância antes de iniciar outra.", file=sys.stderr)
        return 1
    runtime = AmbientRuntime(config)
    bus = runtime.bus
    if args.verbose or args.demo:
        bus.subscribe("*", _print_event)

    backend = runtime.start()
    server = None
    if not args.no_api:
        server = ApiServer(runtime, config.api.host, config.api.port)
        port = server.start()
        print(f"Ambient {__version__} · backend={backend} · interface em http://{config.api.host}:{port}")
        if config.api.open_browser:
            from .integrations import desktop

            desktop.open_url(f"http://{config.api.host}:{port}")
    else:
        print(f"Ambient {__version__} · backend={backend} (sem interface HTTP)")

    stop = threading.Event()

    def handle_signal(signum, _frame):
        print(f"\nEncerrando (sinal {signum})…")
        stop.set()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    try:
        while not stop.is_set():
            stop.wait(0.5)
    finally:
        if server:
            server.stop()
        runtime.stop()
        lock.release()
        print("Ambient encerrado.")
    return 0


def cmd_once(args) -> int:
    """Run for N seconds, print what was observed, then exit (verification aid)."""
    config = _load(args)
    paths.ensure_dirs()
    runtime = AmbientRuntime(config)
    runtime.bus.subscribe("*", _print_event)
    backend = runtime.start()
    print(f"Observando por {args.seconds}s (backend={backend})…")
    time.sleep(args.seconds)
    state = runtime.state()
    runtime.stop()
    print(json.dumps(state, indent=2, ensure_ascii=False, default=str))
    return 0


def cmd_status(args) -> int:
    config = _load(args)
    url = f"http://{config.api.host}:{config.api.port}/api/state"
    try:
        with urllib.request.urlopen(url, timeout=2.0) as response:
            data = json.loads(response.read().decode("utf-8"))
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
        return 0
    except (urllib.error.URLError, TimeoutError, OSError):
        print("Nenhum daemon respondendo em", url)
        print(json.dumps(
            {
                "hyprland": is_available(),
                "socket_dir": str(socket_dir()) if socket_dir() else None,
                "db_path": str(config.db_path()),
                "config": config.source_path or "padrões internos",
            },
            indent=2,
            ensure_ascii=False,
        ))
        return 1


def cmd_memories(args) -> int:
    config = _load(args)
    store = MemoryStore(config.db_path())
    try:
        records = store.search(query=args.query or "", limit=args.limit)
        if not records:
            print("Nenhuma memória.")
            return 0
        for record in records:
            print(f"#{record.id:<4} {record.kind:<11} {record.category:<12} {record.key}")
            print(f"      {record.value[:160]}  (conf {record.confidence:.2f}, usos {record.hits})")
        return 0
    finally:
        store.close()


def cmd_forget(args) -> int:
    config = _load(args)
    store = MemoryStore(config.db_path())
    try:
        if args.all:
            removed = store.clear(kind=args.kind or None)
            print(f"{removed} memórias apagadas.")
            return 0
        if args.id is None:
            print("informe um id ou use --all", file=sys.stderr)
            return 2
        ok = store.delete(args.id)
        print("removida" if ok else "não encontrada")
        return 0 if ok else 1
    finally:
        store.close()


def cmd_patterns(args) -> int:
    config = _load(args)
    from .patterns.engine import PatternConfig, PatternEngine
    from .patterns.store import PatternStore

    store = PatternStore(config.db_path())
    try:
        engine = PatternEngine(store, PatternConfig(**vars(config.patterns)))
        patterns = engine.patterns(force=True)
        print(f"amostras: {store.count()} · padrões: {len(patterns)}")
        if not patterns:
            print("Nenhum padrão confiável ainda (são necessários vários dias de uso).")
        for pattern in patterns:
            flag = "confiável" if pattern.reliable else "frágil"
            print(f"[{pattern.kind:8}] {pattern.description} — {pattern.occurrences}x em "
                  f"{pattern.support_days} dias, conf {pattern.confidence:.2f} ({flag})")
        feedback = engine.feedback_summary()
        if feedback:
            print("feedback:", ", ".join(f"{f['key']} +{f['accepted']}/-{f['rejected']}" for f in feedback))
        return 0
    finally:
        store.close()


def cmd_workspaces(args) -> int:
    config = _load(args)
    from .patterns.store import PatternStore

    store = PatternStore(config.db_path())
    try:
        if args.save:
            from .integrations.hyprland import HyprctlClient

            try:
                apps = sorted({window.app_class for window in HyprctlClient().clients()})
            except Exception as exc:  # noqa: BLE001
                print(f"erro ao consultar janelas: {exc}", file=sys.stderr)
                return 1
            if not apps:
                print("nenhuma janela aberta", file=sys.stderr)
                return 1
            workspace = store.create_workspace(args.save, args.category or "unknown", apps)
            print(f"workspace #{workspace.id} '{workspace.name}' salvo: {', '.join(workspace.apps)}")
            return 0
        if args.delete:
            ok = store.delete_workspace(args.delete)
            print("excluído" if ok else "não encontrado")
            return 0 if ok else 1
        workspaces = store.workspaces()
        if not workspaces:
            print("Nenhum workspace salvo.")
            return 0
        for workspace in workspaces:
            print(f"#{workspace.id:<3} {workspace.name:<20} {workspace.category:<10} "
                  f"usos={workspace.uses} apps={', '.join(workspace.apps)}")
        return 0
    finally:
        store.close()


def _service(args, config) -> ServiceManager:
    return ServiceManager(config.system)


def cmd_service(args) -> int:
    config = _load(args)
    manager = _service(args, config)
    action = args.action or "status"
    try:
        if action == "status":
            print(json.dumps(manager.summary(), indent=2, ensure_ascii=False))
            return 0
        if action == "logs":
            data = manager.logs(args.lines)
            if not data.get("ok"):
                print(f"logs indisponíveis: {data.get('detail')}", file=sys.stderr)
                return 1
            print("\n".join(data["lines"]) or "(sem linhas)")
            return 0
        if action == "install":
            print(f"unidade instalada em {manager.install()}")
            return 0
        if action == "enable":
            status = manager.enable(start_now=not args.no_start)
            print(json.dumps(status.to_dict(), indent=2, ensure_ascii=False))
            return 0
        if action == "disable":
            status = manager.disable(stop_now=args.stop)
            print(json.dumps(status.to_dict(), indent=2, ensure_ascii=False))
            return 0
        if action in {"start", "stop", "restart"}:
            status = getattr(manager, action)()
            print(json.dumps(status.to_dict(), indent=2, ensure_ascii=False))
            return 0
        print(f"ação desconhecida: {action}", file=sys.stderr)
        return 2
    except ServiceError as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return 1


def cmd_doctor(args) -> int:
    config = _load(args)
    from .system.diagnostics import doctor

    report = doctor(config, ServiceManager(config.system))
    for check in report["checks"]:
        mark = "ok  " if check["ok"] else "FALHA"
        print(f"[{mark}] {check['name']:<26} {check['detail']}")
        if not check["ok"] and check["hint"]:
            print(f"         dica: {check['hint']}")
    print("\nresultado:", "tudo certo" if report["ok"] else "há itens para revisar")
    return 0 if report["ok"] else 1


def cmd_idle(args) -> int:
    config = _load(args)
    url = f"http://{config.api.host}:{config.api.port}/api/idle"
    try:
        with urllib.request.urlopen(url, timeout=2.0) as response:
            data = json.loads(response.read().decode("utf-8"))
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        pass
    from .events import EventBus
    from .system.idle import IdleMonitor

    monitor = IdleMonitor(EventBus(), config.idle)
    monitor.check()
    print(json.dumps(monitor.snapshot(), indent=2, ensure_ascii=False))
    return 0


def cmd_interaction(args) -> int:
    config = _load(args)
    url = f"http://{config.api.host}:{config.api.port}/api/interaction"
    try:
        with urllib.request.urlopen(url, timeout=2.0) as response:
            data = json.loads(response.read().decode("utf-8"))
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
        return 0
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        pass
    from .interaction.preferences import PreferenceLearner
    from .interaction.store import InteractionStore

    store = InteractionStore(config.db_path())
    try:
        learner = PreferenceLearner(store, config.interaction)
        pending = store.pending_questions()
        print(f"perguntas pendentes: {len(pending)}")
        for question in pending:
            print(f"  · {question.prompt}")
            print(f"    opções: {', '.join(question.option_values())}")
        preferences = learner.list()
        print(f"preferências aprendidas: {len(preferences)}")
        for preference in preferences:
            print(
                f"  #{preference['id']:<3} {preference['key']:<28} = {preference['value']}"
                f"  [{preference['status']}, {preference['evidence']} resposta(s)]"
            )
        print(json.dumps({"stats": store.stats()}, indent=2, ensure_ascii=False))
        return 0
    finally:
        store.close()


def cmd_semantic(args) -> int:
    config = _load(args)
    url = f"http://{config.api.host}:{config.api.port}/api/semantic"
    try:
        with urllib.request.urlopen(url, timeout=2.0) as response:
            data = json.loads(response.read().decode("utf-8"))
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
        return 0
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        pass
    from .semantic.engine import SemanticEngine
    from .semantic.graph import ContextGraph

    graph = ContextGraph(config.db_path())
    try:
        engine = SemanticEngine(config.semantic, graph)
        data = engine.stats()
        print(json.dumps(
            {"current": data["current"], "sources": data["sources"], "roots": data["roots"],
             "projects": data["projects"], "graph": data["graph"],
             "note": "sem daemon: apenas fontes e grafo, sem janela ativa"},
            indent=2, ensure_ascii=False, default=str,
        ))
        return 0
    finally:
        graph.close()


def cmd_tools(args) -> int:
    config = _load(args)
    from .actions.tools import build_registry

    registry = build_registry(config.actions)
    print(json.dumps(registry.schemas(), indent=2, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ambient", description="Camada de inteligência contextual local")
    parser.add_argument("--config", help="caminho do config.toml")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--version", action="version", version=f"ambient {__version__}")
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="inicia daemon + interface")
    run.add_argument("--port", type=int)
    run.add_argument("--no-api", action="store_true", help="sem servidor HTTP")
    run.add_argument("--demo", action="store_true", help="fonte simulada (sem Hyprland)")
    run.set_defaults(func=cmd_run)

    once = sub.add_parser("once", help="observa por N segundos e imprime o estado")
    once.add_argument("--seconds", type=int, default=8)
    once.add_argument("--demo", action="store_true")
    once.set_defaults(func=cmd_once)

    status = sub.add_parser("status", help="estado do daemon ou do ambiente")
    status.add_argument("--port", type=int)
    status.set_defaults(func=cmd_status)

    mem = sub.add_parser("memories", help="lista memórias")
    mem.add_argument("query", nargs="?", default="")
    mem.add_argument("--limit", type=int, default=20)
    mem.set_defaults(func=cmd_memories)

    forget = sub.add_parser("forget", help="remove memória por id, ou --all")
    forget.add_argument("id", nargs="?", type=int)
    forget.add_argument("--all", action="store_true")
    forget.add_argument("--kind", help="com --all: observation|inference|context|...")
    forget.set_defaults(func=cmd_forget)

    patterns = sub.add_parser("patterns", help="mostra padrões aprendidos e feedback")
    patterns.set_defaults(func=cmd_patterns)

    workspaces = sub.add_parser("workspaces", help="lista/salva/exclui workspaces de contexto")
    workspaces.add_argument("--save", metavar="NOME", help="salva as janelas abertas agora")
    workspaces.add_argument("--category", help="categoria do contexto ao salvar")
    workspaces.add_argument("--delete", type=int, metavar="ID")
    workspaces.set_defaults(func=cmd_workspaces)

    tools = sub.add_parser("tools", help="lista ferramentas e riscos")
    tools.set_defaults(func=cmd_tools)

    service = sub.add_parser("service", help="controla o serviço systemd --user")
    service.add_argument(
        "action", nargs="?", default="status",
        choices=("status", "start", "stop", "restart", "enable", "disable", "logs", "install"),
    )
    service.add_argument("--lines", type=int, default=40, help="linhas de log (action=logs)")
    service.add_argument("--no-start", action="store_true", help="enable sem iniciar agora")
    service.add_argument("--stop", action="store_true", help="disable e também parar agora")
    service.set_defaults(func=cmd_service)

    doctor = sub.add_parser("doctor", help="diagnóstico do ambiente e do serviço")
    doctor.set_defaults(func=cmd_doctor)

    idle = sub.add_parser("idle", help="estado da detecção de inatividade")
    idle.set_defaults(func=cmd_idle)

    semantic = sub.add_parser("semantic", help="contexto semântico, fontes e grafo")
    semantic.set_defaults(func=cmd_semantic)

    interaction = sub.add_parser("interaction", help="perguntas pendentes e preferências aprendidas")
    interaction.set_defaults(func=cmd_interaction)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    commands = {
        "run", "once", "status", "memories", "forget", "tools", "patterns", "workspaces",
        "service", "doctor", "idle", "semantic", "interaction",
    }
    if not any(arg in commands for arg in argv):
        argv.append("run")   # `python3 main.py` starts the daemon
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 2
    try:
        return int(func(args))
    except FileNotFoundError as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
