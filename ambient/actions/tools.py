"""Concrete tools. Small, real, and safe.

Nothing here accepts a shell command. `open_url` restricts schemes, and
`append_note` writes only inside the configured notes directory.
"""

from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from ..config import ActionsConfig
from ..integrations import desktop
from .registry import ParamSpec, Tool, ToolRegistry

SAFE_SCHEMES = {"http", "https"}
_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")


def notes_path(config: ActionsConfig) -> Path:
    if config.notes_path:
        return Path(config.notes_path).expanduser()
    return Path.home() / "Ambient" / "notes.md"


def _notify(params: dict[str, Any]) -> dict[str, Any]:
    result = desktop.notify(
        params["title"],
        params["body"],
        params.get("urgency", "normal"),
    )
    return {"ok": result.ok, "detail": result.stderr or "notificação enviada", "code": result.code}


def _clipboard(params: dict[str, Any]) -> dict[str, Any]:
    result = desktop.clipboard_copy(params["text"])
    return {"ok": result.ok, "detail": result.stderr or "copiado para a área de transferência", "code": result.code}


def _open_url(params: dict[str, Any]) -> dict[str, Any]:
    url = params["url"].strip()
    parsed = urlparse(url)
    if parsed.scheme not in SAFE_SCHEMES or not parsed.netloc:
        return {"ok": False, "detail": "apenas URLs http(s) completas são permitidas"}
    result = desktop.open_url(url)
    return {"ok": result.ok, "detail": result.stderr or f"aberto: {url}", "code": result.code}


def _append_note(params: dict[str, Any], config: ActionsConfig) -> dict[str, Any]:
    path = notes_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    entry = f"\n- {stamp} — {params['text'].strip()}\n"
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(entry)
    except OSError as exc:
        return {"ok": False, "detail": f"falha ao escrever {path}: {exc}"}
    return {"ok": True, "detail": f"registrado em {path}", "path": str(path)}


def _restore_workspace(params, workspace_provider, list_clients, focus) -> dict[str, Any]:
    if workspace_provider is None:
        return {"ok": False, "detail": "workspaces não habilitados"}
    workspace = workspace_provider(int(params["workspace_id"]))
    if not workspace:
        return {"ok": False, "detail": "workspace não encontrado"}
    apps = list(workspace.get("apps") or [])
    try:
        open_classes = {window.app_class for window in list_clients()}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"não foi possível consultar janelas: {exc}"}
    focused, skipped = [], []
    for app in apps:
        if app not in open_classes:
            skipped.append(app)
            continue
        (focused if focus(app) else skipped).append(app)
    if not focused:
        return {"ok": False, "detail": f"nenhuma janela do workspace está aberta: {', '.join(skipped)}"}
    return {
        "ok": True,
        "detail": f"{len(focused)} janela(s) em foco; {len(skipped)} ausente(s)",
        "focused": focused,
        "skipped": skipped,
    }


def build_registry(
    config: ActionsConfig,
    workspace_provider: Callable[[int], dict[str, Any] | None] | None = None,
    list_clients: Callable[[], list[Any]] | None = None,
    focus: Callable[[str], bool] | None = None,
) -> ToolRegistry:
    registry = ToolRegistry()
    if list_clients is None:
        from ..integrations.hyprland import HyprctlClient

        client = HyprctlClient()
        list_clients = client.clients
    if focus is None:
        from ..integrations.hyprland import focus_window

        focus = focus_window
    registry.register(
        Tool(
            name="notify",
            description="Enviar uma notificação de desktop curta ao usuário.",
            params=(
                ParamSpec("title", "string", True, "Título curto", 120),
                ParamSpec("body", "string", True, "Corpo da notificação", 500),
                ParamSpec("urgency", "string", False, "low | normal | critical", choices=("low", "normal", "critical")),
            ),
            risk="low",
            handler=_notify,
            permissions=("desktop.notify",),
        )
    )
    registry.register(
        Tool(
            name="clipboard_copy",
            description="Copiar um texto curto para a área de transferência.",
            params=(ParamSpec("text", "string", True, "Texto a copiar", 4000),),
            risk="medium",
            handler=_clipboard,
            permissions=("desktop.clipboard",),
        )
    )
    registry.register(
        Tool(
            name="open_url",
            description="Abrir uma URL http(s) no navegador padrão.",
            params=(ParamSpec("url", "string", True, "URL http(s) completa", 500),),
            risk="medium",
            handler=_open_url,
            permissions=("desktop.open_url",),
        )
    )
    registry.register(
        Tool(
            name="append_note",
            description="Anexar uma linha datada ao arquivo de notas local do Ambient.",
            params=(ParamSpec("text", "string", True, "Conteúdo da anotação", 1000),),
            risk="medium",
            handler=lambda params: _append_note(params, config),
            permissions=("filesystem.notes",),
            always_confirm=True,
        )
    )
    registry.register(
        Tool(
            name="restore_workspace",
            description="Trazer ao foco as janelas já abertas de um workspace salvo.",
            params=(ParamSpec("workspace_id", "integer", True, "Id do workspace salvo"),),
            risk="medium",
            handler=lambda params: _restore_workspace(params, workspace_provider, list_clients, focus),
            permissions=("hyprland.focus",),
            always_confirm=True,
        )
    )
    return registry
