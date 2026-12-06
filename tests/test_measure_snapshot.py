"""demo/measure_snapshot.py — token count of the form-scoped snapshot vs the full page, no model call."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

HTML = (
    "<!doctype html><html><head><style>body{margin:0}</style><script>var tracking = 1;</script></head><body>"
    "<nav>" + "<a href='/x'>link</a>" * 40 + "</nav>"
    "<form><label for='n'>Full name</label><input id='n' name='n' required>"
    "<button type='submit'>Submit application</button></form></body></html>"
)


def _load():
    spec = importlib.util.spec_from_file_location("measure_snapshot", REPO / "demo" / "measure_snapshot.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _encoding(measure):
    try:
        return measure.encoder_for("gpt-4o-mini")
    except Exception as exc:  # noqa: BLE001 — the BPE file is downloaded once; offline CI cannot
        pytest.skip(f"tokenizer data unavailable offline: {exc}")


def test_the_tokenizer_is_the_one_for_the_model_in_pricing_json() -> None:
    measure = _load()
    from jobagent.config import load_pricing

    assert measure.DEFAULT_MODEL in load_pricing()  # a model we actually price, so the count matches the meter
    assert measure.encoder_for(measure.DEFAULT_MODEL).name == "o200k_base"


def test_count_tokens_is_exact_on_a_fixed_string() -> None:
    measure = _load()
    encoding = _encoding(measure)
    assert measure.count_tokens("hello world", encoding) == 2
    assert measure.count_tokens("", encoding) == 0


def test_the_snapshot_is_smaller_than_the_page_and_the_ratio_is_the_division() -> None:
    measure = _load()
    encoding = _encoding(measure)
    snapshot = json.dumps({"fields": [{"label": "Full name", "required": True}], "buttons": ["Submit application"]})
    result = measure.compare(HTML, snapshot, encoding)
    assert result["snapshot_tokens"] == measure.count_tokens(snapshot, encoding)
    assert result["page_tokens"] == measure.count_tokens(HTML, encoding)
    assert result["page_tokens"] > result["snapshot_tokens"] > 0
    assert result["ratio"] == round(result["page_tokens"] / result["snapshot_tokens"], 2)


def test_an_empty_snapshot_has_no_ratio_not_a_division_error() -> None:
    measure = _load()
    encoding = _encoding(measure)
    assert measure.compare(HTML, "", encoding)["ratio"] is None
