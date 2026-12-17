"""Tests for the three MCP configs: they parse and name the same 6 servers.

Also covers the CLI: debug bundle shape (mocked env, no AWS) and validate
(mocked subprocess for aws sts).
"""

import json
import subprocess
import tomllib
from pathlib import Path
from unittest import mock

import pytest

from src.cli import build_bundle, cmd_validate
from src.config import ConfigError

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_SERVERS = {"jira", "databricks-sql", "newrelic", "cloudwatch", "postgres", "debug-tools"}


def _servers_from_mcp_json(path: Path) -> set[str]:
    return set(json.loads(path.read_text())["mcpServers"])


def test_claude_config_names_five_servers():
    assert _servers_from_mcp_json(ROOT / ".mcp.json") == EXPECTED_SERVERS


def test_opencode_config_names_five_servers():
    data = json.loads((ROOT / "opencode.json").read_text())
    assert set(data["mcp"]["servers"]) == EXPECTED_SERVERS


def test_codex_config_names_five_servers():
    data = tomllib.loads((ROOT / ".codex" / "config.toml").read_text())
    names = {n.replace("_", "-") for n in data["mcp_servers"]}
    assert names == EXPECTED_SERVERS


def test_no_real_secrets_in_configs():
    # Each file must carry placeholders, never a real credential.
    # .mcp.json uses ${VAR}, opencode.json uses {env:NAME},
    # .codex/config.toml and .env.example use YOUR-* placeholders.
    placeholder_markers = {
        ".mcp.json": "${",
        "opencode.json": "{env:",
        "config.toml": "YOUR-",
        ".env.example": "YOUR-",
    }
    for path in [ROOT / ".mcp.json", ROOT / "opencode.json",
                 ROOT / ".codex" / "config.toml", ROOT / ".env.example"]:
        text = path.read_text()
        assert "AKIA" not in text, path  # no AWS access key id
        assert "NRAK-" not in text or "NRAK-YOUR" in text, path
        assert placeholder_markers[path.name] in text, path


ENV = {
    "JIRA_URL": "https://x.atlassian.net",
    "JIRA_USERNAME": "a@b.c",
    "JIRA_API_TOKEN": "tok",
    "DATABRICKS_WORKSPACE_HOST": "host",
    "DATABRICKS_WAREHOUSE_ID": "wh",
    "NEW_RELIC_API_KEY": "NRAK-x",
    "NEW_RELIC_ACCOUNT_ID": "123",
    "DATABASE_URL": "postgresql://u:p@h:5432/d",
    "AWS_PROFILE_DEV": "dev-prof",
    "AWS_REGION_DEV": "ap-southeast-2",
    "AWS_PROFILE_STAGING": "stg-prof",
    "AWS_REGION_STAGING": "ap-southeast-2",
    "AWS_PROFILE_PROD": "prod-prof",
    "AWS_REGION_PROD": "ap-southeast-2",
}


def test_debug_bundle_lambda(monkeypatch):
    monkeypatch.setenv("HOME", "/tmp")
    with mock.patch("src.config.load_env", return_value=dict(ENV)):
        bundle = build_bundle("ABC-123", "my-function", "dev", 60, None, None)
    assert bundle["jira_key"] == "ABC-123"
    assert bundle["target"]["kind"] == "lambda"
    assert bundle["log_groups"] == ["/aws/lambda/my-function"]
    assert bundle["aws"]["profile"] == "dev-prof"
    assert "DATABRICKS_TOKEN" not in json.dumps(bundle)
    assert "tok" not in json.dumps(bundle)  # no secrets in the bundle


def test_debug_bundle_ecs_arn(monkeypatch):
    arn = "arn:aws:ecs:ap-southeast-2:123456789012:service/c1/s1"
    with mock.patch("src.config.load_env", return_value=dict(ENV)):
        bundle = build_bundle("ABC-9", arn, "prod", None, None, None)
    assert bundle["target"]["kind"] == "ecs"
    assert bundle["target"]["cluster"] == "c1"
    assert bundle["target"]["service"] == "s1"
    assert bundle["time_window"]["minutes"] == 60  # default from config
    assert bundle["resolve_commands"]


def test_debug_bundle_missing_env_raises(monkeypatch):
    with mock.patch("src.config.load_env", return_value={}):
        with pytest.raises(ConfigError, match="Missing required"):
            build_bundle("ABC-1", "fn", "dev", 60, None, None)


def _ok_sts(*args, **kwargs):
    return subprocess.CompletedProcess(
        args=[], returncode=0,
        stdout='{"Account": "123", "Arn": "arn:aws:sts::123:assumed-role/R/u", "UserId": "U"}',
        stderr="")


def _fail_sts(*args, **kwargs):
    return subprocess.CompletedProcess(
        args=[], returncode=255, stdout="",
        stderr="An error occurred (ExpiredToken) when calling the GetCallerIdentity operation")


def test_validate_all_envs_ok(monkeypatch, capsys):
    with mock.patch("src.config.load_env", return_value=dict(ENV)):
        with mock.patch("subprocess.run", side_effect=_ok_sts):
            args = mock.Mock(env_file=None)
            assert cmd_validate(args) == 0
    assert "[dev] OK" in capsys.readouterr().out


def test_validate_reports_bad_session(monkeypatch, capsys):
    with mock.patch("src.config.load_env", return_value=dict(ENV)):
        with mock.patch("subprocess.run", side_effect=_fail_sts):
            args = mock.Mock(env_file=None)
            assert cmd_validate(args) == 1
    assert "FAIL" in capsys.readouterr().out
