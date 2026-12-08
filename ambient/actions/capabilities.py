"""Capability discovery: load local capability manifests at runtime.

A capability is a TOML file describing extra tools and the permissions it needs.
Nothing from a manifest is imported until its declared permissions are actually
granted in config, so dropping a file in the directory cannot silently widen
what Ambient can do.
"""

from __future__ import annotations

import importlib
import logging
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .. import paths
from ..config import ActionsConfig
from .registry import ParamSpec, Tool, ToolRegistry

log = logging.getLogger("ambient.capabilities")


@dataclass
class CapabilityStatus:
    name: str
    ok: bool
    reason: str = ""
    tools: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)
    path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "reason": self.reason,
            "tools": self.tools,
            "permissions": self.permissions,
            "path": self.path,
        }


class CapabilityManager:
    def __init__(
        self,
        registry: ToolRegistry,
        config: ActionsConfig,
        base_dir: str | Path | None = None,
        importer: Callable[[str], Any] | None = None,
    ) -> None:
        self.registry = registry
        self.config = config
        self.base_dir = Path(base_dir).expanduser() if base_dir else (
            Path(config.capabilities_dir).expanduser() if config.capabilities_dir
            else paths.config_dir() / "capabilities"
        )
        self.importer = importer or importlib.import_module
        self.statuses: list[CapabilityStatus] = []
        self._loaded_tools: list[str] = []

    # -- discovery --------------------------------------------------------
    def load(self) -> list[CapabilityStatus]:
        for name in self._loaded_tools:
            self.registry.unregister(name)
        self._loaded_tools = []
        self.statuses = []

        if not self.base_dir.is_dir():
            return self.statuses

        for path in sorted(self.base_dir.glob("*.toml")):
            self.statuses.append(self._load_one(path))
        return self.statuses

    def _load_one(self, path: Path) -> CapabilityStatus:
        name = path.stem
        try:
            with path.open("rb") as handle:
                manifest = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            return CapabilityStatus(name=name, ok=False, reason=f"manifesto ilegível: {exc}", path=str(path))

        if manifest.get("enabled", True) is False:
            return CapabilityStatus(name=name, ok=False, reason="desativado no manifesto", path=str(path))

        declared = [str(p) for p in manifest.get("permissions", [])]
        missing = sorted(set(declared) - set(self.config.granted_permissions))
        if missing:
            return CapabilityStatus(
                name=name,
                ok=False,
                reason=f"permissões não concedidas: {', '.join(missing)}",
                permissions=declared,
                path=str(path),
            )

        tool_specs = manifest.get("tools") or []
        if not isinstance(tool_specs, list) or not tool_specs:
            return CapabilityStatus(name=name, ok=False, reason="nenhuma ferramenta declarada", path=str(path))

        loaded: list[str] = []
        for spec in tool_specs:
            try:
                tool = self._build_tool(spec, declared)
            except Exception as exc:  # noqa: BLE001 - bad manifest must not break startup
                log.warning("capability %s: %s", name, exc)
                for tool_name in loaded:
                    self.registry.unregister(tool_name)
                self._loaded_tools = [t for t in self._loaded_tools if t not in loaded]
                return CapabilityStatus(name=name, ok=False, reason=str(exc), permissions=declared, path=str(path))
            if self.registry.get(tool.name) is not None:
                for tool_name in loaded:
                    self.registry.unregister(tool_name)
                return CapabilityStatus(
                    name=name, ok=False, reason=f"ferramenta já registrada: {tool.name}",
                    permissions=declared, path=str(path),
                )
            self.registry.register(tool)
            loaded.append(tool.name)
            self._loaded_tools.append(tool.name)

        return CapabilityStatus(name=name, ok=True, tools=loaded, permissions=declared, path=str(path))

    def _build_tool(self, spec: dict[str, Any], declared: list[str]) -> Tool:
        name = str(spec.get("name") or "").strip()
        if not name:
            raise ValueError("ferramenta sem nome")
        handler_ref = str(spec.get("handler") or "")
        if ":" not in handler_ref:
            raise ValueError(f"handler inválido em {name}: use 'modulo:funcao'")
        module_name, function_path = handler_ref.split(":", 1)
        module = self.importer(module_name)
        target: Any = module
        for part in function_path.split("."):
            target = getattr(target, part)
        if not callable(target):
            raise ValueError(f"handler não é chamável: {handler_ref}")

        params = []
        for raw in spec.get("params", []):
            params.append(ParamSpec(
                name=str(raw.get("name")),
                type=str(raw.get("type", "string")),
                required=bool(raw.get("required", True)),
                description=str(raw.get("description", "")),
                max_length=int(raw.get("max_length", 2000)),
                choices=tuple(str(c) for c in raw.get("choices", [])),
            ))

        permissions = tuple(str(p) for p in spec.get("permissions", declared))
        risk = str(spec.get("risk", "medium"))
        if risk not in {"low", "medium", "high"}:
            raise ValueError(f"risco inválido em {name}: {risk}")

        return Tool(
            name=name,
            description=str(spec.get("description", "")),
            params=tuple(params),
            risk=risk,  # type: ignore[arg-type]
            handler=target,
            permissions=permissions,
            always_confirm=bool(spec.get("always_confirm", risk == "high")),
        )

    def summary(self) -> dict[str, Any]:
        return {
            "directory": str(self.base_dir),
            "granted_permissions": list(self.config.granted_permissions),
            "capabilities": [status.to_dict() for status in self.statuses],
        }
