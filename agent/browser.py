"""Drive a web browser for the agent through Playwright."""

from __future__ import annotations

import functools
from collections.abc import Callable
from types import TracebackType
from typing import TYPE_CHECKING

from playwright.sync_api import Browser as PlaywrightBrowser
from playwright.sync_api import Locator, Page, Playwright, sync_playwright

if TYPE_CHECKING:
    from src.config import Settings

# Number each visible interactive element, and report its role and name.
INDEX_JS = """
(maxName) => {
  document.querySelectorAll('[data-ref]').forEach(e => e.removeAttribute('data-ref'));

  const SEL = [
    'a[href]', 'button', 'input', 'select', 'textarea',
    '[role=button]', '[role=link]', '[role=textbox]', '[role=checkbox]',
    '[role=radio]', '[role=tab]', '[role=menuitem]', '[role=combobox]',
    '[contenteditable=true]', '[onclick]'
  ].join(',');

  const out = [];
  let i = 0;

  for (const el of document.querySelectorAll(SEL)) {
    const box = el.getBoundingClientRect();
    if (box.width === 0 || box.height === 0) continue;

    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' ||
        st.opacity === '0') continue;

    const name = (
      el.getAttribute('aria-label') ||
      el.innerText ||
      el.value ||
      el.placeholder ||
      el.getAttribute('title') ||
      el.alt || ''
    ).trim().replace(/\\s+/g, ' ').slice(0, maxName);

    let role = el.getAttribute('role') || el.tagName.toLowerCase();
    if (el.tagName === 'INPUT' && el.type) role += ':' + el.type;

    el.setAttribute('data-ref', String(i));
    out.push({
      ref: i,
      role: role,
      name: name,
      disabled: !!el.disabled,
      offscreen: box.top > window.innerHeight || box.bottom < 0
    });
    i++;
  }
  return out;
}
"""


def attach_snapshot(fn: Callable[..., str]) -> Callable[..., str]:
    """Return an action's errors together with a fresh page snapshot.

    Without the snapshot the model keeps refs from a page that has moved on.
    ToolRegistry reads the tool schema through functools.wraps.

    Args:
        fn: The browser action to wrap.

    Returns:
        The wrapped action.
    """

    @functools.wraps(fn)
    def run_action(self: Browser, *args: object, **kwargs: object) -> str:
        """Run the wrapped action through the guard."""
        return self._run_guarded(fn, self, *args, **kwargs)

    return run_action


