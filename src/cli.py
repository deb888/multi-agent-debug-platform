"""CLI: build a debug session bundle, or validate .env + AWS session.

Usage:
  python -m src.cli debug --jira ABC-123 --service my-cluster/my-service --env prod --window 60
  python -m src.cli debug --jira ABC-123 --service my-function            # Lambda, dev, 60 min
  python -m src.cli validate                                               # .env + aws sts check

The bundle (sessions/<jira-key>.json) is the single hand-off the agent
reads: Jira key, env, AWS profile/region/role, resolved target and log
groups, Databricks warehouse, time window. It contains NO secrets.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src import config as config_mod
from src import targets as targets_mod

ROOT = Path(__file__).resolve().parent.parent


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def build_bundle(jira_key: str, target_value: str, env: str,
                 window_minutes: int | None, cluster: str | None,
                 env_file: Path | None) -> dict:
    values = config_mod.load_env(env_file)
    cfg = config_mod.validate(env, values)
    window = window_minutes if window_minutes is not None else cfg.time_window_minutes
    target = targets_mod.parse_target(target_value, cluster=cluster)
    end = _utc_now()
    start = end - timedelta(minutes=window)
    if target.kind == "lambda":
        log_groups = [targets_mod.lambda_log_group(target.function_name or "")]
    else:
        log_groups = targets_mod.ecs_log_group_candidates(
            target.cluster or "", target.service or "")
    return {
        "jira_key": jira_key,
        "env": cfg.env,
        "aws": {
            "profile": cfg.aws_profile,
            "region": cfg.aws_region,
            "role_arn": cfg.aws_role_arn,
            "account_env": cfg.env,
        },
        "target": {
            "kind": target.kind,
            "raw": target_value,
            "cluster": target.cluster,
            "service": target.service,
            "function_name": target.function_name,
            "arn": target.arn,
        },
        "time_window": {
            "minutes": window,
            "start_utc": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end_utc": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "log_groups": log_groups,
        "log_group_candidates_note": (
            "Lambda group is exact. ECS groups are naming conventions — "
            "confirm with the resolve_commands below."
        ),
        "resolve_commands": targets_mod.resolve_commands(
            target, cfg.aws_profile, cfg.aws_region),
        "jira": {"url": cfg.jira_url, "key": jira_key},
        "databricks": {
            "workspace_host": cfg.databricks_workspace_host,
            "warehouse_id": cfg.databricks_warehouse_id,
        },
        "new_relic": {
            "account_id": cfg.new_relic_account_id,
            "region": cfg.new_relic_region,
            "mcp_url": cfg.new_relic_mcp_url,
        },
        "generated_utc": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def cmd_debug(args: argparse.Namespace) -> int:
    env_file = Path(args.env_file) if args.env_file else None
    try:
        bundle = build_bundle(
            jira_key=args.jira, target_value=args.service, env=args.env,
            window_minutes=args.window, cluster=args.cluster, env_file=env_file)
    except (config_mod.ConfigError, targets_mod.TargetError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    sessions_dir = ROOT / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    out_path = sessions_dir / f"{args.jira}.json"
    out_path.write_text(json.dumps(bundle, indent=2), encoding="utf-8")
    print(json.dumps(bundle, indent=2))
    print(f"\nBundle written to {out_path}", file=sys.stderr)
    return 0


def _check_aws_identity(profile: str, region: str) -> tuple[bool, str]:
    """Read-only: aws sts get-caller-identity. Never logs in."""
    try:
        proc = subprocess.run(
            ["aws", "sts", "get-caller-identity",
             "--profile", profile, "--region", region],
            capture_output=True, text=True, timeout=60, check=False)
    except FileNotFoundError:
        return False, "aws CLI not found on PATH."
    except subprocess.TimeoutExpired:
        return False, "aws sts timed out after 60s."
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return False, detail[0] if detail else "aws sts failed."
    try:
        identity = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return False, "aws sts returned non-JSON output."
    return True, (
        f"account {identity.get('Account')}, "
        f"arn {identity.get('Arn')}, user {identity.get('UserId')}"
    )


def cmd_validate(args: argparse.Namespace) -> int:
    env_file = Path(args.env_file) if args.env_file else None
    values = config_mod.load_env(env_file)
    ok = True
    for env in config_mod.ENVS:
        try:
            cfg = config_mod.validate(env, values)
        except config_mod.ConfigError as exc:
            print(f"[{env}] FAIL: {exc}")
            ok = False
            continue
        good, detail = _check_aws_identity(cfg.aws_profile, cfg.aws_region)
        status = "OK" if good else "FAIL"
        if not good:
            ok = False
        print(f"[{env}] {status}: profile={cfg.aws_profile} region={cfg.aws_region} — {detail}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="debug-platform",
        description="Multi-agent debug platform: session bundle + validation.")
    parser.add_argument("--env-file", default=None,
                        help="Path to .env (default: .env in the working directory)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_debug = sub.add_parser("debug", help="Build a debug session bundle")
    p_debug.add_argument("--jira", required=True, help="Jira issue key, e.g. ABC-123")
    p_debug.add_argument("--service", required=True,
                         help="ECS service name/ARN, cluster/service, or Lambda function name/ARN")
    p_debug.add_argument("--env", default=None,
                         help="dev | staging | prod (default: DEBUG_DEFAULT_ENV or dev)")
    p_debug.add_argument("--window", type=int, default=None,
                         help="Look-back window in minutes (default: DEBUG_DEFAULT_TIME_WINDOW_MINUTES)")
    p_debug.add_argument("--cluster", default=None,
                         help="ECS cluster (required with a bare ECS service name)")
    p_debug.set_defaults(func=cmd_debug)

    p_validate = sub.add_parser("validate", help="Check .env and AWS sessions (read-only)")
    p_validate.set_defaults(func=cmd_validate)

    args = parser.parse_args(argv)
    if args.command == "debug" and args.env is None:
        values = config_mod.load_env(
            Path(args.env_file) if args.env_file else None)
        args.env = values.get("DEBUG_DEFAULT_ENV", "dev")
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
