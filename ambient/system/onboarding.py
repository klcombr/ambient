"""First-run onboarding.

The answers are written to the *user* config file (``~/.config/ambient/``) only
when that file does not exist yet, so nothing the user wrote is ever replaced.
Completion is recorded in the state directory, and every option stays editable
in the interface afterwards.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from .. import paths
from ..config import Config

log = logging.getLogger("ambient.onboarding")

DEFAULTS = {
    "startup": False,
    "monitoring": True,
    "memory": True,
    "proactive": True,
    "idle_detection": True,
}


def marker_path() -> Path:
    return paths.state_dir() / "onboarding.json"


class Onboarding:
    def __init__(self, config: Config, service=None) -> None:
        self.config = config
        self.service = service

    def needed(self) -> bool:
        if marker_path().is_file():
            return False
        return not paths.user_config_path().is_file()

    def state(self) -> dict[str, Any]:
        try:
            data = json.loads(marker_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return {
            "needed": self.needed(),
            "completed": bool(data.get("completed")),
            "choices": data.get("choices") or dict(DEFAULTS),
            "user_config": str(paths.user_config_path()),
            "user_config_exists": paths.user_config_path().is_file(),
            "choose_later": bool(data.get("choose_later")),
            "startup_supported": bool(self.service.available()[0]) if self.service is not None else False,
        }

    def complete(self, choices: dict[str, Any]) -> dict[str, Any]:
        clean = {}
        for key, default in DEFAULTS.items():
            value = choices.get(key, default)
            clean[key] = bool(value) if isinstance(value, bool) else bool(default)

        written = ""
        config_path = paths.user_config_path()
        if not config_path.is_file():
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(self._render(clean), encoding="utf-8")
            written = str(config_path)
            log.info("wrote first-run config to %s", written)

        # Apply in the running process immediately; the daemon does not restart.
        self.config.monitor.enabled = clean["monitoring"]
        self.config.proactive.enabled = clean["proactive"]
        self.config.memory.enable_inference_memory = clean["memory"]
        self.config.idle.enabled = clean["idle_detection"]

        startup_error = ""
        if clean["startup"] and self.service is not None:
            try:
                self.service.enable(start_now=True)
            except Exception as exc:  # noqa: BLE001 - onboarding must still complete
                startup_error = str(exc)
                log.warning("could not enable startup during onboarding: %s", exc)

        marker = marker_path()
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            json.dumps({"completed": True, "choices": clean, "config_written": written}, indent=2),
            encoding="utf-8",
        )
        return {
            "completed": True,
            "choices": clean,
            "config_written": written,
            "startup_error": startup_error,
        }

    def choose_later(self) -> dict[str, Any]:
        marker = marker_path()
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            json.dumps({"completed": False, "choose_later": True, "choices": dict(DEFAULTS)}, indent=2),
            encoding="utf-8",
        )
        return {"completed": False, "choose_later": True}

    @staticmethod
    def _render(choices: dict[str, bool]) -> str:
        return "\n".join(
            [
                "# Ambient — configuração criada na primeira execução.",
                "# Edite livremente; qualquer chave ausente usa o padrão interno.",
                "",
                "[monitor]",
                f"enabled = {str(choices['monitoring']).lower()}",
                "",
                "[memory]",
                f"enable_inference_memory = {str(choices['memory']).lower()}",
                "",
                "[proactive]",
                f"enabled = {str(choices['proactive']).lower()}",
                "",
                "[idle]",
                f"enabled = {str(choices['idle_detection']).lower()}",
                "",
            ]
        )
