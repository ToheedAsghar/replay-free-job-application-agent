"""demo/pick_jobs.py — the frozen job set. The Greenhouse API is replaced by httpx.MockTransport."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest

REPO = Path(__file__).resolve().parent.parent
BOARDS = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel"]


def _load():
    spec = importlib.util.spec_from_file_location("pick_jobs", REPO / "demo" / "pick_jobs.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _client(
    *,
    empty: set[str] = frozenset(),
    missing: set[str] = frozenset(),
    no_questions: set[str] = frozenset(),
    redirected: set[str] = frozenset(),
):
    def handler(request: httpx.Request) -> httpx.Response:
        host = urlparse(str(request.url)).hostname
        if host == "careers.example.com":  # where a company-hosted board sends the applicant
            return httpx.Response(200, text="company careers page")
        if host == "job-boards.greenhouse.io":  # the canonical page the agents will open
            board = urlparse(str(request.url)).path.strip("/").split("/")[0]
            if board in redirected:
                return httpx.Response(302, headers={"location": f"https://careers.example.com/{board}"})
            return httpx.Response(200, text="application form")
        parts = urlparse(str(request.url)).path.strip("/").split("/")  # v1 boards <board> jobs [<id>]
        board = parts[2]
        if board in missing:
            return httpx.Response(404, json={"error": "not found"})
        if len(parts) == 4:  # the job list
            jobs = [] if board in empty else [{"id": n, "title": f"{board} job {n}"} for n in (101, 102, 103)]
            return httpx.Response(200, json={"jobs": jobs})
        questions = [] if board in no_questions else [{"label": "First Name", "required": True}]
        return httpx.Response(200, json={"id": int(parts[4]), "title": f"{board} job", "questions": questions})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_same_seed_gives_the_same_list() -> None:
    picker = _load()
    first = picker.pick_jobs(_client(), boards=BOARDS, seed=7, count=5, today="2026-12-06")
    second = picker.pick_jobs(_client(), boards=BOARDS, seed=7, count=5, today="2026-12-06")
    assert first == second
    assert picker.pick_jobs(_client(), boards=BOARDS, seed=8, count=5, today="2026-12-06")["jobs"] != first["jobs"]


def test_the_file_records_seed_date_and_boards() -> None:
    picker = _load()
    data = picker.pick_jobs(_client(), boards=BOARDS, seed=7, count=5, today="2026-12-06")
    assert data["seed"] == 7 and data["date"] == "2026-12-06"
    assert data["boards"] == sorted(job["board"] for job in data["jobs"])
    assert len(data["jobs"]) == 5 and len({job["board"] for job in data["jobs"]}) == 5  # 5 companies


def test_every_url_is_the_canonical_greenhouse_form() -> None:
    picker = _load()
    data = picker.pick_jobs(_client(), boards=BOARDS, seed=7, count=5, today="2026-12-06")
    for job in data["jobs"]:
        parsed = urlparse(job["url"])
        assert parsed.scheme == "https" and parsed.hostname == "job-boards.greenhouse.io"
        assert parsed.path == f"/{job['board']}/jobs/{job['id']}"


def test_boards_that_404_are_empty_or_have_no_questions_are_skipped() -> None:
    picker = _load()
    client = _client(missing={"alpha"}, empty={"bravo"}, no_questions={"charlie"})
    data = picker.pick_jobs(client, boards=BOARDS, seed=7, count=5, today="2026-12-06")
    assert {"alpha", "bravo", "charlie"}.isdisjoint(data["boards"])
    assert len(data["jobs"]) == 5


def test_boards_whose_canonical_url_redirects_off_greenhouse_are_skipped() -> None:
    """airbnb, okta and stripe do this for real: the V8 domain check would stop the run there."""
    picker = _load()
    data = picker.pick_jobs(
        _client(redirected={"alpha", "bravo", "charlie"}), boards=BOARDS, seed=7, count=5, today="2026-12-06"
    )
    assert {"alpha", "bravo", "charlie"}.isdisjoint(data["boards"])
    assert len(data["jobs"]) == 5


def test_too_few_usable_boards_is_an_error_not_a_short_list() -> None:
    picker = _load()
    with pytest.raises(RuntimeError, match="only 2 of 5"):
        picker.pick_jobs(_client(missing=set(BOARDS[2:])), boards=BOARDS, seed=7, count=5, today="2026-12-06")


def test_the_committed_file_is_well_formed() -> None:
    data = json.loads((REPO / "demo" / "jobs.json").read_text(encoding="utf-8"))
    assert {"seed", "date", "boards", "jobs", "mock"} <= set(data)
    assert len(data["jobs"]) == 5
    for job in data["jobs"]:
        assert urlparse(job["url"]).hostname == "job-boards.greenhouse.io"
    assert urlparse(data["mock"]["url"]).hostname == "127.0.0.1"  # the mock is localhost only
