"""Diagnostics: a real ``doctor`` for the machine Ambient runs on."""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .. import __version__, paths
from ..config import Config
from ..integrations.hyprland import is_available, socket_dir
from .idle import logind_idle_probe


def _check(name: str, ok: bool, detail: str, hint: str = "") -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail, "hint": hint}


def _writable(directory: Path) -> tuple[bool, str]:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True, str(directory)
    except OSError as exc:
        return False, f"{directory}: {exc}"


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def _daemon_state(config: Config) -> dict[str, Any]:
    url = f"http://{config.api.host}:{config.api.port}/api/state"
    try:
        with urllib.request.urlopen(url, timeout=1.5) as response:
            data = json.loads(response.read().decode("utf-8"))
        return {"reachable": True, "uptime": data.get("uptime_seconds"), "pid": os.getpid()}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return {"reachable": False, "uptime": None, "pid": 0}


def doctor(config: Config, service=None) -> dict[str, Any]:
    """Return every check with its real answer on this machine."""
    checks: list[dict[str, Any]] = []
    checks.append(_check("python", sys.version_info >= (3, 11), sys.version.split()[0], "Python 3.11+ é necessário"))

    hypr = is_available()
    directory = socket_dir()
    checks.append(_check(
        "hyprland",
        hypr,
        f"hyprctl={'ok' if shutil.which('hyprctl') else 'ausente'} · socket={directory or 'nenhum'}",
        "Ambient roda em modo polling/demo sem Hyprland, mas sem contexto real.",
    ))
    event_socket = (Path(directory) / ".socket2.sock") if directory else None
    checks.append(_check(
        "hyprland_event_socket",
        bool(event_socket and event_socket.exists()),
        str(event_socket) if event_socket else "não encontrado",
        "Sem socket2 o motor cai para polling de 2 s (mais CPU, ainda funcional).",
    ))

    db_ok, db_detail = _writable(config.db_path().parent)
    checks.append(_check("database", db_ok, db_detail, "Verifique permissões em ~/.local/share/ambient/"))
    state_ok, state_detail = _writable(paths.state_dir())
    checks.append(_check("state_dir", state_ok, state_detail, "Usado para o pid file e onboarding."))

    for binary, purpose in (
        ("notify-send", "notificações/ações"),
        ("wl-copy", "copiar para a área de transferência"),
        ("journalctl", "logs do serviço"),
    ):
        present = shutil.which(binary) is not None
        checks.append(_check(
            f"binary:{binary}", present,
            shutil.which(binary) or "ausente",
            f"Opcional: necessário para {purpose}.",
        ))

    idle_verdict, idle_detail = logind_idle_probe()
    checks.append(_check(
        "idle:logind",
        idle_verdict is not None,
        idle_detail,
        "Sem hypridle/swayidle o IdleHint fica sempre 'no'; o fallback usa cursor+foco.",
    ))

    free = _port_free(config.api.host, config.api.port)
    daemon = _daemon_state(config)
    checks.append(_check(
        "port",
        free or daemon["reachable"],
        f"{config.api.host}:{config.api.port} " + ("livre" if free else ("em uso por um daemon" if daemon["reachable"] else "ocupada por outro processo")),
        "Mude [api] port se outro programa usa a porta.",
    ))

    if service is not None:
        available, detail = service.available()
        checks.append(_check("systemd --user", available, detail, "Necessário para inicialização automática."))
        if available:
            status = service.status(use_cache=False)
            checks.append(_check(
                "service:installed", status.installed, status.unit_path or "unidade ausente",
                "Instale com: ambient service enable",
            ))
            checks.append(_check(
                "service:startup", status.startup_enabled == "enabled", status.startup_enabled,
                "Ative pelo painel System Integration ou: ambient service enable",
            ))
            checks.append(_check(
                "service:active", status.running, f"{status.active_state}/{status.sub_state}",
                status.last_error or "Inicie com: ambient service start",
            ))
            checks.append(_check(
                "service:env", "systemd --user" in service.environment_hint() or "já presente" in service.environment_hint(),
                service.environment_hint(),
                "Importe as variáveis do Hyprland se o backend aparecer como 'poll' no serviço.",
            ))

    checks.append(_check("version", True, __version__, ""))
    checks.append(_check("config", True, config.source_path or "padrões internos", "Copie config/ambient.toml para ~/.config/ambient/"))
    return {
        "ok": all(check["ok"] for check in checks if not check["name"].startswith(("binary:", "idle:"))),
        "checks": checks,
    }
