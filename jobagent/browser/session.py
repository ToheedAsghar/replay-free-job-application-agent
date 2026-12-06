"""Browser session: headless chromium via Playwright.

Enforces the hard Submit block (real-domain mode: Submit-like clicks fail; only the
mock full-submit path may set allow_submit=True) and the V8 domain check before and
after every navigation. `break_hook` is the Phase-3 break-injection point.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from jobagent.browser.snapshot import take_snapshot
from jobagent.validation.retry import assert_on_domain

# A client-rendered form (Greenhouse) keeps starting up after the load event, then re-renders and wipes
# anything typed before then (measured on a real form: about 3 s). settle() waits for the network to go
# quiet, capped here because some pages poll forever. A bounded page-settle wait, never a retry.
SETTLE_TIMEOUT_MS = 5_000

SUBMIT_LIKE = re.compile(r"\b(submit|apply now|send application|final submit)\b", re.IGNORECASE)


class SubmitBlockedError(Exception):
    """A Submit-like click was attempted in real-domain mode — the hard block fired."""


def is_submit_like(meta: dict[str, Any]) -> bool:
    """True when the effective control (clicked element or its closest button ancestor) is Submit-like.

    `meta` carries the control's tag/type/role plus every readable label
    (innerText, value, aria-label, alt, title) — any match counts, so icon text
    cannot short-circuit an aria-label.
    """
    tag = meta.get("tag", "")
    type_ = meta.get("type", "")
    role = meta.get("role", "")
    is_control = tag == "button" or role == "button" or (tag == "input" and type_ in {"submit", "button", "image"})
    if not is_control:
        return False
    texts = [t for t in meta.get("texts", []) if t]
    if not texts and tag == "input" and type_ in {"submit", "image"}:
        return True  # no readable label → UA default ("Submit")
    return any(SUBMIT_LIKE.search(text) for text in texts)


_CLICK_META_JS = """el => {
  const control = el.closest('button, input[type="submit"], input[type="image"], [role="button"]') || el;
  const candidates = [
    control.innerText, control.value,
    control.getAttribute('aria-label'), control.getAttribute('alt'), control.getAttribute('title'),
    el.getAttribute('aria-label'), el.innerText,
  ];
  return {
    tag: control.tagName.toLowerCase(),
    type: (control.getAttribute('type') || '').toLowerCase(),
    role: (control.getAttribute('role') || '').toLowerCase(),
    texts: candidates.map(s => (s || '').trim()).filter(Boolean),
  };
}"""


def is_local_host(host: str) -> bool:
    """localhost or a loopback address: the only hosts where a run may click Submit (--mock)."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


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
        try:
            self._browser = self._playwright.chromium.launch(headless=True)
            self._page = self._browser.new_page()
        except BaseException:
            self.close()  # never leak the driver process on a failed launch
            raise

    def close(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
        finally:
            try:
                if self._playwright is not None:
                    self._playwright.stop()
            finally:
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
        """Check the domain BEFORE any network I/O, navigate, then re-check (catches redirects)."""
        assert_on_domain(url, self.expected_domain)
        self.page.goto(url)
        self.check_domain()
        if self.break_hook is not None:
            self.break_hook(self.page)

    def settle(self) -> None:
        """Wait until the page's network has been quiet for 500 ms, at most SETTLE_TIMEOUT_MS.

        Call it right after `goto`, before filling at once (replay). Playwright's network-idle state is
        per navigation: once reached, a later call returns at once, so this cannot see a page that went
        quiet and then reset — replay's final hold-and-re-read covers that.
        """
        try:
            self.page.wait_for_load_state("networkidle", timeout=SETTLE_TIMEOUT_MS)
        except PlaywrightTimeout:
            pass  # a page that never goes quiet: carry on at the cap

    def click(self, selector: str) -> None:
        """Click a target; hard-block Submit-like controls unless allow_submit (mock path).

        The block inspects the closest button-like ancestor of the target, and the
        domain is re-checked after the click in case it navigated off-domain.
        """
        locator = self.page.locator(selector).first
        meta = locator.evaluate(_CLICK_META_JS)
        if is_submit_like(meta) and not self.allow_submit:
            labels = ", ".join(repr(t) for t in meta.get("texts", [])) or repr(meta.get("type", ""))
            raise SubmitBlockedError(
                f"hard Submit block: refusing to click control matching {labels} — real-domain mode never clicks Submit"
            )
        locator.click()
        self.check_domain()

    def wait_for_selector(self, selector: str, timeout: float = 10_000) -> None:
        self.page.wait_for_selector(selector, timeout=timeout)

    def screenshot(self, path: str | Path) -> None:
        self.page.screenshot(path=str(path))

    def snapshot(self) -> dict:
        """Form-scoped a11y snapshot — the compact JSON sent to the LLM, never the full page."""
        return take_snapshot(self.page)
