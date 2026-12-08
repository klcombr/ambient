"""systemd --user service management for Ambient.

Everything is done with fixed argv (never a shell string) against the *user*
manager, so no privilege escalation exists. The unit is written to
``$XDG_CONFIG_HOME/systemd/user/<unit>``; enabling is verified by asking
systemd itself, not by trusting our own file write.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from ..config import SystemConfig

log = logging.getLogger("ambient.system.service")

UNIT_HEADER = "ambient.service"
DEFAULT_UNIT = """\
[Unit]
Description=Ambient — camada de inteligência contextual local
Documentation=file://{root}/README.md
After=graphical-session.target
PartOf=graphical-session.target
# Never start before a graphical session: Ambient needs Wayland + Hyprland.
Wants=graphical-session.target

[Service]
Type=simple
ExecStart={exec_start}
WorkingDirectory={root}
Environment=PYTHONUNBUFFERED=1
Restart={restart}
RestartSec={restart_sec}
# Clean stop: main.py traps SIGTERM and closes SQLite before exiting.
KillSignal=SIGTERM
TimeoutStopSec=15
# The interpreter is cheap; this keeps a runaway allocation from hurting an 8 GB laptop.
MemoryHigh=512M
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=graphical-session.target
"""


class ServiceError(RuntimeError):
    """A service operation failed; the message is safe to show to the user."""


@dataclass
class ServiceStatus:
    supported: bool = False
    unit: str = UNIT_HEADER
    unit_path: str = ""
    installed: bool = False
    active_state: str = "unknown"       # active | inactive | failed | activating | unknown
    sub_state: str = ""
    startup_enabled: str = "unknown"    # enabled | disabled | masked | static | unknown
    pid: int = 0
    uptime_seconds: float | None = None
    memory_bytes: int | None = None
    last_error: str = ""
    last_start: str = ""
    result: str = ""
    detail: str = ""
    checked_at: float = 0.0

    @property
    def running(self) -> bool:
        return self.active_state in {"active", "activating", "reloading"}

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["running"] = self.running
        return data


def _systemd_user_available() -> tuple[bool, str]:
    if shutil.which("systemctl") is None:
        return False, "systemctl não encontrado"
    if not os.environ.get("XDG_RUNTIME_DIR") and not Path(f"/run/user/{os.getuid()}").is_dir():
        return False, "sem barramento de usuário (XDG_RUNTIME_DIR)"
    return True, "systemd --user disponível"


def user_unit_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "systemd" / "user"


def _quote_unit_arg(value: str) -> str:
    """Quote for systemd's ExecStart parser (double quotes, escaped)."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


