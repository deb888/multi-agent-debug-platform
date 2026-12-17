"""Tests for src/config.py — validation errors name the exact missing var."""

import pytest

from src.config import ConfigError, validate

BASE = {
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


def test_valid_dev_config():
    cfg = validate("dev", dict(BASE))
    assert cfg.env == "dev"
    assert cfg.aws_profile == "dev-prof"
    assert cfg.aws_region == "ap-southeast-2"
    assert cfg.aws_role_arn is None
    assert cfg.time_window_minutes == 60


def test_optional_role_arn_and_window():
    values = dict(BASE, AWS_ROLE_ARN_PROD="arn:aws:iam::1:role/R",
                  DEBUG_DEFAULT_TIME_WINDOW_MINUTES="30")
    cfg = validate("prod", values)
    assert cfg.aws_role_arn == "arn:aws:iam::1:role/R"
    assert cfg.time_window_minutes == 30


def test_missing_var_names_it():
    values = dict(BASE)
    del values["JIRA_API_TOKEN"]
    with pytest.raises(ConfigError, match="JIRA_API_TOKEN"):
        validate("dev", values)


def test_missing_env_aws_profile_names_it():
    values = dict(BASE)
    del values["AWS_PROFILE_PROD"]
    with pytest.raises(ConfigError, match="AWS_PROFILE_PROD"):
        validate("prod", values)
    # dev still validates — per-env validation only requires that env's vars
    validate("dev", values)


def test_unknown_env():
    with pytest.raises(ConfigError, match="Unknown environment"):
        validate("qa", dict(BASE))


def test_bad_window():
    with pytest.raises(ConfigError, match="whole number"):
        validate("dev", dict(BASE, DEBUG_DEFAULT_TIME_WINDOW_MINUTES="abc"))
    with pytest.raises(ConfigError, match="> 0"):
        validate("dev", dict(BASE, DEBUG_DEFAULT_TIME_WINDOW_MINUTES="0"))


def test_bad_new_relic_region():
    with pytest.raises(ConfigError, match="NEW_RELIC_REGION"):
        validate("dev", dict(BASE, NEW_RELIC_REGION="mars"))
