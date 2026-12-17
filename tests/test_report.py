"""Tests for src/report.py — template substitution is strict."""

import pytest

from src.report import render_report, write_report

TEMPLATE = (
    "# Debug report — {{JIRA_KEY}}\n\n"
    "Target: {{TARGET_DISPLAY}} in {{ENV}}.\n"
)


def test_renders_all_tokens(tmp_path):
    tpl = tmp_path / "t.md"
    tpl.write_text(TEMPLATE)
    out = render_report(
        {"JIRA_KEY": "ABC-123", "TARGET_DISPLAY": "my-service", "ENV": "prod"},
        template_path=tpl)
    assert "ABC-123" in out and "my-service" in out and "prod" in out
    assert "{{" not in out


def test_missing_token_raises(tmp_path):
    tpl = tmp_path / "t.md"
    tpl.write_text(TEMPLATE)
    with pytest.raises(KeyError, match="TARGET_DISPLAY"):
        render_report({"JIRA_KEY": "ABC-123", "ENV": "prod"}, template_path=tpl)


def test_tokens_with_digits_are_substituted(tmp_path):
    tpl = tmp_path / "t.md"
    tpl.write_text("| {{POINT_1}} | {{VERIFY_2}} |\n")
    out = render_report({"POINT_1": "p", "VERIFY_2": "v"}, template_path=tpl)
    assert out == "| p | v |\n"


def test_write_report(tmp_path):
    path = write_report("ABC-123", "# hi\n", out_dir=tmp_path)
    assert path.name == "ABC-123.md"
    assert path.read_text() == "# hi\n"
