"""Hyprland integration: real hyprctl queries + IPC event socket.

Only documented Hyprland IPC is used:
  * `hyprctl -j activewindow|clients|activeworkspace`
  * $XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket2.sock event stream

No screenshots, no keylogging, no reading other processes' memory.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from ..models import WindowInfo

log = logging.getLogger("ambient.hyprland")


class HyprlandUnavailable(RuntimeError):
    pass


def socket_dir() -> Path | None:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    base = Path(runtime) / "hypr"
    if not base.is_dir():
        return None
    if signature:
        candidate = base / signature
        if candidate.is_dir():
            return candidate
    # Fall back to the only instance directory, if unambiguous.
    instances = [p for p in base.iterdir() if p.is_dir() and (p / ".socket2.sock").exists()]
    return instances[0] if len(instances) == 1 else None


def is_available() -> bool:
    return shutil.which("hyprctl") is not None and socket_dir() is not None


def _window_from_json(data: dict) -> WindowInfo | None:
    if not data or not data.get("address") or data.get("address") == "0x0":
        return None
    workspace = data.get("workspace") or {}
    return WindowInfo(
        address=str(data.get("address", "")),
        app_class=str(data.get("class") or data.get("initialClass") or ""),
        title=str(data.get("title", "")),
        pid=int(data.get("pid") or 0),
        workspace=str(workspace.get("name", "")) if isinstance(workspace, dict) else str(workspace),
        monitor=str(data.get("monitor", "")),
        xwayland=bool(data.get("xwayland", False)),
    )


@dataclass
class Snapshot:
    window: WindowInfo | None
    clients: list[WindowInfo]
    workspace: str = ""


class HyprctlClient:
    """Thin, timeout-bounded wrapper around `hyprctl -j`."""

    def __init__(self, binary: str = "hyprctl", timeout: float = 2.0) -> None:
        self.binary = binary
        self.timeout = timeout

    def _json(self, *args: str):
        proc = subprocess.run(
            [self.binary, "-j", *args],
            capture_output=True,
            text=True,
            timeout=self.timeout,
            check=False,
        )
        if proc.returncode != 0:
            raise HyprlandUnavailable(proc.stderr.strip() or f"hyprctl exited {proc.returncode}")
        text = proc.stdout.strip()
        if not text:
            return None
        return json.loads(text)

    def active_window(self) -> WindowInfo | None:
        return _window_from_json(self._json("activewindow") or {})

    def clients(self) -> list[WindowInfo]:
        raw = self._json("clients") or []
        windows = []
        for entry in raw:
            window = _window_from_json(entry)
            if window:
                windows.append(window)
        return windows

    def active_workspace(self) -> str:
        data = self._json("activeworkspace") or {}
        return str(data.get("name", "")) if isinstance(data, dict) else ""

    def snapshot(self) -> Snapshot:
        return Snapshot(window=self.active_window(), clients=self.clients(), workspace=self.active_workspace())


def focus_window(app_class: str, timeout: float = 3.0) -> bool:
    """Focus an existing window by class (never launches anything)."""
    if not app_class:
        return False
    proc = subprocess.run(
        ["hyprctl", "dispatch", "focuswindow", f"class:^(?i){app_class}$"],
        capture_output=True, text=True, timeout=timeout, check=False,
    )
    return proc.returncode == 0


class HyprlandEventStream:
    """Reads `.socket2.sock` lines on a dedicated thread.

    The compositor's protocol is newline-delimited `event>>data`. We do not
    interpret payloads deeply; any event that can change focus triggers a
    fresh `hyprctl` snapshot in the context engine, which is authoritative.
    """

    RELEVANT = (
        "activewindow>>",
        "activewindowv2>>",
        "openwindow>>",
        "closewindow>>",
        "movewindow>>",
        "workspace>>",
        "focusedmon>>",
        "windowtitle>>",
    )

    def __init__(
        self,
        on_line: Callable[[str], None],
        on_error: Callable[[str], None] | None = None,
        socket_path: Path | None = None,
    ) -> None:
        directory = socket_dir()
        self.socket_path = socket_path or (directory / ".socket2.sock" if directory else None)
        self.on_line = on_line
        self.on_error = on_error
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None

    def start(self) -> None:
        if not self.socket_path or not Path(self.socket_path).exists():
            raise HyprlandUnavailable(f"event socket not found: {self.socket_path}")
        self._thread = threading.Thread(target=self._run, name="hypr-events", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(1.0)
                sock.connect(str(self.socket_path))
                self._sock = sock
                log.info("connected to Hyprland event socket %s", self.socket_path)
                buffer = b""
                while not self._stop.is_set():
                    try:
                        chunk = sock.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        raise ConnectionError("event socket closed")
                    buffer += chunk
                    while b"\n" in buffer:
                        raw, buffer = buffer.split(b"\n", 1)
                        line = raw.decode("utf-8", "replace").strip()
                        if not line:
                            continue
                        if line.startswith(self.RELEVANT):
                            try:
                                self.on_line(line)
                            except Exception:  # noqa: BLE001
                                log.exception("event handler failed")
            except Exception as exc:  # noqa: BLE001
                if self._stop.is_set():
                    break
                log.warning("Hyprland event socket error: %s (reconnecting)", exc)
                if self.on_error:
                    self.on_error(str(exc))
                self._stop.wait(2.0)
            finally:
                if self._sock:
                    try:
                        self._sock.close()
                    except OSError:
                        pass
                    self._sock = None

    def stop(self) -> None:
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass


class PollingSource:
    """Fallback source for compositors without a usable event socket."""

    def __init__(self, client: HyprctlClient, interval: float = 2.0) -> None:
        self.client = client
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.on_snapshot: Callable[[Snapshot], None] | None = None

    def start(self, on_snapshot: Callable[[Snapshot], None], on_error: Callable[[str], None] | None = None) -> None:
        self.on_snapshot = on_snapshot

        def run() -> None:
            while not self._stop.is_set():
                try:
                    snap = self.client.snapshot()
                    on_snapshot(snap)
                except Exception as exc:  # noqa: BLE001
                    if on_error:
                        on_error(str(exc))
                self._stop.wait(self.interval)

        self._thread = threading.Thread(target=run, name="hypr-poll", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


class ScriptedSource:
    """Deterministic snapshot source used for demos and integration tests.

    It is explicitly a *source*, not a mock of the pipeline: everything
    downstream (context, memory, proactive, decisions, actions) is production
    code. This is how Ambient can be exercised on a machine without Hyprland.
    """

    SEQUENCE = [
        ("zathura", "Chapter 3 — Distributed Systems (pdf)"),
        ("obsidian", "Reading notes — Raft"),
        ("code", "raft.py — ambient"),
        ("kitty", "nvim raft_test.py"),
        ("brave-browser", "docs.rs — raft consensus — Brave"),
        ("code", "raft.py — ambient"),
    ]

    def __init__(self, interval: float = 4.0, loops: int = 1) -> None:
        self.interval = interval
        self.loops = loops
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, on_snapshot: Callable[[Snapshot], None], on_error: Callable[[str], None] | None = None) -> None:
        def run() -> None:
            index = 0
            total = len(self.SEQUENCE) * max(1, self.loops)
            while not self._stop.is_set() and index < total:
                app_class, title = self.SEQUENCE[index % len(self.SEQUENCE)]
                window = WindowInfo(
                    address=f"0xdemo{index}",
                    app_class=app_class,
                    title=title,
                    workspace="1",
                )
                on_snapshot(Snapshot(window=window, clients=[window], workspace="1"))
                index += 1
                self._stop.wait(self.interval)

        self._thread = threading.Thread(target=run, name="demo-source", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
