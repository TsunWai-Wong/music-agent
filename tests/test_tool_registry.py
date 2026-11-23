"""Tests for the schemas ToolRegistry builds from type hints."""

from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, Field

from agent.tool_registry import ToolRegistry
from src.core.schema import JsonObject


class _Song(BaseModel):
    """A list item with one required and one optional field."""

    title: str = Field(description="The title.")
    year: int | None = None


def _read_parameters(handler: Callable[..., str]) -> JsonObject:
    """Register a handler and return its parameters schema."""
    registry = ToolRegistry()
    registry.register_tool("tool", handler)
    schema = registry.get_schemas()[0].model_dump(exclude_none=True)
    return schema["parameters"]["properties"]


def test_list_of_models() -> None:
    """A list of models becomes an array of objects, one property per field."""

    def tool(songs: list[_Song]) -> str:
        """Do something.

        Args:
            songs: The songs.
        """
        return ""

    items = _read_parameters(tool)["songs"]["items"]
    assert items == {
        "type": "object",
        "description": "",
        "properties": {
            "title": {"type": "string", "description": "The title."},
            "year": {"type": "integer", "description": ""},
        },
        "required": ["title"],
    }


def test_list_of_strings() -> None:
    """A list of strings keeps plain string items."""

    def tool(names: list[str] | None = None) -> str:
        """Do something.

        Args:
            names: The names.
        """
        return ""

    assert _read_parameters(tool)["names"] == {
        "type": "array",
        "description": "The names.",
        "items": {"type": "string", "description": ""},
    }


def test_literal_becomes_enum() -> None:
    """A Literal hint becomes a string with an enum of its values."""

    def tool(kind: Literal["song", "album"]) -> str:
        """Do something.

        Args:
            kind: The kind.
        """
        return ""

    assert _read_parameters(tool)["kind"] == {
        "type": "string",
        "description": "The kind.",
        "enum": ["song", "album"],
    }
