"""Central tool registry for Mio — native LLM function calling.

Every tool (plugin, desktop action, built-in) is registered here with
a Groq/OpenAI-compatible schema and a Python handler.  The registry
provides:

* ``get_all_schemas()`` — the ``tools`` payload for the chat completion.
* ``execute_tool(name, arguments)`` �� parse-free dispatch after the LLM
  returns a ``tool_calls`` response.

Registering a tool
------------------
Direct::

    registry.register_tool(
        schema={
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get current weather for a city",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "city": {"type": "string", "description": "City name"}
                    },
                    "required": ["city"],
                },
            },
        },
        handler=get_weather,
    )

Decorator::

    @registry.tool(
        name="get_joke",
        description="Tell a random joke",
        parameters={"type": "object", "properties": {}, "required": []},
    )
    def get_joke() -> str:
        ...
"""

from __future__ import annotations

import json

from permissions import ActionPermissions, run_tool_action

import logging
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("mio")


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RegisteredTool:
    """An immutable record pairing a tool schema with its handler."""

    schema: dict[str, Any]
    handler: Callable[..., str]
    requires_confirmation: bool = False

    @property
    def name(self) -> str:
        return self.schema["function"]["name"]


# ---------------------------------------------------------------------------
# ToolRegistry
# ---------------------------------------------------------------------------

class ToolRegistry:
    """Manages tool schemas and dispatches tool calls from the LLM."""

    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    # -- registration -------------------------------------------------------

    def register_tool(
        self,
        schema: dict[str, Any],
        handler: Callable[..., str],
        *,
        requires_confirmation: bool = False,
    ) -> None:
        """Register a tool with its schema and handler.

        Parameters
        ----------
        schema:
            A dict following the Groq/OpenAI tool format::

                {"type": "function", "function": {"name": ..., "description": ..., "parameters": ...}}

        handler:
            A callable invoked as ``handler(**arguments)`` when the LLM
            selects this tool.  Must return a ``str``.
        requires_confirmation:
            If ``True``, the caller should ask the user for confirmation
            before executing (e.g. destructive desktop actions).

        Raises
        ------
        ValueError
            If the schema fails structural validation.
        """
        _validate_schema(schema)
        name = schema["function"]["name"]

        if name in self._tools:
            log.warning("Overwriting existing tool: %s", name)

        self._tools[name] = RegisteredTool(
            schema=schema,
            handler=handler,
            requires_confirmation=requires_confirmation,
        )
        log.debug("Registered tool: %s", name)

    def tool(
        self,
        *,
        name: str,
        description: str,
        parameters: dict[str, Any] | None = None,
        requires_confirmation: bool = False,
    ) -> Callable:
        """Decorator factory for inline tool registration.

        Usage::

            @registry.tool(
                name="get_joke",
                description="Tell a random joke",
            )
            def get_joke() -> str:
                ...
        """
        schema = _build_schema(name, description, parameters)

        def decorator(fn: Callable[..., str]) -> Callable[..., str]:
            self.register_tool(
                schema=schema,
                handler=fn,
                requires_confirmation=requires_confirmation,
            )
            return fn

        return decorator

    # -- query --------------------------------------------------------------

    def get_all_schemas(self) -> list[dict[str, Any]]:
        """Return the list of tool schemas for the ``tools`` API parameter."""
        return [t.schema for t in self._tools.values()]

    def get_tool(self, name: str) -> RegisteredTool | None:
        """Look up a registered tool by name."""
        return self._tools.get(name)

    def has_tool(self, name: str) -> bool:
        return name in self._tools

    @property
    def tool_count(self) -> int:
        return len(self._tools)

    def list_tools(self) -> list[str]:
        """Return the names of all registered tools."""
        return list(self._tools)

    # -- execution ----------------------------------------------------------

    def execute_tool(
        self, name: str, arguments: dict[str, Any], permissions: ActionPermissions | None = None,
    ) -> str:
        """Call the handler for *name* with *arguments*.

        Returns
        -------
        A string result suitable for a ``role: "tool"`` message.  If the
        tool is not found or the handler raises, a safe error string is
        returned instead (the LLM loop must never crash).
        """
        tool = self._tools.get(name)
        if tool is None:
            log.error("Tool not found: %s", name)
            return f"Error: unknown tool '{name}'."

        return run_tool_action(
            name, json.dumps(arguments, ensure_ascii=False),
            lambda: self._invoke(tool, arguments), permissions or ActionPermissions(),
            requires_confirmation=tool.requires_confirmation,
        )

    def _invoke(self, tool: RegisteredTool, arguments: dict[str, Any]) -> str:
        name = tool.name
        try:
            result = tool.handler(**arguments)
            if not isinstance(result, str):
                result = str(result)
            return result
        except TypeError as exc:
            log.error("Tool '%s' argument error: %s", name, exc)
            return f"Error calling {name}: bad arguments — {exc}"
        except Exception as exc:
            log.error("Tool '%s' execution error: %s", name, exc)
            return f"Error calling {name}: {exc}"

    def needs_confirmation(self, name: str) -> bool:
        """Return whether the tool requires user confirmation."""
        tool = self._tools.get(name)
        return tool.requires_confirmation if tool else False


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

registry = ToolRegistry()
"""The global tool registry.  All modules register into this instance."""


# ---------------------------------------------------------------------------
# Schema helpers
# ---------------------------------------------------------------------------

_EMPTY_PARAMS: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "required": [],
}


def _build_schema(
    name: str,
    description: str,
    parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct a Groq/OpenAI-compatible tool schema dict."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters or _EMPTY_PARAMS,
        },
    }


def _validate_schema(schema: dict[str, Any]) -> None:
    """Raise ``ValueError`` if *schema* is structurally invalid.

    Checks the minimum structure required by the Groq API — not a full
    JSON Schema validator, just enough to catch typos at registration
    time rather than at runtime.
    """
    if not isinstance(schema, dict):
        raise ValueError(f"Schema must be a dict, got {type(schema).__name__}")

    if schema.get("type") != "function":
        raise ValueError("Schema top-level 'type' must be 'function'")

    fn = schema.get("function")
    if not isinstance(fn, dict):
        raise ValueError("Schema must contain a 'function' dict")

    if not isinstance(fn.get("name"), str) or not fn["name"]:
        raise ValueError("Schema 'function.name' must be a non-empty string")

    if not isinstance(fn.get("description"), str):
        raise ValueError("Schema 'function.description' must be a string")

    params = fn.get("parameters")
    if params is not None:
        if not isinstance(params, dict):
            raise ValueError("Schema 'function.parameters' must be a dict")
        if params.get("type") != "object":
            raise ValueError("Schema 'function.parameters.type' must be 'object'")
        if not isinstance(params.get("properties"), dict):
            raise ValueError("Schema 'function.parameters.properties' must be a dict")
