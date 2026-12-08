"""Thin wrappers over desktop tools used by action handlers."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from dataclasses import dataclass

log = logging.getLogger("ambient.desktop")


@dataclass
class CommandResult:
    ok: bool
    stdout: str = ""
    stderr: str = ""
    code: int = 0


def run(argv: list[str], timeout: float = 5.0, input_text: str | None = None) -> CommandResult:
    """Run a fixed argv (never a shell string), bounded by timeout."""
    if not argv or not shutil.which(argv[0]):
        return CommandResult(ok=False, stderr=f"binary not available: {argv[0] if argv else '<empty>'}", code=127)
    try:
        proc = subprocess.run(
            argv,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**os.environ},
        )
    except subprocess.TimeoutExpired:
        return CommandResult(ok=False, stderr=f"timed out after {timeout}s", code=124)
    except OSError as exc:
        return CommandResult(ok=False, stderr=str(exc), code=126)
    return CommandResult(
        ok=proc.returncode == 0,
        stdout=proc.stdout.strip(),
        stderr=proc.stderr.strip(),
        code=proc.returncode,
    )


def notify(title: str, body: str, urgency: str = "normal") -> CommandResult:
    urgency = urgency if urgency in {"low", "normal", "critical"} else "normal"
    return run(["notify-send", "-a", "Ambient", "-u", urgency, title, body], timeout=4.0)


def clipboard_copy(text: str) -> CommandResult:
    if shutil.which("wl-copy"):
        return run(["wl-copy"], input_text=text, timeout=4.0)
    if shutil.which("xclip"):
        return run(["xclip", "-selection", "clipboard"], input_text=text, timeout=4.0)
    return CommandResult(ok=False, stderr="no clipboard tool (wl-copy/xclip) found", code=127)


def open_url(url: str) -> CommandResult:
    return run(["xdg-open", url], timeout=5.0)
