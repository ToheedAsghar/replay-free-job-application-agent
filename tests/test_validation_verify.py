"""V2/V3 tests — post-action read-back, page-end gate, shared success gate.

Rule text: specs/validation.md (V2, V3).
"""

import logging

import pytest

from jobagent.validation import ValidationError
from jobagent.validation.verify import (
    GateResult,
    PageState,
    classify_page_state,
    success_gate,
    verify_readback,
)

# --- V2: post-action verification (read-back) -------------------------------------------------


def test_v2_text_readback_match_passes() -> None:
    verify_readback(action_type="fill_text", intended="Jordan Example", actual="Jordan Example")


def test_v2_text_readback_mismatch_fails() -> None:
    with pytest.raises(ValidationError) as excinfo:
        verify_readback(action_type="fill_text", intended="Jordan Example", actual="Somebody Else")
    assert excinfo.value.rule == "V2"
    assert "Jordan Example" in str(excinfo.value) and "Somebody Else" in str(excinfo.value)


def test_v2_phone_formatting_is_ignored() -> None:
    # (555) 123-4567 ≡ 5551234567 (specs/validation.md V2)
    verify_readback(
        action_type="fill_text",
        intended="(555) 123-4567",
        actual="5551234567",
        kind="phone",
    )
    verify_readback(
        action_type="fill_text",
        intended="5551234567",
        actual="(555) 123-4567",
        kind="phone",
    )


def test_v2_phone_digits_still_must_match() -> None:
    with pytest.raises(ValidationError, match="V2"):
        verify_readback(action_type="fill_text", intended="(555) 123-4567", actual="5559998888", kind="phone")


def test_v2_plain_text_does_not_get_phone_normalization() -> None:
    with pytest.raises(ValidationError, match="V2"):
        verify_readback(action_type="fill_text", intended="123-45", actual="12345", kind="text")


def test_v2_select_option_readback() -> None:
    verify_readback(action_type="select_option", intended="Yes", actual="Yes")
    with pytest.raises(ValidationError, match="V2"):
        verify_readback(action_type="select_option", intended="Yes", actual="No")


def test_v2_checkbox_state_readback() -> None:
    verify_readback(action_type="check", intended="checked", actual="checked")
    with pytest.raises(ValidationError, match="V2"):
        verify_readback(action_type="check", intended="checked", actual="unchecked")


def test_v2_upload_readback_filename_present(tmp_path) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    verify_readback(action_type="upload_file", intended=str(resume), actual="resume.pdf")
    with pytest.raises(ValidationError, match="V2"):
        verify_readback(action_type="upload_file", intended=str(resume), actual="")


def test_v2_failure_names_the_action_type_for_v4_feedback() -> None:
    with pytest.raises(ValidationError) as excinfo:
        verify_readback(action_type="fill_text", intended="a@b.c", actual="")
    message = str(excinfo.value)
    assert "V2" in message
    assert "fill_text" in message


# --- V3: page-end gate ------------------------------------------------------------------------


def test_v3_continue_while_required_fields_remain() -> None:
    assert classify_page_state(required_remaining=3, submit_found=True) is PageState.CONTINUE


def test_v3_page_advanced() -> None:
    assert classify_page_state(required_remaining=0, submit_found=False, page_advanced=True) is PageState.PAGE_ADVANCED


def test_v3_page_complete_when_required_filled_and_submit_present() -> None:
    assert classify_page_state(required_remaining=0, submit_found=True) is PageState.PAGE_COMPLETE


def test_v3_unknown_when_no_required_left_but_no_submit() -> None:
    assert classify_page_state(required_remaining=0, submit_found=False) is PageState.UNKNOWN


def test_v3_unknown_when_page_not_recognizable() -> None:
    assert classify_page_state(required_remaining=5, submit_found=True, recognizable=False) is PageState.UNKNOWN


def test_v3_page_advanced_takes_precedence_over_remaining_fields() -> None:
    assert classify_page_state(required_remaining=5, submit_found=False, page_advanced=True) is PageState.PAGE_ADVANCED


