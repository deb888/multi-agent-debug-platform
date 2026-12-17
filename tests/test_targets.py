"""Tests for src/targets.py — pure parsing, no AWS calls."""

import pytest

from src.targets import (TargetError, ecs_log_group_candidates,
                         lambda_log_group, parse_target, resolve_commands)

ECS_ARN = ("arn:aws:ecs:ap-southeast-2:123456789012:service/my-cluster/my-service")
LAMBDA_ARN = "arn:aws:lambda:ap-southeast-2:123456789012:function:my-function"


def test_ecs_arn():
    t = parse_target(ECS_ARN)
    assert (t.kind, t.cluster, t.service, t.arn) == (
        "ecs", "my-cluster", "my-service", ECS_ARN)


def test_lambda_arn():
    t = parse_target(LAMBDA_ARN)
    assert (t.kind, t.function_name, t.arn) == ("lambda", "my-function", LAMBDA_ARN)


def test_cluster_service_pair():
    t = parse_target("my-cluster/my-service")
    assert (t.kind, t.cluster, t.service) == ("ecs", "my-cluster", "my-service")


def test_bare_ecs_name_needs_cluster():
    t = parse_target("my-service", cluster="my-cluster")
    assert (t.kind, t.cluster, t.service) == ("ecs", "my-cluster", "my-service")


def test_plain_name_defaults_to_lambda():
    t = parse_target("my-function")
    assert (t.kind, t.function_name) == ("lambda", "my-function")


def test_bad_inputs():
    with pytest.raises(TargetError):
        parse_target("")
    with pytest.raises(TargetError):
        parse_target("cluster/")
    with pytest.raises(TargetError):
        parse_target("/service")


def test_lambda_log_group_is_exact():
    assert lambda_log_group("my-function") == "/aws/lambda/my-function"


def test_ecs_log_group_candidates():
    groups = ecs_log_group_candidates("my-cluster", "my-service")
    assert "/ecs/my-service" in groups
    assert all(g.startswith("/") for g in groups)


def test_resolve_commands_are_read_only_and_scoped():
    t = parse_target(ECS_ARN)
    cmds = resolve_commands(t, "prod-prof", "ap-southeast-2")
    assert cmds
    assert all("--profile prod-prof" in c for c in cmds)
    assert all("--region ap-southeast-2" in c for c in cmds)
    assert all(any(v in c for v in ("describe-", "list-", "get-")) for c in cmds)
    assert not any(w in " ".join(cmds) for w in ("delete", "update", "create", "put-"))
