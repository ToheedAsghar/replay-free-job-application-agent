"""Deterministically derive soft.html / hard.html from original.html.

The break surface for Tasks 13/14 (docs/plan.md): original.html is a saved
local copy of a real Greenhouse form; this script derives the two break modes
from it — same input → same bytes, no randomness, no timestamps.

- **soft**: ids and names on form controls (input/select/textarea/button — the
  only ids/names the agent's selectors or label bindings ever reference) are
  renamed, and every ``for`` / ``aria-labelledby`` / ``aria-describedby``
  reference is rewired to the new ids in the SAME pass. Label text is untouched,
  so index keys stay stable and replay heals through rung (b). Without the
  rewiring, a soft break would unbind its labels and silently degrade into a
  hard/unkeyed break.
- **hard**: soft, plus the key-source text of labels and legends and the
  ``aria-label``/``placeholder`` of non-radio input/select/textarea controls is
  suffixed — index keys change, so learned steps become label drift and rung (c)
  repairs them. Buttons are excluded: their text is the Submit block's target and
  button keys are not field keys. Radio option labels and ``<option>`` texts are
  NEVER touched: playbook values store them as portable labels, and renaming them
  would break value resolution, not locators. Checkbox labels ARE renamed —
  check/uncheck executes by selector and verifies checked-state, never against
  label text.

Scope note: ids/names on non-control elements (divs, scripts, anchors) are left
alone — no agent selector or label binding ever references them, and leaving
them keeps the diff to exactly what the break means.
"""

from __future__ import annotations

import argparse
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal

Mode = Literal["soft", "hard"]
MODES: tuple[Mode, ...] = ("soft", "hard")

_SUFFIX = " (v2)"  # appended to key-source text in hard mode
_CONTROL_TAGS = frozenset({"input", "select", "textarea", "button"})
# input/select/textarea whose aria-label/placeholder feed FIELD keys — buttons are
# excluded (their text is the Submit block's target; button keys are not field keys)
_FIELD_TAGS = frozenset({"input", "select", "textarea"})
_ID_REF_ATTRS = ("for", "aria-labelledby", "aria-describedby")

_ATTR_RE = re.compile(r'(\s(?P<name>[A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*)(?P<value>"[^"]*"|\'[^\']*\'|[^\s>]+)')


def _line_starts(source: str) -> list[int]:
    starts = [0]
    for index, char in enumerate(source):
        if char == "\n":
            starts.append(index + 1)
    return starts


def _absolute(line_starts: list[int], pos: tuple[int, int]) -> int:
    lineno, offset = pos
    return line_starts[lineno - 1] + offset


def _escape_attr(value: str, quote: str) -> str:
    """Escape a decoded attribute value for its quote context on write-back."""
    escaped = value.replace("&", "&amp;").replace("<", "&lt;")
    if quote == '"':
        escaped = escaped.replace('"', "&quot;")
    elif quote == "'":
        escaped = escaped.replace("'", "&#39;")
    return escaped


def _tag_extent(source: str, start: int) -> int:
    """Index just past the `>` that ends the tag starting at `start` (quote-aware)."""
    index = start + 1
    quote: str | None = None
    while index < len(source):
        char = source[index]
        if quote is not None:
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == ">":
            return index + 1
        index += 1
    return len(source)


