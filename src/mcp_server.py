"""FastMCP server: debug-tools.

The one local MCP server that EXECUTES the platform's checks. The hosted and
community servers in the MCP configs (jira, databricks-sql, newrelic,
cloudwatch, postgres) are alternatives; this server implements the same
checks in one place with plain Python, so any MCP client (Claude Code,
Codex CLI, OpenCode) can run the debug flow from a single stdio server.

Run from the repo root (the MCP configs already do this):
  python -m src.mcp_server          # stdio transport
  fastmcp run src/mcp_server.py     # same, via the FastMCP CLI

All values come from the environment (.env is loaded at startup when run
from the repo root). Read-only by default, everywhere:
- SQL is allowlisted to read statements (SELECT / SHOW / DESCRIBE /
  EXPLAIN / WITH). Anything else is refused before it runs.
- Postgres runs inside a READ ONLY transaction.
- AWS calls are describe/get/list plus CloudWatch Logs Insights only.
No tool writes anything, anywhere. A tool that needs a missing .env value
names the exact variable instead of guessing.
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta, timezone

import boto3
import httpx
import psycopg
from fastmcp import FastMCP

from src.config import load_env
from src.targets import ecs_log_group_candidates, lambda_log_group

mcp = FastMCP("debug-tools")

MAX_ROWS = 200
READ_ONLY_FIRST_WORDS = {"SELECT", "SHOW", "DESCRIBE", "EXPLAIN", "WITH"}
WRITE_KEYWORDS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE",
    "GRANT", "REVOKE", "MERGE", "CALL", "COPY", "VACUUM", "TRUNCATE",
}


def _require_env(name: str) -> str:
    """Return the env value or raise naming the exact missing variable."""
    value = os.environ.get(name)
    if not value:
        raise ValueError(
            f"Missing required .env value: {name}. "
            "Fill it in .env (see .env.example)."
        )
    return value


def assert_read_only_sql(query: str) -> str:
    """Validate a SQL statement is a single read-only statement.

    Returns the cleaned statement. Raises ValueError otherwise.
    """
    q = query.strip()
    if not q:
        raise ValueError("Empty SQL query.")
    body = q[:-1].strip() if q.endswith(";") else q
    if ";" in body:
        raise ValueError("Run one statement at a time.")
    first_line = re.sub(r"^--[^\n]*\n", "", body).strip()
    first = re.split(r"\s+", first_line.lstrip("("), maxsplit=1)[0].upper()
    if first not in READ_ONLY_FIRST_WORDS:
        raise ValueError(
            "Only read-only SQL is allowed (SELECT / SHOW / DESCRIBE / "
            f"EXPLAIN). Got: {first}."
        )
    for keyword in WRITE_KEYWORDS:
        if re.search(rf"\b{keyword}\b", body, re.IGNORECASE):
            raise ValueError(
                f"Write keyword {keyword} is not allowed in read-only SQL."
            )
    return body


def _raise_for_status(resp: httpx.Response, label: str) -> None:
    if resp.status_code >= 400:
        raise ValueError(
            f"{label} API error {resp.status_code}: {resp.text[:300]}"
        )


def _adf_text(node: object) -> str:
    """Flatten Jira ADF (rich text) into plain text."""
    if isinstance(node, dict):
        if node.get("type") == "text":
            return str(node.get("text", ""))
        return "\n".join(_adf_text(c) for c in node.get("content", []))
    if isinstance(node, list):
        return "\n".join(_adf_text(c) for c in node)
    return ""


@mcp.tool
def get_jira_issue(issue_key: str) -> dict:
    """Fetch a Jira issue (summary, status, priority, description, comments).

    Uses the Jira REST API with JIRA_URL / JIRA_USERNAME / JIRA_API_TOKEN
    from .env. Read-only: never transitions the issue or posts a comment.
    """
    base = _require_env("JIRA_URL").rstrip("/")
    user = _require_env("JIRA_USERNAME")
    token = _require_env("JIRA_API_TOKEN")
    key = issue_key.strip().upper()
    with httpx.Client(timeout=30.0) as client:
        resp = client.get(f"{base}/rest/api/3/issue/{key}", auth=(user, token))
        _raise_for_status(resp, "Jira")
        fields = resp.json().get("fields", {})
        comments: list[dict] = []
        resp = client.get(
            f"{base}/rest/api/3/issue/{key}/comment",
            auth=(user, token),
            params={"maxResults": 10},
        )
        if resp.status_code == 200:
            for comment in resp.json().get("comments", []):
                comments.append({
                    "author": (comment.get("author") or {}).get("displayName"),
                    "created": comment.get("created"),
                    "body": _adf_text(comment.get("body"))[:2000],
                })
    status = fields.get("status") or {}
    priority = fields.get("priority") or {}
    issue_type = fields.get("issuetype") or {}
    return {
        "source": "jira",
        "key": key,
        "summary": fields.get("summary"),
        "status": status.get("name"),
        "priority": priority.get("name"),
        "issue_type": issue_type.get("name"),
        "created": fields.get("created"),
        "description": _adf_text(fields.get("description"))[:4000],
        "comments": comments,
    }


@mcp.tool
def run_databricks_sql(
    query: str,
    warehouse_id: str | None = None,
    timeout_seconds: int = 60,
) -> dict:
    """Run a read-only SQL statement on a Databricks SQL warehouse.

    Uses the Statement Execution API with DATABRICKS_WORKSPACE_HOST /
    DATABRICKS_TOKEN / DATABRICKS_WAREHOUSE_ID from .env. The statement is
    polled until SUCCEEDED or FAILED. Only SELECT / SHOW / DESCRIBE /
    EXPLAIN run; anything else is refused before it is sent.
    """
    statement = assert_read_only_sql(query)
    host = _require_env("DATABRICKS_WORKSPACE_HOST")
    token = _require_env("DATABRICKS_TOKEN")
    warehouse = (
        warehouse_id
        or os.environ.get("DATABRICKS_WAREHOUSE_ID")
        or _require_env("DATABRICKS_WAREHOUSE_ID")
    )
    url = f"https://{host}/api/2.0/sql/statements"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    deadline = time.monotonic() + max(timeout_seconds, 5)
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            url,
            headers=headers,
            json={
                "statement": statement,
                "warehouse_id": warehouse,
                "wait_timeout": "50s",
            },
        )
        _raise_for_status(resp, "Databricks")
        data = resp.json()
        statement_id = data["statement_id"]
        while data.get("status", {}).get("state") in ("PENDING", "RUNNING"):
            if time.monotonic() > deadline:
                raise ValueError(
                    f"Databricks statement {statement_id} still running "
                    f"after {timeout_seconds}s. Narrow the query and retry."
                )
            time.sleep(2)
            resp = client.get(f"{url}/{statement_id}", headers=headers)
            _raise_for_status(resp, "Databricks")
            data = resp.json()
        state = data.get("status", {}).get("state")
        if state != "SUCCEEDED":
            message = (data.get("status") or {}).get("error", {}).get("message", state)
            raise ValueError(f"Databricks statement failed ({state}): {message}")
        result = data.get("result") or {}
        columns = [
            c["name"]
            for c in (result.get("manifest") or {})
            .get("schema", {})
            .get("columns", [])
        ]
        rows = [dict(zip(columns, row)) for row in result.get("data_array", [])]
        truncated = len(rows) > MAX_ROWS
        rows = rows[:MAX_ROWS]
        return {
            "source": "databricks-sql",
            "statement_id": statement_id,
            "state": state,
            "query": statement,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated_to_200": truncated,
        }


@mcp.tool
def check_database(query: str) -> dict:
    """Run a read-only SQL query against the supporting Postgres database.

    Uses DATABASE_URL from .env (a read-only role only) and wraps the query
    in a READ ONLY transaction, so INSERT / UPDATE / DELETE fail even if
    they somehow pass the keyword check.
    """
    statement = assert_read_only_sql(query)
    dsn = _require_env("DATABASE_URL")
    conn = psycopg.connect(
        dsn, options="-c default_transaction_read_only=on", connect_timeout=10
    )
    try:
        with conn.cursor() as cur:
            cur.execute(statement)
            columns = [d[0] for d in (cur.description or [])]
            rows = [dict(zip(columns, row)) for row in cur.fetchall()]
    finally:
        conn.close()
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    return {
        "source": "postgres",
        "query": statement,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "truncated_to_200": truncated,
    }


def _aws_session() -> boto3.Session:
    """Session-first: uses AWS_PROFILE / AWS_REGION from the environment.

    The engineer runs `aws sso login --profile <x>` themselves; this server
    never logs in, it only uses the session that already exists.
    """
    return boto3.Session(
        profile_name=os.environ.get("AWS_PROFILE") or None,
        region_name=os.environ.get("AWS_REGION") or None,
    )


def _insights_query(filter_pattern: str) -> str:
    if filter_pattern:
        return (
            "fields @timestamp, @message "
            f"| filter @message like /{filter_pattern}/ "
            f"| sort @timestamp desc | limit {MAX_ROWS}"
        )
    return (
        "fields @timestamp, @message "
        f"| sort @timestamp desc | limit {MAX_ROWS}"
    )


def _run_insights(logs_client, log_groups: list[str], minutes: int,
                  filter_pattern: str) -> list[dict]:
    """Run a CloudWatch Logs Insights query and poll it to completion."""
    end = datetime.now(timezone.utc)
    start = end - timedelta(minutes=minutes)
    query = logs_client.start_query(
        logGroupNames=log_groups,
        startTime=int(start.timestamp()),
        endTime=int(end.timestamp()),
        queryString=_insights_query(filter_pattern),
    )
    query_id = query["queryId"]
    deadline = time.monotonic() + 60
    while True:
        res = logs_client.get_query_results(queryId=query_id)
        if res["status"] in ("Complete", "Failed", "Cancelled", "Timeout"):
            if res["status"] != "Complete":
                raise ValueError(
                    f"CloudWatch Logs Insights query {res['status']}."
                )
            return [
                {f["field"]: f["value"] for f in row}
                for row in res.get("results", [])
            ]
        if time.monotonic() > deadline:
            logs_client.stop_query(queryId=query_id)
            raise ValueError(
                "CloudWatch Logs Insights query timed out after 60s."
            )
        time.sleep(2)


@mcp.tool
def get_ecs_logs(
    cluster: str,
    service: str,
    minutes: int = 60,
    filter_pattern: str = "",
) -> dict:
    """Fetch recent logs for an ECS service from CloudWatch Logs.

    The real log group is read from the task definition's
    logConfiguration.awslogs-group (not guessed). If the task definition
    has no log group, the common /ecs/<service> naming candidates are
    returned as unconfirmed and still queried.
    """
    session = _aws_session()
    ecs = session.client("ecs")
    logs = session.client("logs")
    resp = ecs.describe_services(cluster=cluster, services=[service])
    services = resp.get("services", [])
    if not services:
        raise ValueError(f"ECS service {cluster}/{service} not found.")
    task_def_arn = services[0].get("taskDefinition") or ""
    groups: list[str] = []
    if task_def_arn:
        task_def = ecs.describe_task_definition(taskDefinition=task_def_arn)
        for container in (
            task_def.get("taskDefinition", {}).get("containerDefinitions", [])
        ):
            group = (
                (container.get("logConfiguration") or {})
                .get("options", {})
                .get("awslogs-group")
            )
            if group and group not in groups:
                groups.append(group)
    confirmed = bool(groups)
    if not groups:
        groups = ecs_log_group_candidates(cluster, service)
    events = _run_insights(logs, groups, minutes, filter_pattern)
    return {
        "source": "cloudwatch",
        "target": f"ecs service {cluster}/{service}",
        "log_groups": groups,
        "log_groups_confirmed": confirmed,
        "task_definition": task_def_arn,
        "events": events,
        "event_count": len(events),
        "window_minutes": minutes,
    }


@mcp.tool
def get_lambda_logs(
    function_name: str,
    minutes: int = 60,
    filter_pattern: str = "",
) -> dict:
    """Fetch recent logs for a Lambda function from CloudWatch Logs.

    Log group is exact: /aws/lambda/<function-name>.
    """
    logs = _aws_session().client("logs")
    group = lambda_log_group(function_name)
    events = _run_insights(logs, [group], minutes, filter_pattern)
    return {
        "source": "cloudwatch",
        "target": f"lambda function {function_name}",
        "log_groups": [group],
        "log_groups_confirmed": True,
        "events": events,
        "event_count": len(events),
        "window_minutes": minutes,
    }


@mcp.tool
def get_new_relic_logs(nrql: str, account_id: str | None = None) -> dict:
    """Run an NRQL query against New Relic (NerdGraph) and return rows.

    Uses NEW_RELIC_API_KEY (User API key, NRAK-) and NEW_RELIC_ACCOUNT_ID
    from .env. Read-only: NRQL only reads telemetry.
    """
    key = _require_env("NEW_RELIC_API_KEY")
    account = account_id or _require_env("NEW_RELIC_ACCOUNT_ID")
    try:
        account_int = int(account)
    except ValueError:
        raise ValueError(
            f"NEW_RELIC_ACCOUNT_ID must be a number, got: {account!r}."
        )
    payload = {
        "query": (
            "query($accountId: Int!, $nrql: Nrql!) { actor { "
            "account(id: $accountId) { nrql(query: $nrql) { results } } } }"
        ),
        "variables": {"accountId": account_int, "nrql": nrql},
    }
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            "https://api.newrelic.com/graphql",
            headers={"Api-Key": key, "Content-Type": "application/json"},
            json=payload,
        )
        _raise_for_status(resp, "New Relic NerdGraph")
        data = resp.json()
    if data.get("errors"):
        raise ValueError(
            f"New Relic NRQL failed: {data['errors'][0].get('message')}"
        )
    results = data["data"]["actor"]["account"]["nrql"].get("results", [])
    return {
        "source": "newrelic",
        "nrql": nrql,
        "account_id": account,
        "results": results[:MAX_ROWS],
        "result_count": len(results),
    }


def main() -> None:
    """Load .env from the repo root, then serve MCP over stdio."""
    load_env()
    mcp.run()


if __name__ == "__main__":
    main()
