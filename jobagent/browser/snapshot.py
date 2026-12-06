"""Form-scoped a11y snapshot → compact JSON.

This is what gets sent to the LLM, so it must contain form controls and their labels —
and nothing else. Page boilerplate (nav, footer, marketing copy) never rides along,
and neither do hidden inputs (CSRF/tracking) or submit-button duplicates in `fields`.
"""

from __future__ import annotations

from typing import Any

from playwright.sync_api import Page

_SNAPSHOT_JS = """() => {
  const labelFor = (el) => {
    if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
    if (el.labels && el.labels[0]) return el.labels[0].innerText.trim();  // implicit wrap or [for]
    if (el.id) {
      const label = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (label) return label.innerText.trim();
    }
    if (el.placeholder) return el.placeholder;
    return '';
  };
  const nonFieldInputs = ['hidden', 'submit', 'button', 'reset', 'image'];
  const fields = [];
  for (const el of document.querySelectorAll('input, select, textarea')) {
    if (el.tagName.toLowerCase() === 'input'
        && nonFieldInputs.includes((el.getAttribute('type') || 'text').toLowerCase())) {
      continue;
    }
    const field = {
      tag: el.tagName.toLowerCase(),
      type: (el.getAttribute('type') || '').toLowerCase(),
      id: el.id || '',
      name: el.name || '',
      label: labelFor(el),
      // Greenhouse marks required via aria-required, not the HTML required attribute
      required: !!el.required || (el.getAttribute('aria-required') || '').toLowerCase() === 'true',
    };
    const role = el.getAttribute('role');
    if (role) field.role = role;  // role="combobox" identifies custom dropdowns
    // a combobox the user cannot see (the phone widget's country search) is not a form question
    if (role === 'combobox' && !el.getClientRects().length) field.hidden = true;
    if (el.tagName.toLowerCase() === 'select') {
      field.options = Array.from(el.options).map(o => o.textContent.trim());
    }
    const fs = el.closest('fieldset');
    if (fs) {
      const legend = fs.querySelector(':scope > legend');
      if (legend) field.legend = legend.innerText.trim();  // question text for grouped controls
    }
    if ((el.getAttribute('type') || '').toLowerCase() === 'radio') {
      field.value = el.value;  // raw option value (real forms: value="1", label "Yes")
    }
    fields.push(field);
  }
  const buttons = Array.from(
    document.querySelectorAll('button, input[type="submit"], input[type="image"], input[type="button"]')
  ).map(el => ({
    id: el.id || '',
    text: (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('alt') || '').trim(),
  }));
  return { fields, buttons };
}"""


def take_snapshot(page: Page) -> dict[str, Any]:
    """Collect form controls (fields + buttons) as compact JSON; excludes all other page content."""
    return page.evaluate(_SNAPSHOT_JS)
