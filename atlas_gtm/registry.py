"""One tool registry -> every interface.

Tools are plain typed Python functions with Google-style docstrings. From the registry we
derive: the MCP server (`atlas mcp`), the CLI (`atlas call <tool> --args '{...}'`), and
JSON schemas for any agent framework (`atlas tools schema --format anthropic|openai`).

Calling convention for agents: results are always JSON objects
`{"ok": true, "result": ...}` or `{"ok": false, "error": "..."}` - errors are data, never
exceptions, so an agent can read them and adapt. A tool that could not do its job (page not
fetched, site unreachable, every search source down) is `ok: false` at the top level, never a
failure tucked inside a successful result.
"""

from __future__ import annotations

import dataclasses
import inspect
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, get_type_hints

from pydantic import BaseModel, Field, ValidationError, create_model


@dataclasses.dataclass
class ToolSpec:
    name: str
    fn: Callable[..., Any]
    summary: str
    category: str
    network: bool
    side_effects: bool
    args_model: type[BaseModel]

    @property
    def description(self) -> str:
        flags = []
        if not self.network:
            flags.append("offline")
        if self.side_effects:
            flags.append("WRITES TO AN EXTERNAL SYSTEM")
        return self.summary + (f" [{', '.join(flags)}]" if flags else "")

    @property
    def input_schema(self) -> dict:
        schema = self.args_model.model_json_schema()
        schema.pop("title", None)
        for prop in schema.get("properties", {}).values():
            prop.pop("title", None)
        schema.setdefault("properties", {})
        schema["type"] = "object"
        return schema


REGISTRY: dict[str, ToolSpec] = {}


class ToolFailure(RuntimeError):
    """Raise inside a tool to return `{"ok": false, "error": message, **context}` without a type prefix."""

    def __init__(self, message: str, **context: Any) -> None:
        super().__init__(message)
        self.context = context


def _parse_docstring(doc: str) -> tuple[str, dict[str, str]]:
    doc = inspect.cleandoc(doc or "")
    summary_part, _, args_part = doc.partition("Args:")
    summary = " ".join(summary_part.split())
    args: dict[str, str] = {}
    current = None
    for line in args_part.splitlines():
        m = re.match(r"^ {0,4}(\w+)\s*(?:\([^)]*\))?:\s*(.*)$", line)
        if m:
            current = m.group(1)
            args[current] = m.group(2).strip()
        elif current and line.strip():
            args[current] += " " + line.strip()
    return summary, args


def tool(category: str, *, network: bool = True, side_effects: bool = False, name: str | None = None):
    """Register a function as an agent tool."""

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        hints = get_type_hints(fn)
        summary, arg_docs = _parse_docstring(fn.__doc__ or "")
        fields: dict[str, Any] = {}
        for pname, param in inspect.signature(fn).parameters.items():
            annotation = hints.get(pname, Any)
            default = ... if param.default is inspect.Parameter.empty else param.default
            fields[pname] = (annotation, Field(default, description=arg_docs.get(pname)))
        tool_name = name or fn.__name__
        model = create_model(f"{tool_name}_args", **fields)
        REGISTRY[tool_name] = ToolSpec(tool_name, fn, summary, category, network, side_effects, model)
        return fn

    return deco


def to_jsonable(obj: Any) -> Any:
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json", exclude_none=True)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return to_jsonable(dataclasses.asdict(obj))
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, Path):
        return str(obj)
    return obj


def call(name: str, args: dict | None = None) -> dict:
    """Validate arguments, run a tool, and wrap the result. Never raises."""
    _ensure_loaded()
    spec = REGISTRY.get(name)
    if spec is None:
        return {"ok": False, "error": f"unknown tool '{name}'", "available": sorted(REGISTRY)}
    try:
        validated = spec.args_model.model_validate(args or {})
    except ValidationError as e:
        return {"ok": False, "error": "invalid arguments",
                "details": [{"loc": list(err["loc"]), "msg": err["msg"]} for err in e.errors()]}
    started = time.time()
    try:
        result = spec.fn(**{k: getattr(validated, k) for k in spec.args_model.model_fields})
    except ToolFailure as e:
        return {"ok": False, "error": str(e), **to_jsonable(e.context)}
    except Exception as e:  # tools report failures as data
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    result = to_jsonable(result)
    if isinstance(result, dict) and "ok" in result:
        # Tools built on fetches report their own status; lift it so there is one `ok` to check.
        inner_ok = result.pop("ok")
        if inner_ok is False:
            error = result.pop("error", None) or "the tool reported a failure"
            return {"ok": False, "error": str(error), **result}
    return {"ok": True, "result": result, "elapsed_s": round(time.time() - started, 2)}


def _ensure_loaded() -> None:
    if not REGISTRY:
        from . import tools  # noqa: F401  (registers everything)


def specs(category: str | None = None) -> list[ToolSpec]:
    _ensure_loaded()
    return [s for s in REGISTRY.values() if category is None or s.category == category]


def export(fmt: str = "anthropic") -> list[dict]:
    """Tool definitions for agent frameworks: 'anthropic', 'openai', or 'json' (generic)."""
    out = []
    for s in specs():
        if fmt == "anthropic":
            out.append({"name": s.name, "description": s.description, "input_schema": s.input_schema})
        elif fmt == "openai":
            out.append({"type": "function", "function": {"name": s.name, "description": s.description,
                                                          "parameters": s.input_schema}})
        else:
            out.append({"name": s.name, "category": s.category, "description": s.description,
                        "network": s.network, "side_effects": s.side_effects, "input_schema": s.input_schema})
    return out
