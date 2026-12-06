"""Break-surface tests — behave-like-real parity, deterministic breaks, serve helper.

Rule citations: docs/plan.md Task 13 (broken_page ACs): original.html field-index
parity with the live-captured expected_index.json (offline, no network in tests);
break.py determinism + soft/hard scope (ids/names, +labels, label-for rewiring);
serve helper starts/stops cleanly with no hardcoded ports.
"""

from __future__ import annotations

import importlib.util
import json
import re
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from jobagent.baseline.agent_a import build_field_index
from jobagent.browser.session import BrowserSession

BROKEN = Path(__file__).resolve().parent.parent / "broken_page"


def _load(module_name: str, filename: str):
    # `break` is a Python keyword — load both helper modules by path instead
    spec = importlib.util.spec_from_file_location(module_name, BROKEN / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


break_mod = _load("break_surface", "break.py")
serve_mod = _load("break_serve", "serve.py")

ALLOW_LOCAL = ("http://127.0.0.1", "data:", "about:")


def _snapshot_index(base_url: str, page: str) -> dict[str, dict]:
    """Field index of a served page with ALL external requests aborted (offline by construction)."""
    with BrowserSession(expected_domain="127.0.0.1") as session:
        session.page.route(
            "**/*",
            lambda route: route.continue_() if route.request.url.startswith(ALLOW_LOCAL) else route.abort(),
        )
        session.goto(f"{base_url}/{page}")
        session.wait_for_selector("input, select, textarea", timeout=10_000)
        keys, index = build_field_index(session.snapshot())
        return {key: index[key] for key in keys}


def _fields(index: dict[str, dict]) -> dict[str, tuple[str, bool]]:
    """Non-button entries as key → (kind, required) — buttons are out of parity scope
    (their snapshot text is innerText/render-state dependent; see edge-cases.md #11)."""
    return {key: (e["kind"], e["required"]) for key, e in index.items() if e["kind"] != "button"}


class _Structure(HTMLParser):
    """Ordered (tag, attrs, text, inside_label) stream for structural comparison."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.items: list[tuple[str, dict[str, str], str, bool]] = []
        self._label_depth = 0

    def _parse_source(self, source: str) -> None:
        self.feed(source)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("label", "legend"):
            self._label_depth += 1
        self.items.append((tag, {name: value or "" for name, value in attrs}, None, self._label_depth > 0))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag in ("label", "legend"):
            self._label_depth -= 1  # self-closing label: close immediately

    def handle_endtag(self, tag: str) -> None:
        self.items.append((f"/{tag}", {}, None, self._label_depth > 0))
        if tag in ("label", "legend") and self._label_depth > 0:
            self._label_depth -= 1

    def handle_data(self, data: str) -> None:
        self.items.append(("", {}, data, self._label_depth > 0))


def _structure(source: str) -> _Structure:
    parsed = _Structure()
    parsed._parse_source(source)
    return parsed


def _expected_fields() -> list[tuple[str, str, bool]]:
    data = json.loads((BROKEN / "expected_index.json").read_text(encoding="utf-8"))
    return [(f["key"], f["kind"], f["required"]) for f in data["fields"]]


# ── AC: parity test passes (offline, no network in tests) ──


def test_original_field_index_matches_live_capture() -> None:
    with serve_mod.serve(BROKEN) as base:
        index = _snapshot_index(base, "original.html")
    # the committed index came from the live Greenhouse page; the copy must match it. It was captured
    # (2026-12-05) when custom dropdowns were left out of the index, so the parity stays in that scope.
    fields = _fields(index)
    assert [(key, *value) for key, value in fields.items() if value[0] != "combobox"] == _expected_fields()
    # Phase 5 (Task 32): the copy's required custom dropdowns now reach the index, so the gate counts them
    dropdowns = [key for key, (kind, required) in fields.items() if kind == "combobox" and required]
    assert dropdowns and any(key.startswith("Have you ever worked for Robinhood") for key in dropdowns)
    # fill-only learn needs its Submit target on the copy (hard block keys off this text)
    assert "Submit application" in index


# ── AC: break.py is deterministic (same input → same bytes) ──


def test_break_is_deterministic_and_reproduces_committed_outputs() -> None:
    original = (BROKEN / "original.html").read_text(encoding="utf-8")
    for mode in ("soft", "hard"):
        derived = break_mod.derive(original, mode)
        assert derived == break_mod.derive(original, mode), f"{mode} break is not deterministic"
        committed = (BROKEN / f"{mode}.html").read_text(encoding="utf-8")
        assert derived == committed, f"committed {mode}.html is stale — rerun broken_page/break.py"
        assert derived != original, f"{mode} break changed nothing"


# ── review fixes: uppercase attrs, placeholder keys, label stack, suffix placement ──


def test_break_rewrites_uppercase_attributes_and_placeholders() -> None:
    # HTMLParser lowercases attribute names but the raw source may not (ID=) —
    # matching must be case-insensitive or every rewrite silently skips
    source = (
        '<form><LABEL FOR="q1" ID="lab1">Q?</LABEL><INPUT ID="q1" NAME="q1" PLACEHOLDER="Type here" TYPE="text"></form>'
    )
    soft = break_mod.derive(source, "soft")
    assert 'ID="bp_' in soft and 'NAME="bp_' in soft, "uppercase id/name were not renamed"
    assert 'FOR="bp_' in soft, "uppercase for= was not rewired"
    assert 'ID="q1"' not in soft and 'NAME="q1"' not in soft
    assert 'ID="lab1"' in soft, "non-control ids stay untouched (scope)"
    # placeholder is labelFor's last arm — a placeholder-only field's key must
    # change in hard mode too, or it would silently keep matching its old step
    hard = break_mod.derive(source, "hard")
    assert 'PLACEHOLDER="Type here (v2)"' in hard
    assert ">Q? (v2)<" in hard


def test_hard_suffix_lands_on_text_not_the_required_asterisk() -> None:
    # required-field labels end with <span aria-hidden="true">*</span> — suffixing
    # that node would read "Full Name * (v2)" / key "…above.* (v2)"
    source = '<label for="x">Full Name<span aria-hidden="true">*</span></label><input id="x" type="text">'
    hard = break_mod.derive(source, "hard")
    assert ">Full Name (v2)<span" in hard
    assert "* (v2)" not in hard


def test_break_label_context_does_not_leak_past_self_closing_labels() -> None:
    # a <label/> pushes no context; data after it is outside every label and
    # must never be suffixed (a leaked context would swallow it)
    source = '<label for="a"/>Stray text<label for="b">Real</label><input id="a" type="text"><input id="b" type="text">'
    hard = break_mod.derive(source, "hard")
    assert ">Stray text<" in hard, "text outside any label was rewritten"
    assert ">Real (v2)<" in hard


# ── AC: soft changes only ids/names (+ their references); hard adds labels ──


def test_soft_break_changes_only_ids_names_and_references() -> None:
    original = _structure((BROKEN / "original.html").read_text(encoding="utf-8"))
    soft = _structure((BROKEN / "soft.html").read_text(encoding="utf-8"))
    assert len(soft.items) == len(original.items)
    control_tags = {"input", "select", "textarea", "button"}
    reference_attrs = {"for", "aria-labelledby", "aria-describedby"}
    for (otag, oattrs, otext, _), (stag, sattrs, stext, _) in zip(original.items, soft.items):
        assert stag == otag, "soft break must not add, remove, or reorder elements"
        assert stext == otext, "soft break must not touch any text"
        for name in set(oattrs) | set(sattrs):
            if oattrs.get(name) == sattrs.get(name):
                continue
            if name in ("id", "name"):
                # renaming is scoped to form controls — a div/script id rewrite
                # would silently widen the break beyond what the AC allows
                assert otag in control_tags, f"soft break renamed {name!r} on non-control <{otag}>"
            else:
                assert name in reference_attrs, f"soft break rewrote unexpected attribute {name!r}"

    # every label binding resolves: for-targets present in the original still exist
    # (pre-existing dangling labels — e.g. a JS-created id — stay exactly as they were)
    orig_ids = {
        attrs["id"]
        for tag, attrs, _, _ in original.items
        if tag in ("input", "select", "textarea", "button") and attrs.get("id")
    }
    soft_ids = {
        attrs["id"]
        for tag, attrs, _, _ in soft.items
        if tag in ("input", "select", "textarea", "button") and attrs.get("id")
    }
    orig_fors = [attrs["for"] for tag, attrs, _, _ in original.items if tag == "label" and attrs.get("for")]
    soft_fors = [attrs["for"] for tag, attrs, _, _ in soft.items if tag == "label" and attrs.get("for")]
    dangling_orig = {f for f in orig_fors if f not in orig_ids}
    dangling_soft = {f for f in soft_fors if f not in soft_ids}
    assert dangling_soft == dangling_orig  # no NEW dangling labels — rewiring preserved bindings
    rewired = [f for f in soft_fors if f not in dangling_soft]
    assert rewired, "expected rewired label bindings"
    assert all(f.startswith("bp_") for f in rewired)
    # control ids really were renamed
    assert soft_ids.isdisjoint(orig_ids) and len(soft_ids) == len(orig_ids)


# ── AC (Task 14 precondition): soft keeps label-keyed fields locatable ──


def test_soft_break_keeps_label_keyed_fields_locatable() -> None:
    with serve_mod.serve(BROKEN) as base:
        orig_index = _snapshot_index(base, "original.html")
        soft_index = _snapshot_index(base, "soft.html")

    orig_fields = _fields(orig_index)
    soft_fields = _fields(soft_index)
    assert len(soft_fields) == len(orig_fields)  # nothing gained or lost
    # keys sourced from label/aria/placeholder text are untouched by a soft break and
    # must survive verbatim — that is what lets rung (b) heal instead of rung (c)
    name_or_id_sourced = {key for key, entry in orig_index.items() if key in (entry.get("name"), entry.get("id"))}
    stable = {key for key in orig_fields if key not in name_or_id_sourced}
    assert stable <= set(soft_fields), f"soft broke label-keyed fields: {stable - set(soft_fields)}"
    # the known exception: a name-sourced key follows its renamed name (not required here)
    renamed = name_or_id_sourced & set(orig_fields)
    assert renamed and renamed.isdisjoint(soft_fields)


# ── AC: hard renames labels → every field key changes; value texts untouched ──


def test_hard_break_changes_every_field_key() -> None:
    with serve_mod.serve(BROKEN) as base:
        orig_index = _snapshot_index(base, "original.html")
        hard_index = _snapshot_index(base, "hard.html")

    orig_fields = _fields(orig_index)
    hard_fields = _fields(hard_index)
    assert len(hard_fields) == len(orig_fields)
    assert set(orig_fields).isdisjoint(hard_fields), "hard break must change every field key"
    # the required set is what Task 14's repair must re-key — every one changed
    req_orig = {key for key, (_, required) in orig_fields.items() if required}
    req_hard = {key for key, (_, required) in hard_fields.items() if required}
    assert len(req_hard) == len(req_orig) and req_orig.isdisjoint(req_hard)
    assert "First Name (v2)" in hard_fields  # the suffix landed where the demo expects it


def test_hard_break_spares_value_texts_and_element_structure() -> None:
    original_src = (BROKEN / "original.html").read_text(encoding="utf-8")
    hard_src = (BROKEN / "hard.html").read_text(encoding="utf-8")
    original = _structure(original_src)
    hard = _structure(hard_src)

    # same elements, same order — hard only rewrites text and attributes
    assert [item[0] for item in hard.items] == [item[0] for item in original.items]

    # <option> texts carry playbook select values — never touched
    def options(src: str) -> list[str]:
        return re.findall(r"<option[^>]*>([^<]*)</option>", src)

    assert options(hard_src) == options(original_src)
    # text rewrites are confined to label/legend subtrees; id/name renames to
    # form controls only (same scope regression guard as the soft test)
    control_tags = {"input", "select", "textarea", "button"}
    for (otag, oattrs, otext, oinside), (htag, hattrs, htext, hinside) in zip(original.items, hard.items):
        if otext != htext:
            assert oinside and hinside, f"text changed outside a label/legend: {otag} → {htag}: {otext!r} → {htext!r}"
        for name in ("id", "name"):
            if oattrs.get(name) != hattrs.get(name):
                assert otag in control_tags, f"hard break renamed {name!r} on non-control <{otag}>"
    # every original for-binding still resolves (pre-existing dangling ones stay as-is)
    hard_ids = {
        attrs["id"]
        for tag, attrs, _, _ in hard.items
        if tag in ("input", "select", "textarea", "button") and attrs.get("id")
    }
    hard_fors = [attrs["for"] for tag, attrs, _, _ in hard.items if tag == "label" and attrs.get("for")]
    assert {f for f in hard_fors if f not in hard_ids} == {"resume_text", "cover_letter_text"}


# ── AC: serve helper starts/stops cleanly (no hardcoded ports) ──


def test_serve_helper_ephemeral_port_and_clean_shutdown() -> None:
    with serve_mod.serve(BROKEN) as first:
        with urllib.request.urlopen(f"{first}/expected_index.json", timeout=5) as response:
            payload = json.loads(response.read())
    assert payload["fields"], "served fixture must be readable while the context is active"

    # a second serve must get a DIFFERENT port — a hardcoded constant would repeat,
    # while bind(0) hands back whatever the OS has free (proves no fixed port)
    with serve_mod.serve(BROKEN) as second:
        pass
    assert first != second, f"serve() reused a hardcoded port: {first}"

    # after both contexts exit the listeners are gone — no leaked server threads
    for base_url in (first, second):
        try:
            urllib.request.urlopen(f"{base_url}/expected_index.json", timeout=2)
        except (urllib.error.URLError, OSError):
            continue
        raise AssertionError(f"serve() left its HTTP server running after exit: {base_url}")
