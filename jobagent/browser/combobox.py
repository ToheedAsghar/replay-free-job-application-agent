"""Custom dropdown driver (react-select style, as on Greenhouse): read options, pick one, read it back.

Measured on the real Affirm form (`tasks/plan.md`, Phase 5): the dropdown is an `<input role=combobox>`
whose options exist only while it is open, in its own listbox (`aria-controls`, else
`react-select-<id>-listbox`). Other widgets on the page also use `role=option` (the phone widget's
country list), so options are always read from THIS dropdown's listbox. After a pick the box may show
a short form (Country shows `+1` for "United States +1"); the reopened list marks the chosen option
`aria-selected="true"`, which is what `read` returns.
"""

from __future__ import annotations

import re
from typing import Any

from jobagent.validation import ValidationError

OPEN_TIMEOUT_MS = 2_000  # how long a list may take to appear after a click or typed query

_LISTBOX_JS = """s => {
  const el = document.querySelector(s);
  if (!el) return '';
  return el.getAttribute('aria-controls') || (el.id ? 'react-select-' + el.id + '-listbox' : '');
}"""

_OPTIONS_JS = """id => {
  const lb = document.getElementById(id);
  if (!lb) return null;
  return Array.from(lb.querySelectorAll('[role=option]')).map(o => ({
    text: (o.innerText || o.textContent || '').replace(/\\s+/g, ' ').trim(),
    selected: o.getAttribute('aria-selected') === 'true',
  }));
}"""

# what the closed box shows: react-select's single value next to the input, or — on a multi-select
# ("select up to 2", the real Reddit EEO questions) — one chip per pick, whose list hides picked options
_SHOWN_JS = """s => {
  const el = document.querySelector(s);
  if (!el) return {single: '', chips: []};
  const box = el.closest('.select__control, [class*="control"]') || el.parentElement;
  const clean = n => (n.innerText || '').replace(/\\s+/g, ' ').trim();
  const single = box && box.querySelector('.select__single-value, [class*="singleValue"], [class*="single-value"]');
  const chips = box ? Array.from(box.querySelectorAll('.select__multi-value__label, [class*="multiValue"] > div:first-child')) : [];
  return {single: single ? clean(single) : '', chips: chips.map(clean).filter(Boolean)};
}"""


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _open(page: Any, selector: str, query: str | None = None) -> list[dict[str, Any]]:
    """Open the dropdown (typing `query` if given) and return its own options; [] when none appear."""
    page.click(selector, timeout=5_000)
    if query:
        page.locator(selector).press_sequentially(query, delay=20)
    listbox = page.evaluate(_LISTBOX_JS, selector)
    waited = 0
    while True:
        items = page.evaluate(_OPTIONS_JS, listbox) if listbox else None
        if items:
            return items
        if waited >= OPEN_TIMEOUT_MS:
            return []
        page.wait_for_timeout(100)
        waited += 100
        listbox = page.evaluate(_LISTBOX_JS, selector) or listbox  # aria-controls appears once open


def _open_listed(page: Any, selector: str) -> list[dict[str, Any]]:
    """Open with no query; an empty first open is closed and opened once more.

    Some lists are fetched by their first open and the open menu never shows them: the real Affirm Country
    list stays empty however long it is held open, and lists 244 options on the next open (Checkpoint J).
    """
    items = _open(page, selector)
    if not items:
        _close(page, selector)
        items = _open(page, selector)
    return items


def _close(page: Any, selector: str) -> None:
    page.keyboard.press("Escape")
    try:
        page.locator(selector).evaluate("el => el.blur()")
    except Exception:  # noqa: BLE001 — a detached box needs no blur
        pass


def options(page: Any, entry: dict[str, Any], query: str | None = None) -> list[str]:
    """The dropdown's live option texts. An async list that is empty until typed into gets `query` typed."""
    selector = entry["selector"]
    items = _open_listed(page, selector)
    if not items and query:
        _close(page, selector)
        items = _open(page, selector, query)
    _close(page, selector)
    return [item["text"] for item in items]


def select(page: Any, entry: dict[str, Any], option: str) -> None:
    """Pick the option whose text is exactly `option`; V1 real-option check before any click."""
    selector = entry["selector"]
    wanted = _clean(option)
    items = _open_listed(page, selector)
    texts = [item["text"] for item in items]
    if wanted not in texts:
        _close(page, selector)
        items = _open(page, selector, wanted)  # an async or long list: let the page filter it
        texts = [item["text"] for item in items]
    if wanted not in texts:
        _close(page, selector)
        raise ValidationError("V1", f"dropdown option {wanted!r} is not among the live options")
    listbox = page.evaluate(_LISTBOX_JS, selector)
    page.locator(f'[id="{listbox}"] [role=option]').nth(texts.index(wanted)).click(timeout=5_000)
    page.wait_for_timeout(100)  # the box re-renders with the picked value


def read(page: Any, entry: dict[str, Any]) -> str:
    """V2 read-back: the option the reopened list marks selected; else the shown value; '' when empty."""
    selector = entry["selector"]
    try:
        if not page.locator(selector).count():
            return ""
        state = page.evaluate(_SHOWN_JS, selector)
        if state["chips"]:
            return "; ".join(state["chips"])  # a multi-select: the chips are the picks
        shown = state["single"]
        if not shown:
            return ""  # nothing picked: never open the list just to find that out
        items = _open(page, selector)
        _close(page, selector)
    except Exception:  # noqa: BLE001 — an unreadable box reads as empty and fails V2 honestly
        return ""
    chosen = [item["text"] for item in items if item["selected"]]
    return chosen[0] if len(chosen) == 1 else shown
