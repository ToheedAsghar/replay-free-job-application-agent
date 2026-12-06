"""Task 33: the free re-score of the Phase 4 run log under the honest gate (no browser, no network)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

DEMO = Path(__file__).resolve().parent.parent / "demo"
_spec = importlib.util.spec_from_file_location("count_required_dropdowns", DEMO / "count_required_dropdowns.py")
assert _spec is not None and _spec.loader is not None
count = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(count)


def test_required_dropdowns_lists_only_required_comboboxes() -> None:
    index = {
        "Country*": {"kind": "combobox", "required": True},
        "Favourite colour": {"kind": "combobox", "required": False},
        "Email": {"kind": "text", "required": True},
    }
    assert count.required_dropdowns(index) == ["Country*"]


def test_rescore_keeps_a_pass_only_where_no_required_dropdown_was_found() -> None:
    rows = [
        {"agent": "baseline_a", "leg": "single", "job": "a", "ok": True},
        {"agent": "baseline_b", "leg": "single", "job": "b", "ok": True},
        {"agent": "ours", "leg": "learn", "job": "b", "ok": False},
        {"agent": "ours", "leg": "replay", "job": "closed", "ok": True},
    ]
    out = count.rescore(rows, {"a": ["Country*"], "b": [], "closed": None})
    assert [r["new_ok"] for r in out] == [False, True, False, None]  # None: not measured, never guessed
