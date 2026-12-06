"""Shared DOM helpers for field identification and V2 read-back.

Used by both `jobagent.baseline.agent_a` and `jobagent.replay.executor` so the
read-back semantics (phone kind, radio labels vs values, unmounted-file chips)
cannot drift between the recording and replay sides.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

# canonical page label (lowercased) → profile path, for the phone-normalized read-back
CANONICAL_FIELDS = {
    "full name": ("standard", "full_name"),
    "email": ("standard", "email"),
    "phone": ("standard", "phone"),
    "city": ("standard", "city"),
}


def esc(value: str) -> str:
    """Escape a value for a double-quoted CSS/text selector string."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def kind_for(key: str) -> str:
    """Read-back kind for a field key: phone normalization applies to the phone field."""
    path = CANONICAL_FIELDS.get(key.lower())
    return "phone" if path == ("standard", "phone") else "text"


def resolve_radio_value(entry: dict[str, Any], given: str) -> str:
    """Map a given value-or-label onto the option's real value attribute (fast, no DOM wait)."""
    values = [str(v) for v in entry.get("values", [])]
    labels = [str(lab) for lab in entry.get("labels", [])]
    if given in values:
        return given
    for value, label in zip(values, labels):
        if label and given == label:
            return value
    raise ValueError(f"radio value {given!r} not in options: {'/'.join(values)}")


def radio_label(entry: dict[str, Any], value: str) -> str:
    """Human label for an option value (falls back to the value itself)."""
    for v, label in zip(entry.get("values", []), entry.get("labels", [])):
        if str(v) == value:
            return str(label) or value
    return value


def read_field(page: Any, entry: dict[str, Any], value: str | None = None) -> str:
    """V2 read-back for one field: current value (or visible label for radios).

    File inputs fall back to the widget chip when the page unmounts the input
    after selection (Greenhouse), matched against THIS field's filename so a
    multi-file form can never read another field's chip.
    """
    kind = entry["kind"]
    selector = entry["selector"]
    if kind == "radio":
        if value is not None:
            selector = f'{selector}[value="{esc(value)}"]'
        return page.evaluate(
            """s => {
                const el = document.querySelector(s);
                if (!el || !el.checked) return '';
                const lab = el.labels && el.labels[0] ? el.labels[0].innerText.trim() : '';
                return lab || el.value;
            }""",
            selector,
        )
    if kind == "button":
        return ""
    if kind == "combobox":
        from jobagent.browser import combobox  # the custom-dropdown driver (Phase 5)

        return combobox.read(page, entry)
    if kind == "checkbox":
        return page.evaluate(
            "s => { const el = document.querySelector(s); return el && el.checked ? 'checked' : 'unchecked'; }",
            selector,
        )
    if kind == "file":
        basename = Path(str(value)).name if value else ""
        return page.evaluate(
            """arg => {
                const el = document.querySelector(arg.sel);
                if (el) return el.value;
                if (!arg.name) return '';
                const want = arg.name.toLowerCase();
                for (const node of document.querySelectorAll('p, span, div, li')) {
                    if (node.children.length === 0) {
                        const t = (node.textContent || '').trim();
                        if (t.toLowerCase().startsWith(want)) return t;
                    }
                }
                return '';
            }""",
            {"sel": selector, "name": basename},
        )
    if kind == "select":
        return page.evaluate(
            """s => {
                const el = document.querySelector(s);
                if (!el) return '';
                const opt = el.options[el.selectedIndex];
                return opt ? (opt.textContent || '').trim() : '';
            }""",
            selector,
        )
    return page.evaluate("s => { const el = document.querySelector(s); return el ? el.value : ''; }", selector)
