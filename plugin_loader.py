"""Auto-discovery plugin system for Mio.

Drop a .py file into the plugins/ folder and it's live on next startup.

Supports two plugin contracts:

**New-style (tool calling)**::

    PLUGIN_NAME: str
    TOOL_SCHEMA: dict          — {"name": ..., "description": ..., "parameters": ...}
    def run(**kwargs) -> str    — keyword arguments come from LLM tool_calls

**Legacy (trigger matching)**::

    PLUGIN_NAME: str
    TRIGGERS: list[str]        — keywords that activate this plugin
    def run(command: str) -> str

Plugins that export *both* ``TOOL_SCHEMA`` and ``TRIGGERS`` are registered
as tools AND kept in the trigger map (useful during migration).
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from typing import Any

from tool_registry import registry

log = logging.getLogger("mio")

PLUGINS_DIR: Path = Path(__file__).parent / "plugins"

# Internal registries
_trigger_map: dict[str, Any] = {}
_plugins: dict[str, Any] = {}


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def discover() -> dict[str, Any]:
    """Scan the plugins/ folder, load every valid module, and register tools.

    Returns a dict of ``{plugin_name: module}`` for all successfully
    loaded plugins (both new-style and legacy).
    """
    _trigger_map.clear()
    _plugins.clear()

    if not PLUGINS_DIR.exists():
        PLUGINS_DIR.mkdir(parents=True)
        log.info("Created plugins/ directory.")
        return _plugins

    for path in sorted(PLUGINS_DIR.glob("*.py")):
        if path.name.startswith("_"):
            continue
        _load_plugin(path)

    log.info(
        "Plugin discovery complete: %d loaded (%d tool-style, %d trigger-only).",
        len(_plugins),
        _count_tool_plugins(),
        len(_plugins) - _count_tool_plugins(),
    )
    return _plugins


def _load_plugin(path: Path) -> None:
    """Load a single plugin module and register it appropriately."""
    try:
        module = _import_module(path)
    except Exception as exc:
        log.error("Failed to import plugin %s: %s", path.name, exc)
        return

    name = getattr(module, "PLUGIN_NAME", None)
    run_fn = getattr(module, "run", None)

    if not name or not callable(run_fn):
        log.warning("Plugin %s missing PLUGIN_NAME or run() — skipped.", path.name)
        return

    _plugins[name] = module

    # -- New-style: TOOL_SCHEMA -------------------------------------------
    tool_schema = getattr(module, "TOOL_SCHEMA", None)
    if isinstance(tool_schema, dict):
        _register_tool_plugin(module, name, tool_schema, run_fn)

    # -- Legacy: TRIGGERS (also kept if both are present) -----------------
    triggers = getattr(module, "TRIGGERS", None)
    if isinstance(triggers, list) and triggers:
        for trigger in triggers:
            _trigger_map[trigger.lower()] = module
        if tool_schema is None:
            log.info("Loaded legacy plugin: %s (triggers: %s)", name, ", ".join(triggers))


def _register_tool_plugin(
    module: Any,
    name: str,
    tool_schema: dict[str, Any],
    run_fn: Any,
) -> None:
    """Wrap a plugin's TOOL_SCHEMA and run() into the ToolRegistry."""
    try:
        full_schema = _wrap_schema(tool_schema)
    except (KeyError, TypeError, ValueError) as exc:
        log.error("Plugin %s has invalid TOOL_SCHEMA — skipped tool registration: %s", name, exc)
        return

    requires_conf = bool(getattr(module, "REQUIRES_CONFIRMATION", False))

    registry.register_tool(
        schema=full_schema,
        handler=run_fn,
        requires_confirmation=requires_conf,
    )
    log.info(
        "Registered tool plugin: %s -> %s",
        name,
        full_schema["function"]["name"],
    )


def _wrap_schema(tool_schema: dict[str, Any]) -> dict[str, Any]:
    """Convert a plugin's simplified TOOL_SCHEMA into the full Groq format.

    Plugin authors export::

        TOOL_SCHEMA = {
            "name": "get_weather",
            "description": "Get current weather for a city",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": [],
            },
        }

    This function wraps it into::

        {"type": "function", "function": <the dict above>}

    If the schema is already in full format (has ``"type": "function"``),
    it is passed through as-is.
    """
    # Already in full format?
    if tool_schema.get("type") == "function" and "function" in tool_schema:
        return tool_schema

    # Minimal validation of the simplified format
    if "name" not in tool_schema:
        raise KeyError("TOOL_SCHEMA must contain 'name'")
    if "description" not in tool_schema:
        raise KeyError("TOOL_SCHEMA must contain 'description'")

    # Default empty parameters if not provided
    if "parameters" not in tool_schema:
        tool_schema = {
            **tool_schema,
            "parameters": {"type": "object", "properties": {}, "required": []},
        }

    return {"type": "function", "function": tool_schema}


def _import_module(path: Path) -> Any:
    """Import a plugin file as a namespaced module."""
    module_name = f"mio_plugins.{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _count_tool_plugins() -> int:
    """Count plugins that were registered as tools."""
    return sum(
        1 for m in _plugins.values()
        if isinstance(getattr(m, "TOOL_SCHEMA", None), dict)
    )


# ---------------------------------------------------------------------------
# Legacy trigger matching (kept for backward compatibility)
# ---------------------------------------------------------------------------

def match(command: str) -> Any | None:
    """Return the plugin module whose trigger matches the command, or None.

    Only checks legacy trigger-based plugins.  New-style tool plugins
    are invoked via the ToolRegistry, not through this function.
    """
    lower = command.lower()
    for trigger, plugin in _trigger_map.items():
        if trigger in lower:
            return plugin
    return None


def run_plugin(plugin: Any, command: str) -> str:
    """Execute a legacy trigger-matched plugin and return its spoken response."""
    try:
        return plugin.run(command)
    except Exception as exc:
        log.error("Plugin %s error: %s", plugin.PLUGIN_NAME, exc)
        return f"The {plugin.PLUGIN_NAME} plugin hit an error."


# ---------------------------------------------------------------------------
# Introspection
# ---------------------------------------------------------------------------

def list_plugins() -> list[dict[str, Any]]:
    """Return metadata for all loaded plugins."""
    result = []
    for module in _plugins.values():
        info: dict[str, Any] = {"name": module.PLUGIN_NAME}
        triggers = getattr(module, "TRIGGERS", None)
        if triggers:
            info["triggers"] = triggers
        tool_schema = getattr(module, "TOOL_SCHEMA", None)
        if isinstance(tool_schema, dict):
            info["tool"] = tool_schema.get("name", module.PLUGIN_NAME)
        result.append(info)
    return result
