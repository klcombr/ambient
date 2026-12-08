"""Single-instance lock so two daemons never share a database and a port."""

from __future__ import annotations

import errno
import fcntl
import logging
import os
from pathlib import Path

log = logging.getLogger("ambient.lock")


class InstanceLock:
    """Advisory ``flock`` on a pid file; released automatically if the process dies."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._handle = None
        self._held = False

    def acquire(self) -> tuple[bool, str]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            owner = ""
            try:
                handle.seek(0)
                owner = handle.read().strip()
            except OSError:
                pass
            handle.close()
            if exc.errno in {errno.EACCES, errno.EAGAIN}:
                return False, f"outra instância já está em execução (pid {owner or '?'})"
            return False, f"não foi possível obter o lock: {exc}"
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        self._handle = handle
        self._held = True
        return True, "lock adquirido"

    def release(self) -> None:
        if self._handle is None:
            return
        try:
            if self._held:
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
            self._handle.close()
        except OSError:
            pass
        finally:
            self._handle = None
            self._held = False

    def owner(self) -> str:
        try:
            return self.path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    @property
    def held(self) -> bool:
        return self._held
