"""Load and validate .env configuration.

Rules:
- Secrets come from .env only. This module never prints a secret value.
- Validation is per-environment: only the AWS profile/region/role for the
  chosen env (dev/staging/prod) is required, plus the always-required vars.
- Errors name the exact missing variable so the engineer can fix .env fast.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ENVS = ("dev", "staging", "prod")

# Required no matter which env is chosen.
ALWAYS_REQUIRED = (
    "JIRA_URL",
    "JIRA_USERNAME",
    "JIRA_API_TOKEN",
    "DATABRICKS_WORKSPACE_HOST",
    "DATABRICKS_WAREHOUSE_ID",
    "NEW_RELIC_API_KEY",
    "NEW_RELIC_ACCOUNT_ID",
    "DATABASE_URL",
)

# Per-env: suffix of the AWS_* variable for that environment.
ENV_AWS_VARS = ("AWS_PROFILE_{env}", "AWS_REGION_{env}")
ENV_AWS_OPTIONAL = ("AWS_ROLE_ARN_{env}",)


def _parse_env_file(path: Path) -> dict[str, str]:
    """Minimal .env parser (KEY=VALUE, # comments, optional quotes).

    Used only when python-dotenv is not installed. Values already present
    in the real environment win over the file.
    """
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def load_env(env_path: Path | None = None) -> dict[str, str]:
    """Load .env into os.environ (never overwriting real env vars).

    Returns the merged mapping. If python-dotenv is installed it does the
    loading; otherwise the built-in parser above is used.
    """
    path = env_path or Path(".env")
    if not path.exists():
        return dict(os.environ)
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(path, override=False)
    except ImportError:
        for key, value in _parse_env_file(path).items():
            os.environ.setdefault(key, value)
    return dict(os.environ)


@dataclass(frozen=True)
class DebugConfig:
    """Validated configuration for one debug session."""

    env: str
    aws_profile: str
    aws_region: str
    aws_role_arn: str | None
    jira_url: str
    databricks_workspace_host: str
    databricks_warehouse_id: str
    new_relic_account_id: str
    new_relic_region: str
    new_relic_mcp_url: str
    database_url: str
    time_window_minutes: int

    @property
    def new_relic_mcp_url_for_region(self) -> str:
        return self.new_relic_mcp_url


class ConfigError(ValueError):
    """Raised when .env is missing a required value."""


def validate(env: str, values: dict[str, str]) -> DebugConfig:
    """Validate the mapping for the chosen env. Raises ConfigError."""
    env = env.lower()
    if env not in ENVS:
        raise ConfigError(
            f"Unknown environment {env!r}. Use one of: {', '.join(ENVS)}."
        )
    suffix = env.upper()
    missing: list[str] = [v for v in ALWAYS_REQUIRED if not values.get(v)]
    for template in ENV_AWS_VARS:
        name = template.format(env=suffix)
        if not values.get(name):
            missing.append(name)
    if missing:
        raise ConfigError(
            "Missing required .env value(s): " + ", ".join(missing)
            + ". Fill them in .env (see .env.example)."
        )
    try:
        window = int(values.get("DEBUG_DEFAULT_TIME_WINDOW_MINUTES", "60"))
    except ValueError:
        raise ConfigError(
            "DEBUG_DEFAULT_TIME_WINDOW_MINUTES must be a whole number of minutes."
        )
    if window <= 0:
        raise ConfigError("DEBUG_DEFAULT_TIME_WINDOW_MINUTES must be > 0.")
    region = values.get("NEW_RELIC_REGION", "us").lower()
    if region not in ("us", "eu", "jp"):
        raise ConfigError("NEW_RELIC_REGION must be one of: us, eu, jp.")
    return DebugConfig(
        env=env,
        aws_profile=values[f"AWS_PROFILE_{suffix}"],
        aws_region=values[f"AWS_REGION_{suffix}"],
        aws_role_arn=values.get(f"AWS_ROLE_ARN_{suffix}") or None,
        jira_url=values["JIRA_URL"],
        databricks_workspace_host=values["DATABRICKS_WORKSPACE_HOST"],
        databricks_warehouse_id=values["DATABRICKS_WAREHOUSE_ID"],
        new_relic_account_id=values["NEW_RELIC_ACCOUNT_ID"],
        new_relic_region=region,
        new_relic_mcp_url=values.get(
            "NEW_RELIC_MCP_URL", "https://mcp.newrelic.com/mcp/"
        ),
        database_url=values["DATABASE_URL"],
        time_window_minutes=window,
    )
