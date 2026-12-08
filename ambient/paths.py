"""XDG-aware filesystem locations for Ambient."""

from __future__ import annotations

import os
from pathlib import Path

APP = "ambient"


def _xdg(env: str, fallback: str) -> Path:
    raw = os.environ.get(env, "").strip()
    base = Path(raw) if raw else Path.home() / fallback
    return base / APP


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config")


def data_dir() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share")


def state_dir() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state")


def cache_dir() -> Path:
    return _xdg("XDG_CACHE_HOME", ".cache")


def default_db_path() -> Path:
    return data_dir() / "ambient.db"


def user_config_path() -> Path:
    return config_dir() / "config.toml"


def packaged_config_path() -> Path:
    """config/ambient.toml next to the repository root."""
    return Path(__file__).resolve().parent.parent / "config" / "ambient.toml"


def ensure_dirs() -> None:
    for directory in (config_dir(), data_dir(), state_dir()):
        directory.mkdir(parents=True, exist_ok=True)
