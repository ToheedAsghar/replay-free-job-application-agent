"""Task 34: the custom-dropdown driver against the react-select-style fixture (mock `/dropdowns`).

Real headless chromium on localhost; no model, no network. Option texts mirror the real Affirm form.
"""

from __future__ import annotations

import threading
import time

import pytest
import uvicorn

from jobagent.baseline.agent_a import build_field_index
from jobagent.browser import combobox
from jobagent.browser.dom import read_field
from jobagent.browser.session import BrowserSession
from jobagent.validation import ValidationError
from mock_ats.app import app as mock_app

REGION = "Which U.S. State or Canadian Province do you reside in?*"


@pytest.fixture(scope="module")
def dropdowns_url():
    server = uvicorn.Server(uvicorn.Config(mock_app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/dropdowns"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def page_index(dropdowns_url: str):
    with BrowserSession(expected_domain="127.0.0.1") as session:
        session.goto(dropdowns_url)
        _, index = build_field_index(session.snapshot())
        yield session.page, index


def test_fixture_dropdowns_reach_the_index_and_the_phone_search_box_does_not(page_index) -> None:
    _, index = page_index
    dropdowns = {key for key, entry in index.items() if entry["kind"] == "combobox"}
    assert "Country*" in dropdowns and REGION in dropdowns and "Location (City)" in dropdowns
    assert not any("Search" in key for key in index)  # hidden widget box: not a form question


def test_options_are_read_from_the_dropdowns_own_list(page_index) -> None:
    page, index = page_index
    got = combobox.options(page, index["Pronouns *"])
    assert got[:3] == ["He/him/his", "She/her/hers", "They/them/theirs"]
    assert not any("Afghanistan" in text for text in got)  # the phone widget's options are never mixed in
    assert page.get_attribute('[id="question_pronouns"]', "aria-expanded") == "false"  # left closed


def test_a_pick_reads_back_as_the_option_text_even_when_the_box_shows_a_short_form(page_index) -> None:
    page, index = page_index
    combobox.select(page, index["Country*"], "United States +1")
    assert page.inner_text('[data-id="country"] .select__single-value') == "+1"  # what the box shows
    assert combobox.read(page, index["Country*"]) == "United States +1"
    assert read_field(page, index["Country*"]) == "United States +1"  # V2 path used by every agent


def test_a_list_loaded_by_its_first_open_is_read_on_that_first_call(page_index) -> None:
    # Checkpoint J (2026-12-07): the real Affirm Country list is empty on its first open and complete on the
    # next one; a menu held open never fills in. Fixture Country does the same.
    page, index = page_index
    assert combobox.options(page, index["Country*"])[:2] == ["United States +1", "Canada +1"]


def test_an_empty_dropdown_reads_back_as_empty(page_index) -> None:
    page, index = page_index
    assert read_field(page, index[REGION]) == ""


def test_an_option_missing_from_the_live_list_is_refused_before_any_click(page_index) -> None:
    page, index = page_index
    with pytest.raises(ValidationError, match="V1"):
        combobox.select(page, index[REGION], "Atlantis")
    assert read_field(page, index[REGION]) == ""


def test_an_async_list_is_searched_by_typing(page_index) -> None:
    page, index = page_index
    entry = index["Location (City)"]
    assert combobox.options(page, entry) == []  # nothing is listed until something is typed
    assert combobox.options(page, entry, query="Springfield") == [
        "Springfield, Illinois, United States",
        "Springfield, Missouri, United States",
    ]
    combobox.select(page, entry, "Springfield, Illinois, United States")
    assert combobox.read(page, entry) == "Springfield, Illinois, United States"


def test_picks_on_several_dropdowns_do_not_disturb_each_other(page_index) -> None:
    page, index = page_index
    combobox.select(page, index[REGION], "Illinois")
    combobox.select(page, index["Pronouns *"], "They/them/theirs")
    assert combobox.read(page, index[REGION]) == "Illinois"
    assert combobox.read(page, index["Pronouns *"]) == "They/them/theirs"


def test_a_multi_select_reads_back_its_chip(page_index) -> None:
    page, index = page_index
    entry = index["Please select up to 2 ethnicities that you most closely identify with.*"]
    assert combobox.read(page, entry) == ""
    combobox.select(page, entry, "I don't wish to answer")
    assert combobox.read(page, entry) == "I don't wish to answer"