class _Plan(HTMLParser):
    """Pass 1: id/name rename maps + control types (for label eligibility)."""

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=False)
        self._source = source
        self.control_types: dict[str, str] = {}  # control id → tag/type discriminator
        reserved_ids: set[str] = set()
        reserved_names: set[str] = set()
        control_ids: list[str] = []
        control_names: list[str] = []  # distinct, first-seen order (radio groups share one)
        for match in _ATTR_RE.finditer(source):
            value = match.group("value").strip("\"'")
            if value:
                # raw source case (ID=) vs parser-lowercased names — compare folded
                attr_name = match.group("name").lower()
                if attr_name == "id":
                    reserved_ids.add(value)
                elif attr_name == "name":
                    reserved_names.add(value)
        self._reserved_ids = reserved_ids
        self._reserved_names = reserved_names
        self._control_ids = control_ids
        self._control_names = control_names

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _CONTROL_TAGS:
            return
        attr_map = {name: (value or "") for name, value in attrs}
        if attr_map.get("id"):
            self._control_ids.append(attr_map["id"])
            kind = attr_map.get("type", "").lower() if tag == "input" else tag
            self.control_types.setdefault(attr_map["id"], kind)
        if attr_map.get("name"):
            if attr_map["name"] not in self._control_names:
                self._control_names.append(attr_map["name"])

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def maps(self) -> tuple[dict[str, str], dict[str, str]]:
        id_map: dict[str, str] = {}
        counter = 0
        for old in self._control_ids:
            if old in id_map:
                continue
            counter += 1
            candidate = f"bp_{counter}"
            while candidate in self._reserved_ids or candidate in id_map.values():
                counter += 1
                candidate = f"bp_{counter}"
            id_map[old] = candidate
        name_map: dict[str, str] = {}
        counter = 0
        for old in self._control_names:
            counter += 1
            candidate = f"bp_{counter}"
            while candidate in self._reserved_names or candidate in name_map.values():
                counter += 1
                candidate = f"bp_{counter}"
            name_map[old] = candidate
        return id_map, name_map


