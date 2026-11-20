"""Tests for the monitor tools of a scheduled run."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import cast

from agent.models import JsonObject
from agent.tool_registry import ToolRegistry
from scheduler import Monitor, PostgresStore
from src.core.errors import ProviderError
from src.services.webpages import WebpageService
from tests.fakes import FakeStore

_TASK = "watch"
_TRACKING = ["utm_*"]
_TOUR_URL = "https://news.example.com/tour?utm_source=feed"
_TOUR_KEY = "https://news.example.com/tour"
_SINGLE_URL = "https://news.example.com/single"
_SHOP_URL = "https://shop.example.com/album"


class _FakeWebpages:
    """Returns queued page texts, and fails for a page with none left."""

    def __init__(self, texts: dict[str, list[str]]) -> None:
        """Set each page's texts, one per read.

        Args:
            texts: The texts of each URL, in read order.
        """
        self._texts = texts

    def read_text(self, url: str) -> str:
        """Return a page's next text.

        Args:
            url: The page.

        Returns:
            Its text.

        Raises:
            ProviderError: The page has no text left.
        """
        if not self._texts.get(url):
            raise ProviderError("web", "HTTP 503")
        return self._texts[url].pop(0)


def _make_result(*items: JsonObject, error: str | None = None) -> str:
    """Write a ToolResult as a tool returns it.

    Args:
        *items: The items.
        error: The error, if every source failed.

    Returns:
        The JSON text.
    """
    return json.dumps(
        {"items": list(items), "sources_used": [], "warnings": [], "error": error}
    )


def _make_item(url: str, title: str) -> JsonObject:
    """Return a news item.

    Args:
        url: Its link.
        title: Its title.

    Returns:
        The item.
    """
    return {
        "source": "brave",
        "url": url,
        "fetched_at": "2026-11-20T00:00:00Z",
        "title": title,
    }


def _make_tool(output: str, calls: list[JsonObject]) -> Callable[..., str]:
    """Return a tool that keeps its arguments and gives a fixed output.

    Args:
        output: The output.
        calls: Gets the arguments of every call.

    Returns:
        The tool.
    """

    def tool(query: str = "", days: int | None = None) -> str:
        """Return a fixed result.

        Args:
            query: The search text.
            days: Only the last N days.
        """
        calls.append({"query": query, "days": days})
        return output

    return tool


def _build_monitor(
    store: FakeStore,
    outputs: dict[str, str] | None = None,
    texts: dict[str, list[str]] | None = None,
    calls: list[JsonObject] | None = None,
) -> Monitor:
    """Build a monitor over read-only fake tools and fake pages.

    Args:
        store: The fake store.
        outputs: Each read-only tool's name and output.
        texts: Each page's texts, in read order.
        calls: Gets the arguments of every tool call.

    Returns:
        The monitor.
    """
    tools = ToolRegistry()
    kept = calls if calls is not None else []
    for name, output in (outputs or {}).items():
        tools.register_tool(name, _make_tool(output, kept), parallel_safe=True)
    tools.register_tool("manage_playlist", _make_tool(_make_result(), []))
    return Monitor(
        _TASK,
        cast(PostgresStore, store),
        tools,
        cast(WebpageService, _FakeWebpages(texts or {})),
        _TRACKING,
        1,
        4000,
        12,
    )


def _watch_news(monitor: Monitor, arguments: str = '{"query": "Eason"}') -> JsonObject:
    """Call monitor_tool on search_news and read its answer.

    Args:
        monitor: The monitor.
        arguments: The tool's arguments as JSON.

    Returns:
        The answer.
    """
    return json.loads(monitor.monitor_tool("search_news", arguments))


def test_new_items_are_returned_and_kept_as_seen() -> None:
    """Every item is new on the first call, without its fetch time."""
    output = _make_result(
        _make_item(_TOUR_URL, "Tour dates"), _make_item(_SINGLE_URL, "New single")
    )
    calls: list[JsonObject] = []
    monitor = _build_monitor(FakeStore(), {"search_news": output}, calls=calls)

    answer = _watch_news(monitor, '{"query": "Eason Chan tour", "days": 7}')

    assert calls == [{"query": "Eason Chan tour", "days": 7}]
    assert [item["title"] for item in answer["new_items"]] == [
        "Tour dates",
        "New single",
    ]
    assert "fetched_at" not in answer["new_items"][0]
    assert answer["seen_before"] == 0
    assert monitor.seen_keys == [_TOUR_KEY, _SINGLE_URL]


def test_items_seen_in_earlier_runs_are_skipped() -> None:
    """An item an earlier run saw, under any spelling, is not new."""
    store = FakeStore()
    store.seen[_TASK] = {_TOUR_KEY}
    output = _make_result(
        _make_item(_TOUR_URL, "Tour dates"), _make_item(_SINGLE_URL, "New single")
    )
    monitor = _build_monitor(store, {"search_news": output})

    answer = _watch_news(monitor)

    assert [item["title"] for item in answer["new_items"]] == ["New single"]
    assert answer["seen_before"] == 1
    assert monitor.seen_keys == [_SINGLE_URL]


def test_items_seen_earlier_in_the_run_are_skipped() -> None:
    """A second call in the same run finds nothing new."""
    output = _make_result(_make_item(_TOUR_URL, "Tour dates"))
    monitor = _build_monitor(FakeStore(), {"search_news": output})

    _watch_news(monitor)
    answer = _watch_news(monitor)

    assert answer["new_items"] == []
    assert answer["seen_before"] == 1
    assert monitor.seen_keys == [_TOUR_KEY]


def test_failed_call_is_reported_and_marks_nothing() -> None:
    """A tool that failed gives its error, and nothing counts as seen."""
    output = _make_result(error="brave failed: HTTP 500")
    monitor = _build_monitor(FakeStore(), {"search_news": output})

    answer = _watch_news(monitor)

    assert answer["error"] == "brave failed: HTTP 500"
    assert monitor.seen_keys == []


def test_only_read_only_tools_can_be_monitored() -> None:
    """A tool that changes things, or an unknown one, is refused."""
    monitor = _build_monitor(FakeStore())

    for tool in ("manage_playlist", "find_tours"):
        answer = json.loads(monitor.monitor_tool(tool, "{}"))
        assert answer["error"] == f"{tool} is not a read-only tool"


def test_arguments_must_be_a_json_object() -> None:
    """Arguments that are not a JSON object are refused before the call."""
    calls: list[JsonObject] = []
    output = _make_result(_make_item(_TOUR_URL, "Tour dates"))
    monitor = _build_monitor(FakeStore(), {"search_news": output}, calls=calls)

    for arguments in ("query=Eason", '["Eason"]'):
        answer = _watch_news(monitor, arguments)
        assert answer["error"] == "arguments must be a JSON object"
    assert calls == []


def test_first_read_of_a_page_gives_its_text() -> None:
    """The first read gives the text, cut for the model, and keeps it all."""
    text = "Album\nHK$128 with free shipping"
    monitor = _build_monitor(FakeStore(), texts={_SHOP_URL: [text]})

    answer = json.loads(monitor.monitor_webpage(_SHOP_URL))

    assert answer["status"] == "new"
    assert answer["text"] == text[:12]
    assert monitor.snapshots == {_SHOP_URL: text}


def test_unchanged_page_is_same() -> None:
    """A page that did not change gives no text and saves nothing."""
    store = FakeStore()
    store.snapshots[_TASK] = {_SHOP_URL: "Album\nHK$128"}
    monitor = _build_monitor(store, texts={_SHOP_URL: ["Album\nHK$128"]})

    answer = json.loads(monitor.monitor_webpage(_SHOP_URL))

    assert answer["status"] == "same"
    assert answer["text"] is None
    assert monitor.snapshots == {}


def test_changed_page_gives_a_diff() -> None:
    """A changed page gives a diff against the saved text."""
    store = FakeStore()
    store.snapshots[_TASK] = {_SHOP_URL: "Album\nHK$128\nIn stock"}
    monitor = _build_monitor(store, texts={_SHOP_URL: ["Album\nHK$98\nIn stock"]})

    answer = json.loads(monitor.monitor_webpage(_SHOP_URL))

    assert answer["status"] == "changed"
    assert "-HK$128" in answer["diff"]
    assert "+HK$98" in answer["diff"]
    assert monitor.snapshots == {_SHOP_URL: "Album\nHK$98\nIn stock"}


def test_second_read_in_a_run_compares_with_the_first() -> None:
    """A page read twice in one run is compared with this run's copy."""
    monitor = _build_monitor(FakeStore(), texts={_SHOP_URL: ["HK$128", "HK$98"]})

    first = json.loads(monitor.monitor_webpage(_SHOP_URL))
    second = json.loads(monitor.monitor_webpage(_SHOP_URL))

    assert (first["status"], second["status"]) == ("new", "changed")
    assert monitor.snapshots == {_SHOP_URL: "HK$98"}


def test_failed_page_read_keeps_the_saved_text() -> None:
    """A page that can't be read gives its error and saves nothing."""
    monitor = _build_monitor(FakeStore())

    answer = json.loads(monitor.monitor_webpage(_SHOP_URL))

    assert answer["error"] == "web failed: HTTP 503"
    assert monitor.snapshots == {}
