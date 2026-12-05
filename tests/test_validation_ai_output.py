"""V1 tests — AI output validation before use. Rule text: specs/validation.md (V1)."""

from pathlib import Path

import pytest

from jobagent.validation import ValidationError
from jobagent.validation.ai_output import ALLOWED_ACTIONS, validate_ai_output

FIELDS = ["Full Name", "Email", "Phone", "City", "Resume", "Work authorization"]


def test_v1_rejects_invalid_json() -> None:
    with pytest.raises(ValidationError) as excinfo:
        validate_ai_output("Sure! I would fill the Email field...", fields=FIELDS)
    assert excinfo.value.rule == "V1"
    assert "json" in str(excinfo.value).lower()


def test_v1_rejects_prose_around_json() -> None:
    raw = 'Here is the action: {"action": "fill_text", "field": "Email", "value": "a@b.c"}'
    with pytest.raises(ValidationError, match="V1"):
        validate_ai_output(raw, fields=FIELDS)


def test_v1_rejects_illegal_action() -> None:
    raw = '{"action": "execute_shell", "field": "Email", "value": "x"}'
    with pytest.raises(ValidationError) as excinfo:
        validate_ai_output(raw, fields=FIELDS)
    assert excinfo.value.rule == "V1"
    assert "action" in str(excinfo.value).lower()


def test_v1_rejects_missing_field() -> None:
    raw = '{"action": "fill_text", "field": "Fax Number", "value": "123"}'
    with pytest.raises(ValidationError) as excinfo:
        validate_ai_output(raw, fields=FIELDS)
    assert "field" in str(excinfo.value).lower()


def test_v1_rejects_ambiguous_field() -> None:
    raw = '{"action": "fill_text", "field": "Email", "value": "a@b.c"}'
    with pytest.raises(ValidationError) as excinfo:
        validate_ai_output(raw, fields=["Email", "Email"])  # selector matches two elements
    assert "ambiguous" in str(excinfo.value).lower()


def test_v1_rejects_dropdown_value_not_in_dom_options() -> None:
    raw = '{"action": "select_option", "field": "Work authorization", "value": "Maybe"}'
    with pytest.raises(ValidationError) as excinfo:
        validate_ai_output(raw, fields=FIELDS, options={"Work authorization": ["Yes", "No"]})
    assert "option" in str(excinfo.value).lower()
    assert "Maybe" in str(excinfo.value)


def test_v1_rejects_upload_file_missing(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-resume.pdf"
    raw = f'{{"action": "upload_file", "field": "Resume", "value": "{missing}"}}'
    with pytest.raises(ValidationError) as excinfo:
        validate_ai_output(raw, fields=FIELDS)
    assert "file" in str(excinfo.value).lower()


def test_v1_accepts_valid_fill_text() -> None:
    raw = '{"action": "fill_text", "field": "Email", "value": "jordan@example.com"}'
    assert validate_ai_output(raw, fields=FIELDS) == {
        "action": "fill_text",
        "field": "Email",
        "value": "jordan@example.com",
    }


def test_v1_accepts_select_option_when_value_is_a_real_option() -> None:
    raw = '{"action": "select_option", "field": "Work authorization", "value": "Yes"}'
    result = validate_ai_output(raw, fields=FIELDS, options={"Work authorization": ["Yes", "No"]})
    assert result["value"] == "Yes"


def test_v1_accepts_upload_when_file_exists(tmp_path: Path) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    raw = f'{{"action": "upload_file", "field": "Resume", "value": "{resume}"}}'
    assert validate_ai_output(raw, fields=FIELDS)["action"] == "upload_file"


def test_v1_error_feeds_v4_with_specific_check() -> None:
    """The failure message must name the failed check so V4 can append it as error feedback."""
    raw = '{"action": "select_option", "field": "Work authorization", "value": "Maybe"}'
    with pytest.raises(ValidationError) as excinfo:
        validate_ai_output(raw, fields=FIELDS, options={"Work authorization": ["Yes", "No"]})
    message = str(excinfo.value)
    assert "V1" in message
    assert "option" in message.lower()
    assert "Yes" in message and "No" in message  # lists the real options as feedback


def test_v1_action_vocabulary_is_the_documented_set() -> None:
    assert ALLOWED_ACTIONS == {"fill_text", "select_option", "check", "uncheck", "upload_file", "click"}


def test_v1_rejects_unhashable_action_type_without_typeerror() -> None:
    for raw in (
        '{"action": ["fill_text"], "field": "Email", "value": "x"}',
        '{"action": {"type": "fill_text"}, "field": "Email", "value": "x"}',
    ):
        with pytest.raises(ValidationError) as excinfo:
            validate_ai_output(raw, fields=FIELDS)
        assert excinfo.value.rule == "V1"
        assert "action" in str(excinfo.value).lower()


def test_v1_rejects_fill_text_with_missing_or_null_value() -> None:
    for raw in (
        '{"action": "fill_text", "field": "Email"}',
        '{"action": "fill_text", "field": "Email", "value": null}',
        '{"action": "fill_text", "field": "Email", "value": 42}',
    ):
        with pytest.raises(ValidationError) as excinfo:
            validate_ai_output(raw, fields=FIELDS)
        assert excinfo.value.rule == "V1"
        assert "value" in str(excinfo.value).lower()


def test_v1_upload_of_the_allowed_file_is_accepted(tmp_path: Path) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    raw = f'{{"action": "upload_file", "field": "Resume", "value": "{resume}"}}'
    assert validate_ai_output(raw, fields=FIELDS, allowed_uploads=[resume])["action"] == "upload_file"


def test_v1_upload_of_another_file_in_the_same_folder_is_rejected(tmp_path: Path) -> None:
    """The resume's folder also holds profile.json (sensitive answers) — never uploadable."""
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    profile = tmp_path / "profile.json"
    profile.write_text("{}")
    raw = f'{{"action": "upload_file", "field": "Resume", "value": "{profile}"}}'
    with pytest.raises(ValidationError) as excinfo:
        validate_ai_output(raw, fields=FIELDS, allowed_uploads=[resume])
    assert excinfo.value.rule == "V1"
    assert "allowed" in str(excinfo.value).lower()


def test_v1_upload_rejects_path_traversal_to_another_file(tmp_path: Path) -> None:
    folder = tmp_path / "assets"
    folder.mkdir()
    resume = folder / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    outside = tmp_path / "sneaky.pdf"
    outside.write_bytes(b"%PDF-1.4")
    raw = f'{{"action": "upload_file", "field": "Resume", "value": "{folder}/../sneaky.pdf"}}'
    with pytest.raises(ValidationError) as excinfo:
        validate_ai_output(raw, fields=FIELDS, allowed_uploads=[resume])
    assert "allowed" in str(excinfo.value).lower()
