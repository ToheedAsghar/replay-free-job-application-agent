"""Mock ATS `/dropdowns`: react-select-style custom dropdowns, copied from the real Affirm form's questions.

Fill-only fixture for Phase 5 (no POST handler): each dropdown is an `<input role=combobox>` whose options
exist only while it is open, in `#react-select-<id>-listbox`, like Greenhouse. Country shows a short form
(`+1`) after a pick, as the real form does; "Location (City)" lists nothing until something is typed (an
async search); a hidden phone-widget search box and option list sit on the page to prove options are read
from the dropdown's own list. Option texts are the real Affirm ones with the company renamed to Acme.
"""

from __future__ import annotations

import json

DROPDOWNS: list[dict] = [
    {
        "id": "country",
        "label": "Country",
        "required": True,
        "options": ["United States +1", "Canada +1", "Mexico +52", "United Kingdom +44", "Pakistan +92"],
        "short": True,  # after a pick the box shows only the dial code, like the real form
        "lazy": True,  # the first open lists nothing and loads the list; it shows from the next open (real Affirm)
    },
    {
        "id": "question_pronouns",
        "label": "Pronouns ",
        "required": True,
        "options": [
            "He/him/his",
            "She/her/hers",
            "They/them/theirs",
            "My pronouns are not listed",
            "I prefer not to say",
            "I prefer to self describe",
        ],
    },
    {
        "id": "question_sponsorship_ca",
        "label": "Do you now, or will you in the future, require immigration sponsorship to work for Acme in Canada?",
        "required": True,
        "options": ["Yes", "No"],
    },
    {
        "id": "question_region",
        "label": "Which U.S. State or Canadian Province do you reside in?",
        "required": True,
        "options": ["Alabama", "California", "Illinois", "New York", "Texas", "Ontario", "Quebec"],
    },
    {
        "id": "question_source",
        "label": "How did you first learn about Acme as an employer? ",
        "required": True,
        "options": ["Acme blog", "Acme’s Career Site", "Glassdoor", "LinkedIn", "Other"],
    },
    {
        "id": "question_former",
        "label": "Have you previously been employed at Acme for any length of time?",
        "required": True,
        "options": [
            "I have not previously been employed at Acme",
            "I have been employed at Acme as a full-time employee",
            "I have been employed at Acme as a part-time employee",
            "I have been employed at Acme as an intern",
            "I have been employed at Acme as a contractor",
        ],
    },
    {
        "id": "question_ethnicity",
        "label": "Please select up to 2 ethnicities that you most closely identify with.",
        "required": True,
        "options": ["East Asian", "South Asian", "White", "I don't wish to answer"],
        "multi": True,  # picks show as chips and leave the list, like the real Reddit EEO questions
    },
    {
        "id": "question_location",
        "label": "Location (City)",
        "required": False,
        "options": ["Springfield, Illinois, United States", "Springfield, Missouri, United States", "Toronto, Ontario"],
        "async": True,  # nothing is listed until something is typed
    },
]


def _dropdown_html(spec: dict) -> str:
    star = '<span aria-hidden="true">*</span>' if spec["required"] else ""
    required = ' aria-required="true"' if spec["required"] else ""
    i = spec["id"]
    return f"""
  <div class="select__container" data-id="{i}">
    <label id="{i}-label" for="{i}" class="select__label">{spec["label"]}{star}</label>
    <div class="select__control">
      <div class="select__value-container">
        <div class="select__single-value"></div>
        <input class="select__input" id="{i}" role="combobox" type="text" autocomplete="off"
               aria-autocomplete="list" aria-expanded="false" aria-haspopup="true"{required}>
      </div>
    </div>
    <div class="select__menu" hidden><div class="select__menu-list" role="listbox" id="react-select-{i}-listbox"></div></div>
  </div>"""


