"""Persisted runtime settings.

Interface toggles used to live only in memory, so they were lost on every
restart (including the systemd restart after a crash). This module keeps a small
JSON file in the XDG state directory and applies the stored values on top of the
TOML config at startup.

Only values the user can change from the interface are stored here; the TOML
file stays the source of truth for everything else. Writes are atomic, so a
crash in the middle never leaves a truncated file behind.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .. import paths
from ..config import Config

log = logging.getLogger("ambient.settings")

SETTINGS_VERSION = 1


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    return default


def _clamp_float(value: Any, low: float, high: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    return int(_clamp_float(value, low, high, default))


class RuntimeSettings:
    """Small, validated settings overlay for interface toggles."""

    def __init__(self, path: str | Path | None = None, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path) if path is not None else paths.state_dir() / "settings.json"
        self.clock = clock
        self._lock = threading.RLock()
        self._cache: dict[str, Any] | None = None

    # -- disk -------------------------------------------------------------
    def load(self) -> dict[str, Any]:
        with self._lock:
            if self._cache is not None:
                return dict(self._cache)
            data: dict[str, Any] = {}
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("values"), dict):
                    data = raw["values"]
            except FileNotFoundError:
                data = {}
            except (OSError, ValueError) as exc:
                # A corrupt file must not block startup: keep defaults and say so.
                log.warning("could not read settings (%s); using config values", exc)
                data = {}
            self._cache = dict(data)
            return dict(data)

    def _write(self, values: dict[str, Any]) -> None:
        payload = {"version": SETTINGS_VERSION, "updated_at": self.clock(), "values": dict(values)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("could not persist settings: %s", exc)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return
        self._cache = dict(values)

    # -- validation -------------------------------------------------------
    def _clean(self, key: str, value: Any, config: Config | None = None) -> Any:
        if key in {"monitoring", "silent", "proactive", "presence", "idle_enabled", "ask_enabled"}:
            return _as_bool(value, False)
        if key == "idle_threshold":
            return _clamp_float(value, 30.0, 7200.0, 300.0)
        if key == "ask_per_hour":
            return _clamp_int(value, 0, 12, 2)
        if key == "ask_cooldown":
            return _clamp_float(value, 60.0, 86400.0, 1200.0)
        if key == "semantic_sources":
            if not isinstance(value, (list, tuple)):
                return []
            return sorted({str(item) for item in value if str(item).strip()})
        raise KeyError(f"configuração desconhecida: {key}")

    # -- apply ------------------------------------------------------------
    def apply(self, config: Config) -> dict[str, Any]:
        """Overlay stored values onto a freshly loaded Config (in place)."""
        values = self.load()
        clean: dict[str, Any] = {}
        for key, value in values.items():
            try:
                clean[key] = self._clean(key, value)
            except KeyError:
                log.warning("unknown persisted setting %s ignored", key)
        if "monitoring" in clean:
            config.monitor.enabled = clean["monitoring"]
        if "silent" in clean:
            config.proactive.silent = clean["silent"]
        if "proactive" in clean:
            config.proactive.enabled = clean["proactive"]
        if "presence" in clean:
            config.presence.enabled = clean["presence"]
        if "idle_enabled" in clean:
            config.idle.enabled = clean["idle_enabled"]
        if "idle_threshold" in clean:
            config.idle.idle_after_seconds = int(clean["idle_threshold"])
        if "ask_enabled" in clean:
            config.interaction.enabled = clean["ask_enabled"]
        if "ask_per_hour" in clean:
            config.interaction.questions_per_hour = clean["ask_per_hour"]
        if "ask_cooldown" in clean:
            config.interaction.cooldown_seconds = clean["ask_cooldown"]
        if clean.get("semantic_sources"):
            config.semantic.sources = clean["semantic_sources"]
        return clean

    # -- writes -----------------------------------------------------------
    def set(self, key: str, value: Any) -> dict[str, Any]:
        return self.set_many({key: value})

    def set_many(self, changes: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            values = self.load()
            for key, value in changes.items():
                values[key] = self._clean(key, value)
            self._write(values)
            return dict(values)

    def clear(self) -> None:
        with self._lock:
            self._cache = {}
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("could not remove settings: %s", exc)

    def snapshot(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "values": self.load(),
        }
