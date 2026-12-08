"""Local HTTP API + static interface for Ambient.

Loopback-only. Mutations require a same-origin request, so a random website
cannot toggle monitoring or approve an action through the user's browser.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .runtime import AmbientRuntime
from .system.service_manager import ServiceError

log = logging.getLogger("ambient.api")

WEB_ROOT = Path(__file__).resolve().parent / "interface" / "web"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


class _Handler(BaseHTTPRequestHandler):
    server_version = "Ambient/0.4"
    runtime: AmbientRuntime
    protocol_version = "HTTP/1.1"

    # -- helpers ----------------------------------------------------------
    def log_message(self, fmt: str, *args: Any) -> None:  # quieter default logging
        log.debug("%s - %s", self.address_string(), fmt % args)

    def handle_one_request(self) -> None:
        # Browsers drop idle keep-alive sockets; that is not an error worth a traceback.
        try:
            super().handle_one_request()
        except (ConnectionResetError, BrokenPipeError, TimeoutError):
            self.close_connection = True

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _error(self, status: int, message: str) -> None:
        self._send_json({"error": message}, status)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 1_000_000:
            raise ValueError("payload muito grande")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"JSON inválido: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("corpo deve ser um objeto JSON")
        return data

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True  # curl / local CLI
        try:
            host = urlparse(origin).hostname or ""
        except ValueError:
            return False
        return host in LOOPBACK_HOSTS

    # -- verbs ------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        try:
            if path.startswith("/api/"):
                self._route_get(path, query)
            else:
                self._serve_static(path)
        except Exception:  # noqa: BLE001
            log.exception("GET %s failed", path)
            self._error(500, "erro interno")

    def do_POST(self) -> None:  # noqa: N802
        if not self._same_origin():
            self._error(403, "origem não permitida")
            return
        parsed = urlparse(self.path)
        try:
            body = self._read_json()
        except ValueError as exc:
            self._error(400, str(exc))
            return
        try:
            self._route_post(parsed.path, body)
        except Exception:  # noqa: BLE001
            log.exception("POST %s failed", parsed.path)
            self._error(500, "erro interno")

    def do_PATCH(self) -> None:  # noqa: N802
        if not self._same_origin():
            self._error(403, "origem não permitida")
            return
        parsed = urlparse(self.path)
        try:
            body = self._read_json()
        except ValueError as exc:
            self._error(400, str(exc))
            return
        parts = [p for p in parsed.path.split("/") if p]
        try:
            if len(parts) == 3 and parts[:2] == ["api", "memories"]:
                updated = self.runtime.memory.edit(int(parts[2]), **body)
                if updated is None:
                    self._error(404, "memória não encontrada")
                else:
                    self._send_json({"memory": updated.to_dict()})
                return
            if len(parts) == 3 and parts[:2] == ["api", "preferences"]:
                updated = self.runtime.edit_preference(int(parts[2]), body)
                if updated is None:
                    self._error(404, "preferência não encontrada")
                else:
                    self._send_json({"preference": updated})
                return
        except ValueError as exc:
            self._error(400, str(exc))
            return
        self._error(404, "rota não encontrada")

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._same_origin():
            self._error(403, "origem não permitida")
            return
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        if parts[:2] == ["api", "memories"]:
            if len(parts) == 3:
                ok = self.runtime.memory.forget(int(parts[2]))
                self._send_json({"deleted": ok})
                return
            count = self.runtime.memory.clear(kind=query.get("kind") or None)
            self._send_json({"deleted": count})
            return
        if len(parts) == 3 and parts[:2] == ["api", "workspaces"]:
            deleted = self.runtime.delete_workspace(int(parts[2]))
            self._send_json({"deleted": deleted})
            return
        if len(parts) == 3 and parts[:2] == ["api", "preferences"]:
            try:
                deleted = self.runtime.delete_preference(int(parts[2]))
            except ValueError:
                self._error(400, "id inválido")
                return
            self._send_json({"deleted": deleted})
            return
        self._error(404, "rota não encontrada")

    # -- GET routes -------------------------------------------------------
    def _route_get(self, path: str, query: dict[str, str]) -> None:
        runtime = self.runtime
        if path in {"/api/health", "/api/state"}:
            self._send_json(runtime.state())
            return
        if path == "/api/context":
            context = runtime.coordinator.current
            self._send_json({"context": context.to_dict() if context else None, "window": runtime.context.state().to_dict()})
            return
        if path == "/api/events":
            self._send_json({"events": runtime.events(int(query.get("limit", 60)))})
            return
        if path == "/api/memories":
            records = runtime.memory.recall(
                query.get("q", ""),
                limit=int(query.get("limit", 40)),
                kind=query.get("kind") or None,
            )
            self._send_json({"memories": [r.to_dict() for r in records], "stats": runtime.memory.stats()})
            return
        if path == "/api/patterns":
            patterns = runtime.patterns.patterns()
            self._send_json({
                "stats": runtime.patterns.stats(),
                "patterns": [pattern.to_dict() for pattern in patterns],
                "feedback": runtime.patterns.feedback_summary(),
            })
            return
        if path == "/api/predictions":
            self._send_json({"predictions": [p.to_dict() for p in runtime.predictions()]})
            return
        if path == "/api/workspaces":
            self._send_json({"workspaces": runtime.workspaces()})
            return
        if path == "/api/capabilities":
            self._send_json(runtime.capabilities_summary())
            return
        if path == "/api/suggestions":
            include_all = query.get("all") in {"1", "true"}
            data = runtime.proactive.all_suggestions() if include_all else runtime.proactive.active_suggestions()
            self._send_json({"suggestions": data})
            return
        if path == "/api/actions":
            self._send_json({"pending": runtime.actions.pending(), "recent": runtime.actions.recent(30)})
            return
        if path == "/api/tools":
            self._send_json({"tools": runtime.tools()})
            return
        if path == "/api/config":
            self._send_json({"config": runtime.redacted_config()})
            return
        if path == "/api/semantic":
            self._send_json(runtime.semantic_payload())
            return
        if path == "/api/semantic/graph":
            payload = runtime.semantic_payload()
            self._send_json({"graph": payload.get("graph") or {}, "context": payload.get("context")})
            return
        if path == "/api/sources":
            self._send_json({"sources": runtime.semantic.sources_state()})
            return
        if path == "/api/idle":
            self._send_json({"idle": runtime.idle_state()})
            return
        if path == "/api/interaction":
            self._send_json({"interaction": runtime.interaction_payload()})
            return
        if path == "/api/system":
            self._send_json({"system": runtime.system_summary()})
            return
        if path == "/api/system/logs":
            try:
                lines = int(query.get("lines", 40))
            except ValueError:
                lines = 40
            self._send_json(runtime.system_logs(lines))
            return
        if path == "/api/doctor":
            self._send_json(runtime.doctor())
            return
        if path == "/api/onboarding":
            self._send_json(runtime.onboarding_state())
            return
        self._error(404, "rota não encontrada")

    # -- POST routes ------------------------------------------------------
    def _route_post(self, path: str, body: dict[str, Any]) -> None:
        runtime = self.runtime
        parts = [p for p in path.split("/") if p]

        if path == "/api/monitoring":
            runtime.set_monitoring(bool(body.get("enabled", True)))
            self._send_json({"monitoring": runtime.config.monitor.enabled})
            return
        if path == "/api/silent":
            runtime.set_silent(bool(body.get("enabled", False)))
            self._send_json({"silent": runtime.proactive.silent})
            return
        if path == "/api/proactive":
            runtime.set_proactive(bool(body.get("enabled", True)))
            self._send_json({"proactive": runtime.proactive.enabled})
            return
        if path == "/api/analyze":
            self._send_json(runtime.analyze())
            return
        if path == "/api/workspaces":
            try:
                workspace = runtime.save_workspace(
                    str(body.get("name", "")),
                    [str(app) for app in body.get("apps", [])] or None,
                    str(body["category"]) if body.get("category") else None,
                )
            except ValueError as exc:
                self._error(400, str(exc))
                return
            self._send_json({"workspace": workspace})
            return
        if path == "/api/capabilities/reload":
            self._send_json(runtime.reload_capabilities())
            return
        if path == "/api/presence":
            runtime.set_presence(bool(body.get("enabled", False)))
            self._send_json({"presence": runtime.presence.stats()})
            return
        if path == "/api/chat":
            message = str(body.get("message", "")).strip()
            if not message:
                self._error(400, "mensagem vazia")
                return
            self._send_json(runtime.chat(message[:2000]))
            return
        if path == "/api/memories":
            try:
                record = runtime.memory.remember(
                    kind=str(body.get("kind", "preference")),
                    category=str(body.get("category", "general")),
                    key=str(body.get("key", "")).strip(),
                    value=str(body.get("value", "")).strip(),
                    confidence=float(body.get("confidence", 1.0)),
                    source="user",
                    tags=[str(t) for t in body.get("tags", []) if str(t).strip()],
                    ttl_seconds=body.get("ttl_seconds"),
                )
            except (TypeError, ValueError) as exc:
                self._error(400, f"memória inválida: {exc}")
                return
            if not record.key or not record.value:
                self._error(400, "key e value são obrigatórios")
                return
            self._send_json({"memory": record.to_dict()})
            return
        if path == "/api/memories/purge":
            self._send_json({"removed": runtime.store.purge_expired()})
            return
        if path == "/api/actions":
            action, errors = runtime.actions.request(
                str(body.get("tool", "")),
                body.get("params") or {},
                reason=str(body.get("reason", "")),
            )
            if errors:
                self._error(400, "; ".join(errors))
                return
            self._send_json({"action": action.to_dict() if action else None})
            return

        if len(parts) == 4 and parts[:2] == ["api", "actions"]:
            action_id, verb = parts[2], parts[3]
            if verb == "approve":
                action, error = runtime.actions.approve(action_id)
                if action is None:
                    self._error(404, error)
                else:
                    self._send_json({"action": action.to_dict(), "error": error})
                return
            if verb == "reject":
                action, error = runtime.actions.reject(action_id, str(body.get("reason", "")))
                if action is None:
                    self._error(404, error)
                else:
                    self._send_json({"action": action.to_dict(), "error": error})
                return

        if len(parts) == 4 and parts[:2] == ["api", "suggestions"] and parts[3] == "dismiss":
            ok = runtime.proactive.dismiss(parts[2])
            self._send_json({"dismissed": ok})
            return

        if len(parts) == 4 and parts[:2] == ["api", "workspaces"] and parts[3] == "restore":
            action, errors = runtime.restore_workspace(int(parts[2]))
            if errors:
                self._error(400, "; ".join(errors))
                return
            self._send_json({"action": action})
            return

        if path == "/api/semantic/share":
            try:
                result = runtime.share_context(
                    str(body.get("kind", "text")),
                    {
                        "text": body.get("text"),
                        "name": body.get("name"),
                        "url": body.get("url"),
                        "path": body.get("path"),
                    },
                )
            except ValueError as exc:
                self._error(400, str(exc))
                return
            self._send_json({**result, "semantic": runtime.semantic.as_payload()})
            return

        if len(parts) == 3 and parts[:2] == ["api", "sources"]:
            try:
                sources = runtime.set_source_enabled(str(parts[2]), bool(body.get("enabled", True)))
            except ValueError as exc:
                self._error(400, str(exc))
                return
            self._send_json({"sources": sources})
            return

        if path == "/api/interaction":
            try:
                if "enabled" in body:
                    runtime.set_interaction_enabled(bool(body["enabled"]))
                if "questions_per_hour" in body or "cooldown_seconds" in body:
                    runtime.configure_interaction(
                        None if "questions_per_hour" not in body else int(body["questions_per_hour"]),
                        None if "cooldown_seconds" not in body else float(body["cooldown_seconds"]),
                    )
                voluntary = body.get("voluntary")
                if voluntary:
                    if not isinstance(voluntary, dict):
                        raise ValueError("voluntary deve ser um objeto")
                    runtime.record_voluntary_answer(
                        str(voluntary.get("pref_key", "")),
                        str(voluntary.get("kind", "activity")),
                        str(voluntary.get("value", "")),
                        str(voluntary.get("label", "")),
                    )
            except (TypeError, ValueError) as exc:
                self._error(400, str(exc))
                return
            self._send_json({"interaction": runtime.interaction_payload()})
            return

        if len(parts) == 4 and parts[:2] == ["api", "questions"] and parts[3] in {"answer", "dismiss"}:
            question_id = parts[2]
            try:
                if parts[3] == "answer":
                    result = runtime.answer_question(question_id, str(body.get("answer", "")))
                else:
                    result = {"question": runtime.dismiss_question(question_id)}
            except ValueError as exc:
                self._error(400, str(exc))
                return
            self._send_json({**result, "interaction": runtime.interaction_payload()})
            return

        if path == "/api/idle":
            if "enabled" in body:
                runtime.set_idle_enabled(bool(body["enabled"]))
            if "threshold_seconds" in body:
                try:
                    runtime.set_idle_threshold(float(body["threshold_seconds"]))
                except (TypeError, ValueError):
                    self._error(400, "threshold_seconds inválido")
                    return
            if "idle" in body:
                runtime.idle.set_manual(bool(body["idle"]))
            self._send_json({"idle": runtime.idle_state()})
            return

        if len(parts) == 3 and parts[:2] == ["api", "system"]:
            action = parts[2]
            try:
                result = runtime.system_action(action, body)
            except ServiceError as exc:
                self._error(409, str(exc))
                return
            except ValueError as exc:
                self._error(400, str(exc))
                return
            self._send_json(result)
            return

        if path == "/api/onboarding":
            action = str(body.get("action", "complete"))
            if action == "defer":
                self._send_json(runtime.defer_onboarding())
                return
            choices = body.get("choices")
            if choices is not None and not isinstance(choices, dict):
                self._error(400, "choices deve ser um objeto")
                return
            self._send_json(runtime.complete_onboarding(choices or {}))
            return

        self._error(404, "rota não encontrada")

    # -- static -----------------------------------------------------------
    def _serve_static(self, path: str) -> None:
        relative = "index.html" if path in {"", "/"} else path.lstrip("/")
        candidate = (WEB_ROOT / relative).resolve()
        if WEB_ROOT not in candidate.parents and candidate != WEB_ROOT:
            self._error(403, "fora do diretório web")
            return
        if not candidate.is_file():
            # SPA-style fallback so deep links still render the interface
            candidate = WEB_ROOT / "index.html"
            if not candidate.is_file():
                self._error(404, "não encontrado")
                return
        body = candidate.read_bytes()
        ctype = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in {"application/javascript", "application/json"}:
            ctype = f"{ctype}; charset=utf-8"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)


class ApiServer:
    def __init__(self, runtime: AmbientRuntime, host: str = "127.0.0.1", port: int = 8765) -> None:
        self.runtime = runtime
        self.host = host
        self.port = port
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> int:
        handler = type("BoundHandler", (_Handler,), {"runtime": self.runtime})
        self._server = ThreadingHTTPServer((self.host, self.port), handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, name="ambient-api", daemon=True)
        self._thread.start()
        log.info("api listening on http://%s:%d", self.host, self.port)
        return self.port

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"
