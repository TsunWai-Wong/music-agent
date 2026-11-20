"""Tools that show a scheduled run what changed since the task's earlier runs."""

import difflib
import json
from typing import Literal

from pydantic import BaseModel, Field

from agent.models import JsonObject
from agent.tool_registry import ToolRegistry
from src.core.errors import ProviderError
from src.core.urls import normalize_url
from src.services.webpages import WebpageService

from .store import PostgresStore


class NewItems(BaseModel):
    """What monitor_tool tells the model."""

    tool: str
    new_items: list[JsonObject] = Field(default_factory=list)
    seen_before: int = 0
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None


class WebpageChange(BaseModel):
    """What monitor_webpage tells the model."""

    url: str
    status: Literal["new", "same", "changed"] | None = None
    text: str | None = None
    diff: str | None = None
    error: str | None = None


class Monitor:
    """The monitor tools of one scheduled run.

    They read what earlier runs of the task saved, and keep what this run saw
    in seen_keys and snapshots. The runner saves those after the message is
    sent. Build a new one for every run.
    """

    def __init__(
        self,
        task_id: str,
        store: PostgresStore,
        tools: ToolRegistry,
        webpages: WebpageService,
        tracking_params: list[str],
        diff_context_lines: int,
        diff_max_chars: int,
        text_max_chars: int,
    ) -> None:
        """Set up the tools for one run.

        Args:
            task_id: The task. Saved state is kept under it.
            store: Reads what earlier runs saved.
            tools: The tools monitor_tool may run. Only read-only ones run.
            webpages: Reads a page's text.
            tracking_params: Query params dropped from URLs before comparing.
            diff_context_lines: Unchanged lines shown around each change.
            diff_max_chars: The most of a diff the model reads.
            text_max_chars: The most of a new page's text the model reads.
        """
        self._task_id = task_id
        self._store = store
        self._tools = tools
        self._webpages = webpages
        self._tracking_params = tracking_params
        self._diff_context_lines = diff_context_lines
        self._diff_max_chars = diff_max_chars
        self._text_max_chars = text_max_chars
        self.seen_keys: list[str] = []
        self.snapshots: dict[str, str] = {}

    def monitor_tool(self, tool: str, arguments: str = "{}") -> str:
        """Run a search or data tool, and keep only the items this task has
        not seen in earlier runs. Use it to follow news, web results, concerts
        or releases over time. The items it returns count as seen from now on.

        Args:
            tool: A read-only tool, such as search_news, web_search or
                find_concerts.
            arguments: The tool's arguments as a JSON object, such as
                {"query": "Eason Chan tour", "days": 7}.

        Returns:
            The new items as JSON, with how many were seen before.
        """
        return self._find_new_items(tool, arguments).model_dump_json()

    def monitor_webpage(self, url: str) -> str:
        """Read a web page, and show what changed since this task last read
        it. The first read gives the page's text. Later reads give a diff, or
        the status "same" when nothing changed.

        Args:
            url: The page's full URL.

        Returns:
            The status, and the text or the diff, as JSON.
        """
        return self._compare_webpage(url).model_dump_json()

    def _find_new_items(self, tool: str, arguments: str) -> NewItems:
        """Run one tool and drop the items seen by this task.

        Args:
            tool: The tool's name.
            arguments: Its arguments as a JSON object.

        Returns:
            The new items, or why there are none.
        """
        if not self._tools.is_parallel_safe(tool):
            return NewItems(tool=tool, error=f"{tool} is not a read-only tool")
        try:
            args = json.loads(arguments or "{}")
        except (TypeError, json.JSONDecodeError):
            args = None
        if not isinstance(args, dict):
            return NewItems(tool=tool, error="arguments must be a JSON object")
        try:
            result = _read_result(self._tools.dispatch_call(tool, args))
        except (TypeError, ValueError) as error:
            return NewItems(tool=tool, error=str(error))

        found: dict[str, JsonObject] = {}
        for item in result["items"]:
            url = item.get("url") if isinstance(item, dict) else None
            if isinstance(url, str) and url.strip():
                found.setdefault(normalize_url(url, self._tracking_params), item)
        saved = self._store.get_seen_keys(self._task_id, list(found))
        new_items = []
        for key, item in found.items():
            if key in saved or key in self.seen_keys:
                continue
            self.seen_keys.append(key)
            new_items.append({k: v for k, v in item.items() if k != "fetched_at"})
        warnings = [str(note) for note in result.get("warnings") or [] if note]
        return NewItems(
            tool=tool,
            new_items=new_items,
            seen_before=len(found) - len(new_items),
            warnings=warnings,
        )

    def _compare_webpage(self, url: str) -> WebpageChange:
        """Read one page and compare it with its last saved text.

        Args:
            url: The page's full URL.

        Returns:
            The page's status, with its text or a diff, or why it failed.
        """
        try:
            text = self._webpages.read_text(url)
        except ProviderError as error:
            return WebpageChange(url=url, error=str(error))

        key = normalize_url(url, self._tracking_params)
        old = self.snapshots.get(key) or self._store.get_snapshot(self._task_id, key)
        if old == text:
            return WebpageChange(url=url, status="same")
        self.snapshots[key] = text
        if old is None:
            return WebpageChange(
                url=url, status="new", text=text[: self._text_max_chars]
            )
        diff = "\n".join(
            difflib.unified_diff(
                old.splitlines(),
                text.splitlines(),
                fromfile="saved",
                tofile="now",
                lineterm="",
                n=self._diff_context_lines,
            )
        )
        return WebpageChange(
            url=url, status="changed", diff=diff[: self._diff_max_chars]
        )


def _read_result(output: str) -> JsonObject:
    """Read a tool's ToolResult JSON.

    Args:
        output: The tool's output.

    Returns:
        The result, with an items list.

    Raises:
        ValueError: The call failed.
        TypeError: The output is not ToolResult JSON.
    """
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        first_line = output.strip().splitlines()[0] if output.strip() else ""
        raise ValueError(first_line or "the tool returned nothing") from None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise TypeError("the tool's output has no items list")
    if data.get("error"):
        raise ValueError(str(data["error"]))
    return data