class ServiceManager:
    def __init__(
        self,
        config: SystemConfig,
        root: str | Path | None = None,
        runner: Callable[[list[str], float], subprocess.CompletedProcess] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.clock = clock
        self.root = Path(root or config.project_root or Path(__file__).resolve().parents[2]).resolve()
        self.unit = config.unit_name or UNIT_HEADER
        self.unit_path = user_unit_dir() / self.unit
        self._runner = runner
        self._status_cache: ServiceStatus | None = None
        self._cache_at = 0.0
        self._env_hint = ""
        self._env_hint_at = 0.0

    # -- primitives -------------------------------------------------------
    def _run(self, argv: list[str], timeout: float = 8.0) -> subprocess.CompletedProcess:
        if self._runner is not None:
            return self._runner(argv, timeout)
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise ServiceError(f"tempo esgotado ao executar {argv[0]}") from exc
        except OSError as exc:
            raise ServiceError(f"falha ao executar {argv[0]}: {exc}") from exc

    def _systemctl(self, *args: str, timeout: float = 10.0) -> subprocess.CompletedProcess:
        return self._run(["systemctl", "--user", *args], timeout=timeout)

    def _journalctl(self, *args: str, timeout: float = 8.0) -> subprocess.CompletedProcess:
        return self._run(["journalctl", "--user", "-u", self.unit, "--no-pager", *args], timeout=timeout)

    def available(self) -> tuple[bool, str]:
        return _systemd_user_available()

    def executable(self) -> str:
        import sys

        candidate = self.config.python_path or sys.executable
        return str(Path(candidate).expanduser().resolve())

    def entrypoint(self) -> Path:
        return self.root / "main.py"

    def validate_paths(self) -> tuple[bool, str]:
        if not self.root.is_dir():
            return False, f"diretório do projeto inválido: {self.root}"
        entry = self.entrypoint()
        if not entry.is_file():
            return False, f"main.py não encontrado em {self.root}"
        executable = Path(self.executable())
        if not executable.is_file():
            return False, f"interpretador inválido: {executable}"
        return True, "caminhos válidos"

    # -- unit rendering ---------------------------------------------------
    def unit_text(self) -> str:
        ok, detail = self.validate_paths()
        if not ok:
            raise ServiceError(detail)
        exec_start = f"{_quote_unit_arg(self.executable())} {_quote_unit_arg(str(self.entrypoint()))} run"
        return DEFAULT_UNIT.format(
            root=self.root,
            exec_start=exec_start,
            restart="on-failure",
            restart_sec=int(self.config.restart_seconds),
        )

    def installed(self) -> bool:
        return self.unit_path.is_file()

    def read_unit(self) -> str:
        if not self.installed():
            return ""
        try:
            return self.unit_path.read_text(encoding="utf-8")
        except OSError:
            return ""

    def install(self) -> str:
        """Write (or overwrite) the unit and reload the user manager."""
        available, detail = self.available()
        if not available:
            raise ServiceError(detail)
        if not self.config.manage:
            raise ServiceError("gerenciamento do serviço desativado (config system.manage = false)")
        text = self.unit_text()
        target = self.unit_path
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(target)
        except OSError as exc:
            raise ServiceError(f"falha ao escrever a unidade: {exc}") from exc
        reload = self._systemctl("daemon-reload")
        if reload.returncode != 0:
            raise ServiceError(f"daemon-reload falhou: {reload.stderr.strip() or reload.returncode}")
        # Verify systemd itself parsed the file we just wrote.
        cat = self._systemctl("cat", self.unit)
        if cat.returncode != 0 or "ExecStart=" not in cat.stdout:
            raise ServiceError(
                "systemd não reconheceu a unidade após daemon-reload"
                + (f": {cat.stderr.strip()}" if cat.stderr.strip() else "")
            )
        self.invalidate()
        log.info("unit installed at %s", target)
        return str(target)

    def remove_unit(self) -> bool:
        if not self.installed():
            return False
        try:
            self.unit_path.unlink()
        except OSError as exc:
            raise ServiceError(f"falha ao remover a unidade: {exc}") from exc
        self._systemctl("daemon-reload")
        self.invalidate()
        return True

    # -- status -----------------------------------------------------------
    def invalidate(self) -> None:
        self._status_cache = None
        self._env_hint = ""

    def status(self, use_cache: bool = True, cache_seconds: float = 20.0) -> ServiceStatus:
        """One systemctl call per cache window.

        The dashboard polls state every few seconds; querying systemd on every
        poll was pure overhead. `UnitFileState` comes from the same `show`
        output as `is-enabled`, so the second subprocess is gone entirely.
        """
        now = self.clock()
        if use_cache and self._status_cache is not None and now - self._cache_at < cache_seconds:
            return self._status_cache

        status = ServiceStatus(unit=self.unit, unit_path=str(self.unit_path), installed=self.installed(), checked_at=now)
        available, detail = self.available()
        status.supported = available
        status.detail = detail
        if not available:
            self._status_cache = status
            self._cache_at = now
            return status

        show = self._systemctl(
            "show", self.unit,
            "-p", "ActiveState", "-p", "SubState", "-p", "MainPID",
            "-p", "ExecMainStartTimestampMonotonic", "-p", "MemoryCurrent", "-p", "Result",
            "-p", "UnitFileState", "--no-page",
        )
        values: dict[str, str] = {}
        for line in (show.stdout or "").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
        status.active_state = values.get("ActiveState", "unknown")
        status.sub_state = values.get("SubState", "")
        try:
            status.pid = int(values.get("MainPID") or 0)
        except ValueError:
            status.pid = 0
        started_us = values.get("ExecMainStartTimestampMonotonic", "")
        if started_us.isdigit() and int(started_us) > 0:
            # Both values are in boot-monotonic seconds: the difference is the uptime.
            elapsed = self._boot_monotonic_seconds() - int(started_us) / 1_000_000
            status.uptime_seconds = round(max(0.0, elapsed), 1)
        memory = values.get("MemoryCurrent", "")
        status.memory_bytes = int(memory) if memory.isdigit() else None
        status.result = values.get("Result", "")

        status.startup_enabled = values.get("UnitFileState") or "disabled"
        if status.startup_enabled in {"", "not-found"}:
            status.startup_enabled = "disabled"
        if status.startup_enabled not in {"enabled", "disabled", "masked", "static", "indirect", "generated", "linked"}:
            status.startup_enabled = "disabled"

        if status.active_state == "failed":
            status.last_error = self.last_error()
        if not status.installed:
            status.detail = "unidade ainda não instalada"
        elif status.active_state == "failed":
            status.detail = "o serviço falhou; veja logs e último erro"
        elif status.startup_enabled == "enabled" and status.active_state == "inactive":
            status.detail = "inicialização ativa, serviço parado no momento"

        self._status_cache = status
        self._cache_at = now
        return status

    @staticmethod
    def _boot_monotonic_seconds() -> float:
        try:
            with open("/proc/uptime", "r", encoding="utf-8") as handle:
                return float(handle.read().split()[0])
        except (OSError, ValueError, IndexError):
            return 0.0

    def logs(self, lines: int = 40) -> dict[str, Any]:
        count = max(1, min(400, int(lines)))
        available, detail = self.available()
        if not available:
            return {"ok": False, "detail": detail, "lines": []}
        proc = self._journalctl("-n", str(count), "-o", "cat")
        if proc.returncode != 0 and not proc.stdout:
            return {
                "ok": False,
                "detail": (proc.stderr or "journalctl indisponível").strip()[:400],
                "lines": [],
            }
        return {"ok": True, "detail": "", "lines": (proc.stdout or "").splitlines()}

    def last_error(self) -> str:
        log_data = self.logs(30)
        if not log_data.get("lines"):
            return ""
        for line in reversed(log_data["lines"]):
            lowered = line.lower()
            if "error" in lowered or "traceback" in lowered or "exception" in lowered or "failed" in lowered:
                return re.sub(r"\s+", " ", line).strip()[:240]
        return ""

    # -- lifecycle --------------------------------------------------------
    def start(self) -> ServiceStatus:
        if not self.installed():
            self.install()
        proc = self._systemctl("start", self.unit)
        if proc.returncode != 0:
            raise ServiceError(f"falha ao iniciar: {self._message(proc)}")
        self.invalidate()
        return self.status(use_cache=False)

    def stop(self) -> ServiceStatus:
        proc = self._systemctl("stop", self.unit)
        if proc.returncode != 0:
            raise ServiceError(f"falha ao parar: {self._message(proc)}")
        self.invalidate()
        return self.status(use_cache=False)

    def restart(self) -> ServiceStatus:
        if not self.installed():
            self.install()
        proc = self._systemctl("restart", self.unit)
        if proc.returncode != 0:
            raise ServiceError(f"falha ao reiniciar: {self._message(proc)}")
        self.invalidate()
        return self.status(use_cache=False)

    def enable(self, start_now: bool = True) -> ServiceStatus:
        """Install + enable; verification uses systemd's own answer."""
        self.install()
        argv = ["enable", self.unit] + (["--now"] if start_now else [])
        proc = self._systemctl(*argv)
        if proc.returncode != 0:
            raise ServiceError(f"falha ao ativar a inicialização: {self._message(proc)}")
        self.invalidate()
        status = self.status(use_cache=False)
        if status.startup_enabled != "enabled":
            raise ServiceError(
                f"systemd não confirmou a ativação (estado: {status.startup_enabled}). "
                "Verifique: systemctl --user is-enabled " + self.unit
            )
        return status

    def disable(self, stop_now: bool = False) -> ServiceStatus:
        if not self.installed():
            status = self.status(use_cache=False)
            status.startup_enabled = "disabled"
            return status
        proc = self._systemctl("disable", self.unit)
        if proc.returncode != 0 and "No such file" not in (proc.stderr or ""):
            raise ServiceError(f"falha ao desativar: {self._message(proc)}")
        if stop_now:
            self._systemctl("stop", self.unit)
        self.invalidate()
        status = self.status(use_cache=False)
        if status.startup_enabled == "enabled":
            raise ServiceError("systemd ainda reporta a inicialização como ativa")
        return status

    @staticmethod
    def _message(proc: subprocess.CompletedProcess) -> str:
        text = (proc.stderr or proc.stdout or "").strip().splitlines()
        return text[0][:300] if text else f"systemctl saiu com {proc.returncode}"

    # -- read model -------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        status = self.status()
        data = status.to_dict()
        data["root"] = str(self.root)
        data["executable"] = self.executable()
        data["supported_detail"] = status.detail
        data["setup_hint"] = self.environment_hint()
        return data

    def environment_hint(self, use_cache: bool = True, cache_seconds: float = 60.0) -> str:
        """Explain how Wayland/Hyprland variables reach the unit (cached: it spawns systemctl)."""
        now = self.clock()
        if use_cache and self._env_hint and now - self._env_hint_at < cache_seconds:
            return self._env_hint
        self._env_hint = self._compute_environment_hint()
        self._env_hint_at = now
        return self._env_hint

    def _compute_environment_hint(self) -> str:
        signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
        if not signature:
            return "Sessão sem HYPRLAND_INSTANCE_SIGNATURE: monitore sem backend gráfico ou inicie pelo Hyprland."
        try:
            proc = self._run(["systemctl", "--user", "show-environment"], timeout=4.0)
        except ServiceError as exc:
            return f"não foi possível ler o ambiente do systemd: {exc}"
        if proc.returncode == 0 and "HYPRLAND_INSTANCE_SIGNATURE=" in (proc.stdout or ""):
            return "Ambiente do Hyprland já presente no systemd --user (UWSM/import-environment)."
        return (
            "O systemd --user não tem as variáveis do Hyprland. Rode uma vez na sessão: "
            "systemctl --user import-environment HYPRLAND_INSTANCE_SIGNATURE WAYLAND_DISPLAY XDG_RUNTIME_DIR"
        )
