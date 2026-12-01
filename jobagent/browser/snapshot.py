"""Form-scoped a11y snapshot → compact JSON.

This is what gets sent to the LLM, so it must contain form controls and their labels —
and nothing else. Page boilerplate (nav, footer, marketing copy) never rides along.
"""

from __future__ import annotations

from typing import Any

from playwright.sync_api import Page

_SNAPSHOT_JS = """() => {
  const labelFor = (el) => {
    if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
    if (el.id) {
      const label = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (label) return label.innerText.trim();
    }
    if (el.placeholder) return el.placeholder;
    return '';
  };
  const fields = [];
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const field = {
      tag: el.tagName.toLowerCase(),
      type: (el.getAttribute('type') || '').toLowerCase(),
      id: el.id || '',
      name: el.name || '',
      label: labelFor(el),
      required: !!el.required,
    };
    if (el.tagName.toLowerCase() === 'select') {
      field.options = Array.from(el.options).map(o => o.textContent.trim());
    }
    fields.push(field);
  }
  const buttons = Array.from(document.querySelectorAll('button, input[type="submit"]')).map(el => ({
    id: el.id || '',
    text: (el.innerText || el.value || '').trim(),
  }));
  return { fields, buttons };
}"""


def take_snapshot(page: Page) -> dict[str, Any]:
    """Collect form controls (fields + buttons) as compact JSON; excludes all other page content."""
    return page.evaluate(_SNAPSHOT_JS)
