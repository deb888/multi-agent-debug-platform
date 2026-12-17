"""Resolve the debug target: an ECS service or a Lambda function.

The user supplies ONE of:
- an ECS service ARN, e.g. arn:aws:ecs:ap-southeast-2:123456789012:service/my-cluster/my-service
- an ECS cluster/service pair, e.g. my-cluster/my-service
- a plain ECS service name (needs --cluster)
- a Lambda function name or ARN, e.g. my-function or
  arn:aws:lambda:ap-southeast-2:123456789012:function:my-function

Pure functions only — no AWS calls here, so this module is unit-testable
without credentials. Log-group resolution that needs live AWS data is
left to the agent via the documented aws CLI commands in the bundle.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

ECS_ARN_RE = re.compile(
    r"^arn:aws:ecs:[a-z0-9-]+:\d+:service/(?P<cluster>[^/]+)/(?P<service>.+)$"
)
LAMBDA_ARN_RE = re.compile(
    r"^arn:aws:lambda:[a-z0-9-]+:\d+:function:(?P<name>[^:]+)(?::(?P<qualifier>.+))?$"
)


@dataclass(frozen=True)
class Target:
    kind: str  # "ecs" or "lambda"
    cluster: str | None  # ECS only
    service: str | None  # ECS only
    function_name: str | None  # Lambda only
    arn: str | None  # when the user gave an ARN


class TargetError(ValueError):
    """Raised when the target string cannot be understood."""


def parse_target(value: str, cluster: str | None = None) -> Target:
    """Parse the user's target string into a Target.

    `cluster` is required when `value` is a bare ECS service name, because
    a bare name does not say which cluster it lives in.
    """
    value = value.strip()
    if not value:
        raise TargetError("Empty target. Give an ECS service name/ARN or a Lambda function name.")
    m = ECS_ARN_RE.match(value)
    if m:
        return Target(kind="ecs", cluster=m.group("cluster"),
                      service=m.group("service"), function_name=None, arn=value)
    m = LAMBDA_ARN_RE.match(value)
    if m:
        return Target(kind="lambda", cluster=None, service=None,
                      function_name=m.group("name"), arn=value)
    if "/" in value:
        # cluster/service pair
        cluster_part, _, service_part = value.partition("/")
        if not cluster_part or not service_part:
            raise TargetError(
                f"Bad ECS target {value!r}. Use cluster/service, a service ARN, "
                "or a plain service name with --cluster."
            )
        return Target(kind="ecs", cluster=cluster_part, service=service_part,
                      function_name=None, arn=None)
    if cluster:
        return Target(kind="ecs", cluster=cluster, service=value,
                      function_name=None, arn=None)
    # Plain name with no cluster: a Lambda function name.
    return Target(kind="lambda", cluster=None, service=None,
                  function_name=value, arn=None)


def lambda_log_group(function_name: str) -> str:
    """The CloudWatch log group for a Lambda function. Deterministic."""
    return f"/aws/lambda/{function_name}"


def ecs_log_group_candidates(cluster: str, service: str) -> list[str]:
    """Common log-group naming conventions for an ECS service.

    The true group lives in the task definition's logConfiguration, so
    these are candidates the agent must confirm with:
      aws ecs describe-task-definition --task-definition <arn>
    (see the session bundle's `resolve_commands`).
    """
    return [f"/ecs/{service}", f"/aws/ecs/{cluster}/{service}", f"/ecs/{cluster}/{service}"]


def resolve_commands(target: Target, profile: str, region: str) -> list[str]:
    """Read-only aws CLI commands that pin down the exact log groups."""
    base = f"--profile {profile} --region {region}"
    if target.kind == "lambda":
        return [
            f"aws lambda get-function --function-name {target.function_name} {base}",
            f"aws logs describe-log-groups --log-group-name-prefix /aws/lambda/{target.function_name} {base}",
        ]
    return [
        f"aws ecs describe-services --cluster {target.cluster} "
        f"--services {target.service} {base}",
        f"aws ecs list-tasks --cluster {target.cluster} "
        f"--service-name {target.service} {base}",
        "# then: aws ecs describe-task-definition --task-definition <taskDefinitionArn> "
        f"{base}  # read logConfiguration.awslogs-group",
    ]
