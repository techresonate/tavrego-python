"""Action declarations. Definitions are immutable once the first connector request compiles them."""

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from . import jsondata
from .schema import compile_schema

EFFECTS = {"read": {"none"}, "reversible_mutation": {"required", "owner_policy"},
           "destructive_mutation": {"required"}, "external_commitment": {"required"}}
VERIFICATION = {"read": "authoritative-read", "external_commitment": "receipt-and-confirmation"}
EMPTY_PRECONDITIONS = {"type": "object", "properties": {}, "additionalProperties": False}


@dataclass(frozen=True)
class Action:
    definition: dict
    fingerprint: str
    allowed: Callable[[Any], bool]
    authorize: Callable[[Any, dict], bool]
    preview: Callable[[Any, dict], dict]
    execute: Optional[Callable]
    verify: Callable

    @property
    def key(self) -> str:
        return f"{self.definition['id']}@{self.definition['version']}"

    @property
    def is_read(self) -> bool:
        return self.definition["effect"] == "read"

    def reference(self) -> dict:
        return {"id": self.definition["id"], "version": self.definition["version"]}


@dataclass
class ActionBuilder:
    """Declare one action version. Every callback receives the resolved application user first.

    - ``allowed(user)``: optional action-level check for capabilities and dispatch.
    - ``authorize(user, input)``: current access to the specific records, before each preview,
      execute and verify, including duplicate delivery. Return True to allow.
    - ``preview(user, input)``: ``{"summary", "before", "after", "preconditions"}``.
    - ``execute(user, input, operation)``: writes only. Return ``{"outcome": "succeeded", "output": ...}``
      or ``{"outcome": "failed", "reason": public_text}``. Runs inside the receipt transaction.
    - ``verify(user, input, receipt)``: the current authorized state in the output schema.
    """

    id: str
    definition: dict = field(default_factory=dict)
    callbacks: dict = field(default_factory=dict)
    compiled: bool = False

    def __post_init__(self):
        self.definition = {"id": self.id, "version": "1", "effect": "read", "executionTimeoutMs": 2000, "description": self.id}

    def _set(self, name, value):
        if self.compiled:
            raise RuntimeError("Actions must be declared before handling connector requests.")
        self.definition[name] = value
        return self

    def _callback(self, name, value):
        if self.compiled:
            raise RuntimeError("Actions must be declared before handling connector requests.")
        if not callable(value):
            raise TypeError(f"{name} must be callable.")
        self.callbacks[name] = value
        return self

    def label(self, value: str): return self._set("label", value)
    def description(self, value: str): return self._set("description", value)
    def version(self, value: str): return self._set("version", value)
    def effect(self, value: str): return self._set("effect", value)
    def approval(self, value: str): return self._set("approval", value)
    def timeout(self, milliseconds: int): return self._set("executionTimeoutMs", milliseconds)
    def resolution(self, value: dict): return self._set("resolution", value)
    def input(self, schema: dict): return self._set("inputSchema", schema)
    def output(self, schema: dict): return self._set("outputSchema", schema)
    def preconditions(self, schema: dict): return self._set("preconditionsSchema", schema)
    def allowed(self, callback): return self._callback("allowed", callback)
    def authorize(self, callback): return self._callback("authorize", callback)
    def preview(self, callback): return self._callback("preview", callback)
    def execute(self, callback): return self._callback("execute", callback)
    def verify(self, callback): return self._callback("verify", callback)

    def compile(self) -> Action:
        definition = dict(self.definition)
        effect = definition["effect"]
        read = effect == "read"
        definition.setdefault("approval", "none" if read else "required")
        definition.setdefault("retryPolicy", "reconcile-only")
        definition.setdefault("idempotency", "operation-id")
        definition.setdefault("verification", VERIFICATION.get(effect, "receipt-and-readback"))
        definition.setdefault("preconditionsSchema", EMPTY_PRECONDITIONS)
        callbacks = self.callbacks
        if ("inputSchema" not in definition or "outputSchema" not in definition
                or not {"authorize", "preview", "verify"} <= callbacks.keys() or (not read and "execute" not in callbacks)):
            raise ValueError("Declare the input, output, authorization, preview and verification for each action, and execution for writes.")
        label, description, timeout = definition.get("label"), definition["description"], definition["executionTimeoutMs"]
        if (not isinstance(definition["id"], str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{1,99}", definition["id"])
                or not isinstance(definition["version"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", definition["version"])
                or not jsondata.text(description, 1000) or jsondata.trim(description) != description or "\x00" in description
                or (label is not None and (not jsondata.text(label, 120) or jsondata.trim(label) != label or re.search(r"[\x00-\x1f]", label)))
                or type(timeout) is not int or not 50 <= timeout <= 10_000):
            raise ValueError("Invalid action ID, version, label, description or timeout.")
        if effect not in EFFECTS or definition["approval"] not in EFFECTS[effect]:
            raise ValueError("The action effect and approval settings are incompatible.")
        for name in ("inputSchema", "outputSchema", "preconditionsSchema"):
            definition[name] = compile_schema(definition[name])
        if definition["inputSchema"].get("type") != "object":
            raise ValueError("The input schema must describe an object.")
        if "resolution" in definition:
            resolution = definition["resolution"]
            if not isinstance(resolution, dict) or not jsondata.bounded(resolution):
                raise ValueError("Input resolution must be a bounded JSON object.")
            encoded = jsondata.canonical(resolution)
            if len(encoded.encode("utf-8")) > 8192:
                raise ValueError("Input resolution exceeds 8 KiB.")
            definition["resolution"] = jsondata.parse(encoded)
        self.compiled = True
        return Action(definition, jsondata.fingerprint(definition), callbacks.get("allowed", lambda user: True),
                      callbacks["authorize"], callbacks["preview"], callbacks.get("execute"), callbacks["verify"])


class Registry:
    def __init__(self):
        self._builders: list[ActionBuilder] = []
        self._actions: Optional[dict] = None

    def action(self, action_id: str) -> ActionBuilder:
        if self._actions is not None:
            raise RuntimeError("Actions must be declared before handling connector requests.")
        builder = ActionBuilder(action_id)
        self._builders.append(builder)
        return builder

    def actions(self) -> dict:
        if self._actions is None:
            actions = {}
            for builder in self._builders:
                action = builder.compile()
                if action.key in actions:
                    raise ValueError("An action version is declared twice.")
                actions[action.key] = action
            self._actions = actions
        return self._actions
