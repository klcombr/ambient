"""Configuration loading (TOML, stdlib tomllib) with safe defaults."""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from . import paths

log = logging.getLogger("ambient.config")


@dataclass
class MonitorConfig:
    enabled: bool = True
    backend: str = "auto"                 # auto | socket | poll | demo
    poll_interval: float = 2.0
    debounce: float = 0.4                 # coalesce bursts of compositor events
    capture_titles: bool = True           # titles are used for inference only, never stored raw
    ignore_classes: list[str] = field(default_factory=lambda: [
        "hyprlock", "swaylock", "screenshot", "grim", "slurp", "ambient",
        "org.gnome.Screenshot",
    ])
    ignore_title_patterns: list[str] = field(default_factory=list)
    min_session_seconds: int = 20         # shorter focus blips are not observed
    idle_after_seconds: int = 300


@dataclass
class MemoryConfig:
    db_path: str = ""                     # empty -> XDG data dir
    ephemeral_ttl_hours: int = 24
    max_observations: int = 5000
    purge_interval_seconds: int = 300
    enable_inference_memory: bool = True


@dataclass
class ProactiveConfig:
    enabled: bool = True
    silent: bool = False
    debounce_seconds: float = 8.0
    cooldown_seconds: float = 900.0       # global spacing between suggestions
    max_suggestions_per_hour: int = 3
    max_pending: int = 3
    min_confidence: float = 0.55
    quiet_hours: list[int] = field(default_factory=list)   # e.g. [23,24] local hours


@dataclass
class IntelligenceConfig:
    provider: str = "local"               # local | openai
    base_url: str = "http://127.0.0.1:11434/v1"
    model: str = "llama3.2"
    api_key_env: str = "AMBIENT_API_KEY"
    timeout_seconds: float = 20.0
    allow_remote: bool = False            # hard switch: no network is sent unless true
    temperature: float = 0.2
    max_tokens: int = 400


@dataclass
class ActionsConfig:
    enabled: list[str] = field(default_factory=lambda: [
        "notify", "clipboard_copy", "open_url", "append_note", "restore_workspace",
    ])
    confirm_risk: list[str] = field(default_factory=lambda: ["medium", "high"])
    allow_commands: bool = False          # arbitrary command execution stays off
    notes_path: str = ""                  # empty -> ~/Ambient/notes.md
    auto_approve_low_risk: bool = False   # low-risk tools may run without a click
    granted_permissions: list[str] = field(default_factory=lambda: [
        "desktop.notify", "desktop.clipboard", "desktop.open_url",
        "filesystem.notes", "hyprland.focus",
    ])
    capabilities_dir: str = ""            # empty -> ~/.config/ambient/capabilities/


@dataclass
class PatternsConfig:
    enabled: bool = True
    retention_days: int = 21
    max_samples: int = 4000
    min_support_days: int = 3
    min_occurrences: int = 3
    recompute_seconds: float = 60.0
    min_confidence: float = 0.55


@dataclass
class PresenceConfig:
    enabled: bool = False                 # discreet desktop notifications of suggestions
    urgency: str = "low"
    min_interval_seconds: float = 120.0


@dataclass
class IdleConfig:
    enabled: bool = True
    source: str = "auto"                 # auto | logind | heuristic | off
    idle_after_seconds: int = 300
    check_interval: float = 15.0
    resume_behavior: str = "reset"        # reset: the away gap is never counted


@dataclass
class SystemConfig:
    manage: bool = True                   # allow writing/enabling the user unit
    unit_name: str = "ambient.service"
    python_path: str = ""                 # empty -> the interpreter running Ambient
    project_root: str = ""                # empty -> repository root of this package
    restart_seconds: int = 5


@dataclass
class SemanticConfig:
    enabled: bool = True
    # Only these directories are ever inspected for project metadata.
    project_roots: list[str] = field(default_factory=lambda: [
        "~/Projetos", "~/Projects", "~/dev", "~/src", "~/code",
    ])
    sources: list[str] = field(default_factory=lambda: [
        "window", "project", "document", "browser", "explicit",
    ])
    max_file_bytes: int = 8192
    min_confidence: float = 0.45
    graph_limit: int = 60
    allow_llm: bool = False               # semantics stay deterministic/local by default