class _Edits(HTMLParser):
    """Pass 2: collect (start, end, new_text) spans to rewrite on the raw source."""

    def __init__(
        self,
        source: str,
        mode: Mode,
        id_map: dict[str, str],
        name_map: dict[str, str],
        control_types: dict[str, str],
    ) -> None:
        super().__init__(convert_charrefs=False)
        self._source = source
        self._line_starts = _line_starts(source)
        self._mode = mode
        self._id_map = id_map
        self._name_map = name_map
        self._control_types = control_types
        self.edits: list[tuple[int, int, str]] = []
        # label/legend contexts currently open: eligible for text rename + data spans
        self._contexts: list[dict] = []

    # ── span helpers ───────────────────────────────────────────────────────

    def _attr_edits(self, tag: str, attrs: list[tuple[str, str | None]], tag_start: int) -> None:
        tag_end = _tag_extent(self._source, tag_start)
        tag_text = self._source[tag_start:tag_end]
        attr_map = {name: (value or "") for name, value in attrs}
        want: dict[str, str] = {}  # attr → new value ("" = skip)

        if tag in _CONTROL_TAGS:
            if attr_map.get("id") and attr_map["id"] in self._id_map:
                want["id"] = self._id_map[attr_map["id"]]
            if attr_map.get("name") and attr_map["name"] in self._name_map:
                want["name"] = self._name_map[attr_map["name"]]
        for ref in _ID_REF_ATTRS:  # for / aria-labelledby / aria-describedby
            value = attr_map.get(ref)
            if not value:
                continue
            rewired = " ".join(self._id_map.get(token, token) for token in value.split())
            if rewired != value:
                want[ref] = rewired
        if self._mode == "hard" and tag in _FIELD_TAGS:
            field_type = attr_map.get("type", "").lower() if tag == "input" else tag
            if field_type != "radio":
                # aria-label wins over label[for] in snapshot labelFor; placeholder is
                # its last arm — both are key sources, so both must change in hard mode
                if attr_map.get("aria-label"):
                    want["aria-label"] = attr_map["aria-label"] + _SUFFIX
                if attr_map.get("placeholder"):
                    want["placeholder"] = attr_map["placeholder"] + _SUFFIX

        if not want:
            return
        for match in _ATTR_RE.finditer(tag_text):
            # the parser lowercases attribute names; the raw source may not (ID=)
            name = match.group("name").lower()
            if name not in want:
                continue
            value_span = match.span("value")
            raw = match.group("value")
            quote = raw[0] if raw[:1] in ('"', "'") else ""
            # attr values arrive DECODED from the parser (&quot; → "); re-escape on
            # write or an embedded quote would terminate the attribute early
            new_inner = _escape_attr(want[name], quote)
            if not quote and any(char.isspace() for char in new_inner):
                quote, new_inner = '"', _escape_attr(want[name], '"')  # unquoted + space → quote it
            new_value = quote + new_inner + quote
            absolute_start = tag_start + value_span[0]
            absolute_end = tag_start + value_span[1]
            self.edits.append((absolute_start, absolute_end, new_value))

    # ── parser hooks ───────────────────────────────────────────────────────

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._on_start(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._on_start(tag, attrs, self_closing=True)

    def _on_start(self, tag: str, attrs: list[tuple[str, str | None]], *, self_closing: bool) -> None:
        tag_start = _absolute(self._line_starts, self.getpos())
        self._attr_edits(tag, attrs, tag_start)
        if self._mode != "hard":
            return
        attr_map = {name: (value or "") for name, value in attrs}
        if tag in ("label", "legend"):
            if self_closing:
                return  # <label/> has no content to rename — never push a context that cannot pop
            eligible = True
            target = attr_map.get("for")
            if target and self._control_types.get(target) == "radio":
                eligible = False  # a radio option label carries the playbook value
            self._contexts.append({"tag": tag, "eligible": eligible, "data": []})
        elif tag == "input" and attr_map.get("type", "").lower() == "radio":
            for context in self._contexts:  # wrapping option labels are value text too
                context["eligible"] = False

    def handle_data(self, data: str) -> None:
        if self._mode != "hard" or not data.strip() or not self._contexts:
            return
        if not self._contexts[-1]["eligible"]:
            return
        start = _absolute(self._line_starts, self.getpos())
        self._contexts[-1]["data"].append((start, start + len(data)))

    def handle_endtag(self, tag: str) -> None:
        if self._mode != "hard" or tag not in ("label", "legend"):
            return
        if not self._contexts or self._contexts[-1]["tag"] != tag:
            return  # unclosed or mismatched nesting — never pop someone else's context
        context = self._contexts.pop()
        if not context["eligible"] or not context["data"]:
            return
        # suffix the LONGEST text node: required-field labels end with a
        # <span aria-hidden="true">*</span>, and suffixing that would read
        # "First Name * (v2)" / key "…above.* (v2)" instead of suffixing the text
        start, end = max(
            context["data"],
            key=lambda span: (len(self._source[span[0] : span[1]].strip()), span[0]),
        )
        self.edits.append((start, end, self._source[start:end] + _SUFFIX))


def derive(source: str, mode: Mode) -> str:
    """Return `source` transformed into the soft/hard break — deterministic."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}: expected one of {MODES}")
    plan = _Plan(source)
    plan.feed(source)
    plan.close()
    id_map, name_map = plan.maps()
    edits = _Edits(source, mode, id_map, name_map, plan.control_types)
    edits.feed(source)
    edits.close()

    result = source
    previous_start = len(source) + 1
    for start, end, text in sorted(edits.edits, key=lambda edit: edit[0], reverse=True):
        assert start < previous_start, "overlapping break edits — source layout unexpected"
        assert 0 <= start <= end <= len(source), "edit outside the source"
        result = result[:start] + text + result[end:]
        previous_start = start
    return result


def main(argv: list[str] | None = None) -> int:
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Derive soft.html / hard.html from original.html")
    parser.add_argument("--source", type=Path, default=here / "original.html", help="input HTML")
    parser.add_argument("--out-dir", type=Path, default=here, help="where soft.html/hard.html land")
    args = parser.parse_args(argv)

    original = args.source.read_text(encoding="utf-8")
    for mode in MODES:
        out = args.out_dir / f"{mode}.html"
        out.write_text(derive(original, mode), encoding="utf-8")
        print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
