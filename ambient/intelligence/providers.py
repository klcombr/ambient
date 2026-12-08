"""Provider abstraction: no single AI vendor is required.

* `LocalProvider` — deterministic, offline, grounded replies. Always available.
* `OpenAICompatibleProvider` — any /v1/chat/completions endpoint (Ollama, llama.cpp,
  LM Studio, vLLM, OpenAI, Gemini compat, ...). Only used when `allow_remote`
  is enabled in config, so ambient data never leaves the machine by surprise.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

log = logging.getLogger("ambient.provider")


class ProviderError(RuntimeError):
    pass


class Provider(Protocol):
    name: str

    def available(self) -> bool: ...
    def complete(self, system: str, messages: list[dict[str, str]], max_tokens: int = 400) -> str: ...


@dataclass
class LocalProvider:
    """Offline provider.

    It does not pretend to be an LLM: it composes an answer from the grounded
    facts the engine supplies (context + memories), so chat still works with no
    network and no model installed.
    """

    name: str = "local"

    def available(self) -> bool:
        return True

    def complete(self, system: str, messages: list[dict[str, str]], max_tokens: int = 400) -> str:
        question = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
        facts = [part.strip() for part in system.split("\n") if part.strip().startswith(("-", "•"))]
        lines = ["Modo local (nenhum modelo conectado). Respondo com o que consigo observar:"]
        if facts:
            lines.extend(facts[:8])
        if question:
            lines.append(f"Pergunta: {question.strip()}")
        if not facts:
            lines.append("Ainda não há contexto ou memórias suficientes para responder.")
        lines.append("Para respostas generativas, configure [intelligence] provider = \"openai\" e allow_remote = true.")
        return "\n".join(lines)


@dataclass
class OpenAICompatibleProvider:
    base_url: str
    model: str
    api_key_env: str = "AMBIENT_API_KEY"
    timeout: float = 20.0
    temperature: float = 0.2
    name: str = "openai-compatible"
    transport: Callable[[urllib.request.Request, float], bytes] | None = field(default=None, repr=False)

    def available(self) -> bool:
        return bool(self.base_url and self.model)

    def api_key(self) -> str:
        return os.environ.get(self.api_key_env, "").strip()

    def _url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _post(self, request: urllib.request.Request, timeout: float) -> bytes:
        if self.transport is not None:
            return self.transport(request, timeout)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - user-configured endpoint
                return response.read()
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            raise ProviderError(f"HTTP {exc.code}: {body}") from exc
        except urllib.error.URLError as exc:
            raise ProviderError(f"network error: {exc.reason}") from exc
        except TimeoutError as exc:
            raise ProviderError("timeout") from exc

    def complete(self, system: str, messages: list[dict[str, str]], max_tokens: int = 400) -> str:
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, *messages],
        }
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        key = self.api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(self._url(), data=data, headers=headers, method="POST")
        raw = self._post(request, self.timeout)
        try:
            parsed = json.loads(raw.decode("utf-8"))
            content = parsed["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError(f"unexpected provider response: {raw[:200]!r}") from exc
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("empty completion")
        return content.strip()


def build_provider(config) -> Provider:
    """Instantiate from IntelligenceConfig. Local is always the fallback."""
    if config.provider == "openai":
        return OpenAICompatibleProvider(
            base_url=config.base_url,
            model=config.model,
            api_key_env=config.api_key_env,
            timeout=config.timeout_seconds,
            temperature=config.temperature,
        )
    return LocalProvider()