# --- One shared success gate ------------------------------------------------------------------


def test_gate_passes_when_all_checks_pass() -> None:
    result = success_gate(required_fields_correct=True, submit_found=True, submit_clicked=False)
    assert result == GateResult(ok=True, failed_checks=())


def test_gate_names_required_fields_check_when_it_fails() -> None:
    result = success_gate(required_fields_correct=False, submit_found=True, submit_clicked=False)
    assert not result.ok
    assert result.failed_checks == ("required_fields_correct",)


def test_gate_names_submit_found_check_when_it_fails() -> None:
    result = success_gate(required_fields_correct=True, submit_found=False, submit_clicked=False)
    assert not result.ok
    assert result.failed_checks == ("submit_found",)


def test_gate_names_submit_not_clicked_check_when_it_fails() -> None:
    result = success_gate(required_fields_correct=True, submit_found=True, submit_clicked=True)
    assert not result.ok
    assert result.failed_checks == ("submit_not_clicked",)


def test_gate_reports_every_failed_check_independently() -> None:
    result = success_gate(required_fields_correct=False, submit_found=False, submit_clicked=True)
    assert set(result.failed_checks) == {"required_fields_correct", "submit_found", "submit_not_clicked"}


def test_gate_logs_which_check_failed(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="jobagent.validation.verify"):
        success_gate(required_fields_correct=False, submit_found=True, submit_clicked=False)
    assert any("required_fields_correct" in record.message for record in caplog.records)


def test_v2_upload_readback_handles_fakepath_and_widget_labels(tmp_path) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    # real browsers report C:\fakepath\...; ATS widgets append labels
    verify_readback(action_type="upload_file", intended=str(resume), actual="C:\\fakepath\\resume.pdf")
    verify_readback(action_type="upload_file", intended=str(resume), actual="resume.pdf (Remove)")
    with pytest.raises(ValidationError, match="V2"):
        verify_readback(action_type="upload_file", intended=str(resume), actual="other-cover-letter.pdf")


def test_v2_phone_non_digit_or_blank_values_do_not_falsely_pass() -> None:
    # both normalize to "" but the values are not equivalent
    with pytest.raises(ValidationError, match="V2"):
        verify_readback(action_type="fill_text", intended="abc", actual="", kind="phone")
    with pytest.raises(ValidationError, match="V2"):
        verify_readback(action_type="fill_text", intended="", actual="abc", kind="phone")
    # both genuinely blank is fine
    verify_readback(action_type="fill_text", intended="", actual="", kind="phone")


def test_gate_mock_mode_passes_when_post_received() -> None:
    # mock full-submit path: Submit IS clicked — success is the POST being received
    result = success_gate(required_fields_correct=True, submit_found=True, submit_clicked=True, post_received=True)
    assert result.ok
    assert result.failed_checks == ()


def test_gate_mock_mode_fails_when_post_not_received() -> None:
    result = success_gate(required_fields_correct=True, submit_found=True, submit_clicked=True, post_received=False)
    assert not result.ok
    assert result.failed_checks == ("post_received",)


def test_gate_mock_mode_ignores_submit_not_clicked_check() -> None:
    # in mock mode the "not clicked" rule is replaced by the received rule
    result = success_gate(required_fields_correct=True, submit_found=True, submit_clicked=True, post_received=True)
    assert "submit_not_clicked" not in result.failed_checks


def test_gate_names_each_failed_field_after_the_required_fields_check() -> None:
    """Phase 5: a required field left wrong or empty is named, so a skipped dropdown is visible."""
    result = success_gate(
        required_fields_correct=False,
        submit_found=True,
        submit_clicked=False,
        failed_fields=("Country*", "Pronouns *"),
    )
    assert result.failed_checks == ("required_fields_correct", "field:Country*", "field:Pronouns *")


def test_gate_ignores_failed_field_names_when_the_fields_check_passed() -> None:
    result = success_gate(required_fields_correct=True, submit_found=True, submit_clicked=False, failed_fields=("x",))
    assert result.ok and result.failed_checks == ()