@dataclass
class InteractionConfig:
    """Interactive ASK engine and preference learning."""

    enabled: bool = True
    questions_per_hour: int = 2
    cooldown_seconds: float = 1200.0          # 20 min between questions
    question_ttl_seconds: int = 900           # an ignored question expires
    max_pending: int = 2
    min_confidence: float = 0.42              # intermediate band: ask instead of act
    max_confidence: float = 0.68
    min_settle_seconds: float = 90.0          # do not interrupt the first minute
    repeat_after_seconds: float = 7 * 86400   # never re-ask the same question weekly
    dismiss_limit: int = 2                    # ignored twice = never again
    learn_min_answers: int = 2
    learn_min_days: int = 2
    learn_ttl_seconds: int = 14 * 86400       # an unconfirmed answer expires
    max_answers_retention: int = 2000
    quiet_hours: list[int] = field(default_factory=list)


@dataclass
class ApiConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    open_browser: bool = False


@dataclass
class Config:
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    proactive: ProactiveConfig = field(default_factory=ProactiveConfig)
    intelligence: IntelligenceConfig = field(default_factory=IntelligenceConfig)
    actions: ActionsConfig = field(default_factory=ActionsConfig)
    patterns: PatternsConfig = field(default_factory=PatternsConfig)
    presence: PresenceConfig = field(default_factory=PresenceConfig)
    idle: IdleConfig = field(default_factory=IdleConfig)
    system: SystemConfig = field(default_factory=SystemConfig)
    semantic: SemanticConfig = field(default_factory=SemanticConfig)
    interaction: InteractionConfig = field(default_factory=InteractionConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    source_path: str = ""

    def db_path(self) -> Path:
        return Path(self.memory.db_path).expanduser() if self.memory.db_path else paths.default_db_path()

    def to_dict(self) -> dict[str, Any]:
        return {
            "monitor": vars(self.monitor),
            "memory": vars(self.memory),
            "proactive": vars(self.proactive),
            "intelligence": {**vars(self.intelligence), "api_key_env": self.intelligence.api_key_env},
            "actions": vars(self.actions),
            "patterns": vars(self.patterns),
            "presence": vars(self.presence),
            "idle": vars(self.idle),
            "system": vars(self.system),
            "semantic": vars(self.semantic),
            "interaction": vars(self.interaction),
            "api": vars(self.api),
            "source_path": self.source_path,
        }


def _fill(instance: Any, data: dict[str, Any], section: str) -> None:
    known = {f.name for f in fields(instance)}
    for key, value in data.items():
        if key not in known:
            log.warning("unknown config key %s.%s ignored", section, key)
            continue
        current = getattr(instance, key)
        if isinstance(current, bool) and not isinstance(value, bool):
            log.warning("config %s.%s expects a boolean", section, key)
            continue
        if isinstance(current, (int, float)) and not isinstance(current, bool) and isinstance(value, (int, float)):
            value = type(current)(value)
        setattr(instance, key, value)


def load(path: str | Path | None = None) -> Config:
    """Load config from explicit path, $AMBIENT_CONFIG, user config, or packaged default."""
    config = Config()
    candidate: Path | None = None
    if path:
        candidate = Path(path).expanduser()
    elif os.environ.get("AMBIENT_CONFIG"):
        candidate = Path(os.environ["AMBIENT_CONFIG"]).expanduser()
    else:
        for option in (paths.user_config_path(), paths.packaged_config_path()):
            if option.is_file():
                candidate = option
                break

    if candidate is None:
        return config
    if not candidate.is_file():
        raise FileNotFoundError(f"config file not found: {candidate}")

    with candidate.open("rb") as handle:
        data = tomllib.load(handle)

    for section in (
        "monitor", "memory", "proactive", "intelligence", "actions", "patterns",
        "presence", "idle", "system", "semantic", "interaction", "api",
    ):
        chunk = data.get(section, {})
        if isinstance(chunk, dict):
            _fill(getattr(config, section), chunk, section)
    config.source_path = str(candidate)
    return config
