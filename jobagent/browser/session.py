"""Browser session: headless chromium via Playwright.

Enforces the hard Submit block (real-domain mode: Submit-like clicks fail; only the
mock full-submit path may set allow_submit=True) and the V8 domain check on every
navigation. `break_hook` is the Phase-3 break-injection point.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from playwright.sync_api import Page

from jobagent.browser.snapshot import take_snapshot
from jobagent.validation.retry import assert_on_domain

SUBMIT_LIKE = re.compile(r"\b(submit|apply now|send application|final submit)\b", re.IGNORECASE)


class SubmitBlockedError(Exception):
    """A Submit-like click was attempted in real-domain mode — the hard block fired."""


def is_submit_like(meta: dict[str, Any]) -> bool:
    """True when an element's tag/type/text marks it as a final Submit control."""
    tag = meta.get("tag", "")
    if tag == "button":
        pass
    elif tag == "input" and meta.get("type") in {"submit", "image"}:
        pass
    else:
        return False
    return bool(SUBMIT_LIKE.search(meta.get("text", "")))


class BrowserSession:
    """One browser run: start → goto/click → snapshot → close (context manager supported)."""

    def __init__(
        self,
        *,
        expected_domain: str,
        allow_submit: bool = False,
        break_hook: Callable[[Page], None] | None = None,
    ) -> None:
        self.expected_domain = expected_domain
        self.allow_submit = allow_submit
        self.break_hook = break_hook
        self._playwright = None
        self._browser = None
        self._page: Page | None = None

    def start(self) -> None:
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(headless=True)
        self._page = self._browser.new_page()

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
        if self._playwright is not None:
            self._playwright.stop()
        self._browser = None
        self._playwright = None
        self._page = None

    def __enter__(self) -> BrowserSession:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def page(self) -> Page:
        if self._page is None:
            raise RuntimeError("BrowserSession is not started — call start() first")
        return self._page

    def check_domain(self) -> None:
        """V8 domain check against the current page URL."""
        assert_on_domain(self.page.url, self.expected_domain)

    def goto(self, url: str) -> None:
        """Navigate, then run the V8 domain check and the break-injection hook."""
        self.page.goto(url)
        self.check_domain()
        if self.break_hook is not None:
            self.break_hook(self.page)

    def click(self, selector: str) -> None:
        """Click a target; hard-block Submit-like controls unless allow_submit (mock path)."""
        locator = self.page.locator(selector).first
        meta = locator.evaluate(
            """el => ({
                tag: el.tagName.toLowerCase(),
                type: (el.getAttribute('type') || '').toLowerCase(),
                text: (el.innerText || el.value || el.getAttribute('aria-label') || '').trim(),
            })"""
        )
        if is_submit_like(meta) and not self.allow_submit:
            raise SubmitBlockedError(
                f"hard Submit block: refusing to click {meta['text']!r} — real-domain mode never clicks Submit"
            )
        locator.click()

    def wait_for_selector(self, selector: str, timeout: float = 10_000) -> None:
        self.page.wait_for_selector(selector, timeout=timeout)

    def screenshot(self, path: str | Path) -> None:
        self.page.screenshot(path=str(path))

    def snapshot(self) -> dict:
        """Form-scoped a11y snapshot — the compact JSON sent to the LLM, never the full page."""
        return take_snapshot(self.page)