_SCRIPT = """
const SPECS = __SPECS__;
const state = {};
const loaded = new Set();
function shortForm(spec, text) { return spec.short ? text.slice(text.lastIndexOf(' ') + 1) : text; }
function render(spec) {
  const input = document.getElementById(spec.id);
  const list = document.getElementById('react-select-' + spec.id + '-listbox');
  const query = input.value.toLowerCase();
  const picked = spec.multi ? (state[spec.id] || '').split('; ') : [];
  const shown = ((spec.async && !query) || (spec.lazy && !loaded.has(spec.id))) ? [] : spec.options.filter(o => o.toLowerCase().includes(query) && !picked.includes(o));
  list.innerHTML = '';
  shown.forEach((text, n) => {
    const opt = document.createElement('div');
    opt.className = 'select__option';
    opt.id = 'react-select-' + spec.id + '-option-' + n;
    opt.setAttribute('role', 'option');
    opt.setAttribute('aria-selected', state[spec.id] === text ? 'true' : 'false');
    opt.textContent = text;
    opt.addEventListener('mousedown', e => { e.preventDefault(); pick(spec, text); });
    list.appendChild(opt);
  });
}
function open(spec) {
  const input = document.getElementById(spec.id);
  const menu = input.closest('.select__container').querySelector('.select__menu');
  menu.hidden = false;
  input.setAttribute('aria-expanded', 'true');
  input.setAttribute('aria-controls', 'react-select-' + spec.id + '-listbox');
  render(spec);
}
function close(spec) {
  const input = document.getElementById(spec.id);
  const menu = input.closest('.select__container').querySelector('.select__menu');
  menu.hidden = true;
  if (spec.lazy) loaded.add(spec.id);  // the list arrived while open, but only the next open shows it
  input.setAttribute('aria-expanded', 'false');
  input.removeAttribute('aria-controls');
  input.value = '';
}
function pick(spec, text) {
  const box = document.getElementById(spec.id).closest('.select__control');
  if (spec.multi) {
    state[spec.id] = (state[spec.id] ? state[spec.id] + '; ' : '') + text;
    const chip = document.createElement('div');
    chip.className = 'select__multi-value';
    chip.innerHTML = '<div class="select__multi-value__label"></div><div role="button" aria-label="Remove">x</div>';
    chip.firstChild.textContent = text;
    box.querySelector('.select__value-container').insertBefore(chip, box.querySelector('.select__input'));
  } else {
    state[spec.id] = text;
    box.querySelector('.select__single-value').textContent = shortForm(spec, text);
  }
  close(spec);
}
SPECS.forEach(spec => {
  const input = document.getElementById(spec.id);
  input.addEventListener('mousedown', () => open(spec));
  input.addEventListener('focus', () => open(spec));
  input.addEventListener('input', () => { open(spec); });
  input.addEventListener('keydown', e => { if (e.key === 'Escape') close(spec); });
  input.addEventListener('blur', () => close(spec));
});
window.__picked = state;
"""


# `?extra=1` adds a required question no profile key covers (the real Robinhood wording): Task 37's one call
EXTRA = {
    "id": "question_office",
    "label": "What is your preferred office location?",
    "required": True,
    "options": ["New York, NY", "Menlo Park, CA", "Remote"],
}


def dropdowns_html(extra: bool = False) -> str:
    """The fixture page: a text field, the dropdowns, a hidden phone-widget list, a Submit button."""
    specs = [*DROPDOWNS, EXTRA] if extra else DROPDOWNS
    fields = "".join(_dropdown_html(spec) for spec in specs)
    script = _SCRIPT.replace("__SPECS__", json.dumps(specs))
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Senior Engineer — Acme</title></head>
<body>
<main>
  <h1>Apply for Senior Engineer at Acme</h1>
  <form onsubmit="return false">
    <label for="first_name">First Name</label>
    <input id="first_name" name="first_name" type="text" aria-required="true">
    <div class="iti__country-container" style="display:none">
      <input id="iti-0__search-input" type="search" role="combobox" aria-label="Search"
             aria-controls="iti-0__country-listbox" aria-autocomplete="list">
      <ul id="iti-0__country-listbox" role="listbox">
        <li role="option" aria-selected="false">Afghanistan +93</li>
        <li role="option" aria-selected="false">Albania +355</li>
      </ul>
    </div>
    {fields}
    <button type="submit">Submit application</button>
  </form>
</main>
<script>{script}</script>
</body>
</html>
"""