class Browser:
    """One browser page whose actions return text snapshots."""

    def __init__(self, settings: Settings) -> None:
        """Store settings. The browser starts on first use.

        Args:
            settings: Application settings.
        """
        self.settings = settings
        self._pw: Playwright | None = None
        self._browser: PlaywrightBrowser | None = None
        self._page: Page | None = None
        self._last_snapshot: str | None = None

    @property
    def page(self) -> Page:
        """The Playwright page, launching the browser on first access."""
        self.start_browser()
        if self._page is None:
            raise RuntimeError("The browser has no page.")
        return self._page

    def start_browser(self) -> Browser:
        """Launch Playwright and open a page. Safe to call twice.

        Returns:
            This browser.
        """
        if self._page is not None:
            return self
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(
                headless=self.settings.browser_headless
            )
            self._page = self._browser.new_page(
                viewport={
                    "width": self.settings.browser_viewport_width,
                    "height": self.settings.browser_viewport_height,
                }
            )
        except Exception:
            self.close_browser()
            raise
        return self

    def close_browser(self) -> None:
        """Close the browser and stop Playwright. Safe to call twice."""
        try:
            if self._browser is not None:
                self._browser.close()
        finally:
            if self._pw is not None:
                self._pw.stop()
            self._pw = self._browser = self._page = None
            self._last_snapshot = None

    def __enter__(self) -> Browser:
        """Start the browser for a `with` block."""
        return self.start_browser()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the browser and let any exception continue."""
        self.close_browser()

    def _find_node(self, ref: int) -> Locator:
        """Find an element by its snapshot ref."""
        return self.page.locator(f'[data-ref="{ref}"]').first

    def _run_guarded(
        self, fn: Callable[..., str], *args: object, **kwargs: object
    ) -> str:
        """Run an action, returning the error and a snapshot instead of raising."""
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            try:
                return f"{type(e).__name__}: {e}\n\n{self.take_snapshot()}"
            except Exception:
                return f"{type(e).__name__}: {e}\n\n(snapshot unavailable)"

    def take_snapshot(self) -> str:
        """Build a text snapshot of the current page for Claude.

        Returns:
            str: URL, title, interactive elements, and page text.
        """
        self.page.wait_for_load_state("domcontentloaded")
        elements = self.page.evaluate(
            INDEX_JS, self.settings.browser_element_name_chars
        )

        lines = []
        for e in elements:
            flags = ""
            if e["disabled"]:
                flags += " [disabled]"
            if e["offscreen"]:
                flags += " [offscreen]"
            lines.append(f'[{e["ref"]}] {e["role"]} "{e["name"]}"{flags}')

        text = self.page.evaluate("document.body.innerText || ''").strip()
        text = "\n".join(line for line in text.splitlines() if line.strip())
        text = text[: self.settings.browser_page_text_chars]

        snap = (
            f"URL: {self.page.url}\n"
            f"Title: {self.page.title()}\n\n"
            f"Interactive elements:\n" + ("\n".join(lines) or "(none)") + "\n\n"
            f"Page text:\n{text}"
        )

        # Say so when nothing changed, or the model repeats the same call.
        if snap == self._last_snapshot:
            decorated = (
                "(No change from the previous snapshot — that action had no "
                "visible effect. Try something else.)\n\n" + snap
            )
        else:
            decorated = snap

        # Store the bare text so a third identical call still matches.
        self._last_snapshot = snap
        return decorated

    @attach_snapshot
    def open_url(self, url: str) -> str:
        """Navigate to a URL and return the resulting page snapshot.

        Args:
            url (str): URL to navigate to.

        Returns:
            str: Snapshot of the current page state.
        """
        self.page.goto(url, wait_until="domcontentloaded")
        return self.take_snapshot()

    @attach_snapshot
    def click_element(self, ref: int) -> str:
        """Click a referenced page element and return a snapshot.

        Args:
            ref (int): Reference identifying the element to click.

        Returns:
            str: Snapshot of the updated page state.
        """
        self._find_node(ref).click(timeout=self.settings.browser_action_timeout_ms)
        self.page.wait_for_timeout(self.settings.browser_action_wait_ms)
        return self.take_snapshot()

    @attach_snapshot
    def fill_input(self, ref: int, text: str, submit: bool = False) -> str:
        """Fill a referenced input and optionally submit it.

        Args:
            ref (int): Reference identifying the input element.
            text (str): Text to enter into the input.
            submit (bool): Whether to press Enter after filling.

        Returns:
            str: Snapshot of the updated page state.
        """
        node = self._find_node(ref)
        node.fill(text, timeout=self.settings.browser_action_timeout_ms)
        if submit:
            node.press("Enter")
        self.page.wait_for_timeout(self.settings.browser_action_wait_ms)
        return self.take_snapshot()

    @attach_snapshot
    def select_option(self, ref: int, value: str) -> str:
        """Select an option from a referenced element.

        Args:
            ref (int): Reference identifying the select element.
            value (str): Option value to select.

        Returns:
            str: Snapshot of the updated page state.
        """
        self._find_node(ref).select_option(
            value, timeout=self.settings.browser_action_timeout_ms
        )
        return self.take_snapshot()

    @attach_snapshot
    def press_key(self, key: str) -> str:
        """Press a keyboard key and return the page snapshot.

        Args:
            key (str): Key to press.

        Returns:
            str: Snapshot of the updated page state.
        """
        self.page.keyboard.press(key)
        self.page.wait_for_timeout(self.settings.browser_input_wait_ms)
        return self.take_snapshot()

    @attach_snapshot
    def scroll_page(self, direction: str = "down") -> str:
        """Scroll the page in the specified direction.

        Args:
            direction (str): Scroll direction, either "down" or "up".

        Returns:
            str: Snapshot of the updated page state.
        """
        pixels = self.settings.browser_scroll_pixels
        self.page.mouse.wheel(0, pixels if direction == "down" else -pixels)
        self.page.wait_for_timeout(self.settings.browser_input_wait_ms)
        return self.take_snapshot()

    @attach_snapshot
    def go_back(self) -> str:
        """Navigate back to the previous page and return its snapshot.

        Returns:
            str: Snapshot of the previous page state.
        """
        self.page.go_back(wait_until="domcontentloaded")
        return self.take_snapshot()
