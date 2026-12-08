"""Handler da capacidade de exemplo. Não faz parte do núcleo do Ambient."""

from __future__ import annotations

import datetime as dt
import shutil
import subprocess


def now(params: dict) -> dict:
    label = str(params.get("label") or "agora").strip()
    stamp = dt.datetime.now().strftime("%H:%M")
    if not shutil.which("notify-send"):
        return {"ok": False, "detail": "notify-send indisponível"}
    proc = subprocess.run(
        ["notify-send", "-a", "Ambient", "-u", "low", "Ambient · capacidade externa", f"{label}: {stamp}"],
        capture_output=True, text=True, timeout=4, check=False,
    )
    return {"ok": proc.returncode == 0, "detail": proc.stderr or f"{label}: {stamp}"}
