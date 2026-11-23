"""Turn plain functions into tools the model can call."""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from types import NoneType, UnionType
from typing import (
    TYPE_CHECKING,
    Literal,
    Self,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import JsonObject

if TYPE_CHECKING:
    from .event_store import RunState

PY_TO_JSON: dict[object, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}

ARG_RE = re.compile(r"^(\w+)\s*(?:\([^)]*\))?:\s*(.*)$")
SECTION_RE = re.compile(r"^(returns|raises|yields|examples?|notes?):$", re.IGNORECASE)

JsonType = Literal["string", "integer", "number", "boolean", "array", "object"]


class ParameterSchema(BaseModel):
    """The schema of one tool parameter."""

    model_config = ConfigDict(extra="forbid")

    type: JsonType
    description: str = ""
    enum: list[str] | None = None
    # Gemini requires this for arrays. None for every other type.
    items: ParameterSchema | None = None
    # Only for an object, such as a list item that is a Pydantic model.
    properties: dict[str, ParameterSchema] | None = None
    required: list[str] | None = None


class ParametersSchema(BaseModel):
    """The schema of all of a tool's parameters."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["object"] = "object"
    properties: dict[str, ParameterSchema]
    required: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_required(self) -> Self:
        """Reject required names that have no property.

        Returns:
            The validated schema.

        Raises:
            ValueError: A required parameter is not defined.
        """
        unknown = set(self.required) - set(self.properties)
        if unknown:
            raise ValueError(
                f"required parameters not defined in properties: {sorted(unknown)}"
            )
        return self


class ToolSchema(BaseModel):
    """A provider-neutral function-tool schema, validated before registration."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    parameters: ParametersSchema


class Tool(BaseModel):
    """A registered tool and how to call it."""

    name: str
    tool_schema: ToolSchema
    handler: Callable
    # Hand this handler the RunState. Hidden from the model's schema.
    wants_state: bool = False
    # Off by default: shared pages or workspaces would race.
    parallel_safe: bool = False


# Left out of the schema, so the model cannot invent a value for it.
STATE_PARAM = "state"


class ToolRegistry:
    """The tools the model may call, by name."""

    def __init__(self) -> None:
        """Start with no tools."""
        self.tools: dict[str, Tool] = {}

    @staticmethod
    def _parse_docstring(doc: str) -> tuple[str, dict[str, str]]:
        """Split a Google-style docstring into summary and Args descriptions."""
        lines = doc.splitlines()

        summary_lines = []
        i = 0
        while i < len(lines) and lines[i].strip().lower() != "args:":
            summary_lines.append(lines[i].strip())
            i += 1
        summary = " ".join(line for line in summary_lines if line)

        param_docs: dict[str, str] = {}
        current = None
        for line in lines[i + 1 :]:
            stripped = line.strip()
            if not stripped:
                continue
            if SECTION_RE.match(stripped):
                break
            match = ARG_RE.match(stripped)
            if match:
                current = match.group(1)
                param_docs[current] = match.group(2).strip()
            elif current:
                param_docs[current] = f"{param_docs[current]} {stripped}".strip()

        return summary, param_docs

    @staticmethod
    def _unwrap_optional(hint: object) -> object:
        """Turn `X | None` into `X`. Any other hint stays as it is."""
        if get_origin(hint) not in (Union, UnionType):
            return hint
        members = [arg for arg in get_args(hint) if arg is not NoneType]
        return members[0] if len(members) == 1 else hint

    @classmethod
    def _read_element(cls, element: object) -> JsonObject:
        """Build the schema of one list item.

        A Pydantic model becomes an object with one property per field. Its
        fields must be plain types, such as str.

        Args:
            element: The item type, such as str or a Pydantic model.

        Returns:
            The item's schema.
        """
        if not (isinstance(element, type) and issubclass(element, BaseModel)):
            return {"type": PY_TO_JSON.get(element, "string")}
        fields = element.model_fields
        schema: JsonObject = {
            "type": "object",
            "properties": {
                name: {
                    "type": PY_TO_JSON.get(
                        cls._unwrap_optional(field.annotation), "string"
                    ),
                    "description": field.description or "",
                }
                for name, field in fields.items()
            },
        }
        required = [name for name, field in fields.items() if field.is_required()]
        if required:
            schema["required"] = required
        return schema

    def _read_tool(self, handler: Callable, wants_state: bool = False) -> JsonObject:
        """Build a tool schema from a handler's signature and docstring."""
        summary, param_docs = self._parse_docstring(inspect.getdoc(handler) or "")
        hints = get_type_hints(handler)

        properties: dict[str, JsonObject] = {}
        required: list[str] = []
        for name, param in inspect.signature(handler).parameters.items():
            if wants_state and name == STATE_PARAM:
                continue
            hint = self._unwrap_optional(hints.get(name, str))
            origin = get_origin(hint) or hint
            properties[name] = {
                "type": PY_TO_JSON.get(origin, "string"),
                "description": param_docs.get(name, ""),
            }
            if origin is Literal:
                properties[name]["enum"] = list(get_args(hint))
            if origin is list:
                # A bare list falls back to string elements.
                element = next(iter(get_args(hint)), str)
                properties[name]["items"] = self._read_element(element)
            if param.default is inspect.Parameter.empty:
                required.append(name)

        return {
            "name": handler.__name__,
            "description": summary,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        }

    def register_tool(
        self,
        name: str,
        handler: Callable,
        wants_state: bool = False,
        parallel_safe: bool = False,
    ) -> None:
        """Register a callable, validating its generated schema first.

        Args:
            name: The name the model calls it by.
            handler: The function to run.
            wants_state: Pass the RunState to the handler's `state` parameter.
            parallel_safe: Whether calls may overlap. Only true if the handler
                and everything it reaches share no mutable state.

        Raises:
            pydantic.ValidationError: The schema is invalid.
        """
        schema = self._read_tool(handler, wants_state)
        schema["name"] = name
        tool_schema = ToolSchema.model_validate(schema)
        self.tools[name] = Tool(
            name=name,
            tool_schema=tool_schema,
            handler=handler,
            wants_state=wants_state,
            parallel_safe=parallel_safe,
        )

    def is_parallel_safe(self, name: str) -> bool:
        """Say whether this tool may share a batch. Unknown names may not."""
        tool = self.tools.get(name)
        return bool(tool and tool.parallel_safe)

    def get_schemas(self) -> list[ToolSchema]:
        """Return neutral schemas for the provider to convert."""
        return [tool.tool_schema for tool in self.tools.values()]

    def dispatch_call(
        self, name: str, arguments: JsonObject, state: RunState | None = None
    ) -> str:
        """Run a tool call and return the result as text.

        Args:
            name: The tool to run.
            arguments: Its arguments.
            state: The current run.

        Returns:
            The tool's output, or text starting with "Error:" on failure.
        """
        tool = self.tools.get(name)
        if not tool:
            return f"Error: Unknown tool '{name}'"
        try:
            if tool.wants_state:
                result = tool.handler(**arguments, **{STATE_PARAM: state})
            else:
                result = tool.handler(**arguments)
            return str(result)
        except Exception as e:
            return f"Error: {type(e).__name__}: {e}"
