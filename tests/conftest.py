"""Keep every test away from the real run logs (storage/runs/tokens.jsonl and manifests.jsonl)."""

from __future__ import annotations

import pytest

from jobagent.llm.meter import Meter


@pytest.fixture(autouse=True)
def isolated_default_meter(tmp_path_factory, monkeypatch):
    """A test that builds `Meter()` with no path writes to a throwaway folder, never the user's log."""
    path = tmp_path_factory.mktemp("runs") / "tokens.jsonl"
    monkeypatch.setattr(Meter.__init__, "__defaults__", (path, None))
