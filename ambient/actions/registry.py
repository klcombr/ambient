"""Action Engine: registered tools, validation, authorization policy, execution.

Guarantees:
  * the model cannot invent a tool or a parameter — everything is validated
    against a declared schema;
  * risk decides whether explicit user confirmation is required;
  * no arbitrary shell execution exists as a tool;
  * every state change is an event, so it is visible to the user.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import events as ev
from ..config import ActionsConfig
from ..events import EventBus
from ..models import ActionRequest, RiskLevel

log = logging.getLogger("ambient.actions")

Handler = Callable[[dict[str, Any]], dict[str, Any]]

RISK_ORDER = {"low": 0, "medium": 1, "high": 2}


@dataclass(frozen=True)
class ParamSpec:
    name: str
    type: str = "string"          # string | integer | number | boolean
    required: bool = True
    description: str = ""
    max_length: int = 2000
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: tuple[ParamSpec, ...]
    risk: RiskLevel
    handler: Handler = field(repr=False)
    permissions: tuple[str, ...] = ()
    always_confirm: bool = False

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "risk": self.risk,
            "permissions": list(self.permissions),
            "always_confirm": self.always_confirm,
            "parameters": [
                {
                    "name": p.name,
                    "type": p.type,
                    "required": p.required,
                    "description": p.description,
                    "choices": list(p.choices),
                }
                for p in self.params
            ],
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def unregister(self, name: str) -> bool:
        return self._tools.pop(name, None) is not None

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self._tools.values()]

    def validate(self, name: str, params: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        tool = self.get(name)
        if tool is None:
            return {}, [f"ferramenta desconhecida: {name}"]
        errors: list[str] = []
        clean: dict[str, Any] = {}
        supplied = params if isinstance(params, dict) else {}
        for spec in tool.params:
            if spec.name not in supplied or supplied[spec.name] in (None, ""):
                if spec.required:
                    errors.append(f"parâmetro obrigatório ausente: {spec.name}")
                continue
            value = supplied[spec.name]
            try:
                if spec.type == "string":
                    if not isinstance(value, str):
                        raise ValueError("esperado texto")
                    if len(value) > spec.max_length:
                        raise ValueError(f"máximo de {spec.max_length} caracteres")
                    if spec.choices and value not in spec.choices:
                        raise ValueError(f"valor inválido (use {', '.join(spec.choices)})")
                elif spec.type == "integer":
                    value = int(value)
                elif spec.type == "number":
                    value = float(value)
                elif spec.type == "boolean":
                    if not isinstance(value, bool):
                        raise ValueError("esperado booleano")
            except (TypeError, ValueError) as exc:
                errors.append(f"parâmetro {spec.name}: {exc}")
                continue
            clean[spec.name] = value
        unknown = set(supplied) - {spec.name for spec in tool.params}
        if unknown:
            errors.append(f"parâmetros desconhecidos: {', '.join(sorted(unknown))}")
        return clean, errors


class ActionEngine:
    def __init__(
        self,
        registry: ToolRegistry,
        config: ActionsConfig,
        bus: EventBus,
        clock: Callable[[], float] = time.time,
        auto_approve_low_risk: bool = False,
    ) -> None:
        self.registry = registry
        self.config = config
        self.bus = bus
        self.clock = clock
        self.auto_approve_low_risk = auto_approve_low_risk
        self._requests: dict[str, ActionRequest] = {}
        self._order: list[str] = []

    # -- policy -----------------------------------------------------------
    def policy_for(self, tool: Tool) -> tuple[bool, str]:
        if tool.name not in self.config.enabled:
            return False, f"ferramenta desativada na configuração: {tool.name}"
        missing = sorted(set(tool.permissions) - set(self.config.granted_permissions))
        if missing:
            return False, f"permissões não concedidas: {', '.join(missing)}"
        if tool.risk == "high" and not tool.always_confirm:
            return False, "ferramentas de risco alto exigem confirmação explícita"
        requires_confirmation = tool.always_confirm or tool.risk in self.config.confirm_risk
        return True, "confirmação necessária" if requires_confirmation else "execução permitida"

    # -- lifecycle --------------------------------------------------------
    def request(self, tool_name: str, params: dict[str, Any], reason: str = "", source: str = "user") -> tuple[ActionRequest | None, list[str]]:
        tool = self.registry.get(tool_name)
        if tool is None:
            return None, [f"ferramenta desconhecida: {tool_name}"]
        allowed, note = self.policy_for(tool)
        if not allowed:
            return None, [note]
        clean, errors = self.registry.validate(tool_name, params)
        if errors:
            return None, errors

        action = ActionRequest(
            tool=tool.name,
            params=clean,
            reason=reason,
            risk=tool.risk,
            requires_confirmation=tool.always_confirm or tool.risk in self.config.confirm_risk,
        )
        self._requests[action.id] = action
        self._order.append(action.id)
        self.bus.publish(ev.Names.ACTION_REQUESTED, {"action": action.to_dict(), "source": source}, source="actions")

        if not action.requires_confirmation or (self.auto_approve_low_risk and action.risk == "low"):
            self.approve(action.id)
        return action, []

    def approve(self, action_id: str, source: str = "user") -> tuple[ActionRequest | None, str]:
        action = self._requests.get(action_id)
        if action is None:
            return None, "ação não encontrada"
        if action.status not in {"pending", "approved"}:
            return action, f"ação já está em estado {action.status}"
        action.status = "approved"
        self.bus.publish(ev.Names.ACTION_APPROVED, {"action": action.to_dict()}, source="actions")
        tool = self.registry.get(action.tool)
        if tool is None:
            return self._fail(action, "ferramenta removida")
        try:
            result = tool.handler(action.params)
        except Exception as exc:  # noqa: BLE001 - tool failures are reported, not swallowed silently
            log.exception("tool %s raised", action.tool)
            return self._fail(action, str(exc))
        if not isinstance(result, dict):
            result = {"ok": False, "detail": "handler retornou valor inválido"}
        if not result.get("ok", False):
            return self._fail(action, str(result.get("detail") or result.get("error") or "falha na execução"))
        action.status = "completed"
        action.result = result
        self.bus.publish(ev.Names.ACTION_COMPLETED, {"action": action.to_dict()}, source="actions")
        return action, ""

    def _fail(self, action: ActionRequest, error: str) -> tuple[ActionRequest, str]:
        action.status = "failed"
        action.error = error
        self.bus.publish(ev.Names.ACTION_FAILED, {"action": action.to_dict(), "error": error}, source="actions")
        return action, error

    def reject(self, action_id: str, reason: str = "") -> tuple[ActionRequest | None, str]:
        action = self._requests.get(action_id)
        if action is None:
            return None, "ação não encontrada"
        if action.status != "pending":
            return action, f"ação já está em estado {action.status}"
        action.status = "rejected"
        self.bus.publish(ev.Names.ACTION_REJECTED, {"action": action.to_dict(), "reason": reason}, source="actions")
        return action, ""

    # -- reads ------------------------------------------------------------
    def get(self, action_id: str) -> ActionRequest | None:
        return self._requests.get(action_id)

    def pending(self) -> list[dict[str, Any]]:
        return [self._requests[i].to_dict() for i in self._order if self._requests[i].status == "pending"]

    def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        return [self._requests[i].to_dict() for i in self._order[-limit:]][::-1]
