"""Tests for the FastMCP server (src/mcp_server.py).

All live calls are mocked (httpx / psycopg / boto3), so these run with no
network and no credentials. One test drives a tool through the real MCP
protocol via fastmcp.Client to prove the tools actually execute as MCP.
"""

import asyncio
import json
from unittest import mock

import pytest

from src import mcp_server
from src.mcp_server import (
    assert_read_only_sql,
    check_database,
    get_ecs_logs,
    get_jira_issue,
    get_lambda_logs,
    get_new_relic_logs,
    mcp,
    run_databricks_sql,
)


def _mock_response(payload, status=200):
    resp = mock.Mock()
    resp.status_code = status
    resp.text = json.dumps(payload)
    resp.json.return_value = payload
    return resp


# ── Read-only SQL guard ──────────────────────────────────────────────

@pytest.mark.parametrize("sql", [
    "SELECT id FROM t LIMIT 1",
    "select id from t",
    "SHOW TABLES",
    "DESCRIBE my_table",
    "EXPLAIN SELECT 1",
    "WITH x AS (SELECT 1) SELECT * FROM x",
    "SELECT 1;  ",
])
def test_read_only_sql_allows_reads(sql):
    assert assert_read_only_sql(sql)


@pytest.mark.parametrize("sql, why", [
    ("INSERT INTO t VALUES (1)", "insert"),
    ("UPDATE t SET a = 1", "update"),
    ("DELETE FROM t", "delete"),
    ("DROP TABLE t", "drop"),
    ("SELECT 1; DROP TABLE t", "two statements"),
    ("", "empty"),
    ("SELECT * FROM t WHERE x IN (SELECT 1); SELECT 2", "two statements"),
    ("WITH x AS (SELECT 1) DELETE FROM t", "write inside WITH"),
])
def test_read_only_sql_rejects_writes(sql, why):
    with pytest.raises(ValueError):
        assert_read_only_sql(sql)


# ── Databricks ───────────────────────────────────────────────────────

def _databricks_payload(state="SUCCEEDED"):
    return {
        "statement_id": "stmt-1",
        "status": {"state": state},
        "result": {
            "manifest": {"schema": {"columns": [{"name": "n"}]}},
            "data_array": [[3]],
        },
    }


def test_run_databricks_sql_success(monkeypatch):
    monkeypatch.setenv("DATABRICKS_WORKSPACE_HOST", "host")
    monkeypatch.setenv("DATABRICKS_TOKEN", "tok")
    monkeypatch.setenv("DATABRICKS_WAREHOUSE_ID", "wh")
    client = mock.Mock()
    client.post.return_value = _mock_response(_databricks_payload())
    ctx = mock.MagicMock()
    ctx.__enter__.return_value = client
    ctx.__exit__.return_value = False
    with mock.patch("src.mcp_server.httpx.Client", return_value=ctx):
        out = run_databricks_sql("SELECT COUNT(*) AS n FROM t")
    assert out["state"] == "SUCCEEDED"
    assert out["rows"] == [{"n": 3}]
    assert out["statement_id"] == "stmt-1"
    sent = client.post.call_args.kwargs["json"]
    assert sent["warehouse_id"] == "wh"
    assert "COUNT(*)" in sent["statement"]


def test_run_databricks_sql_polls(monkeypatch):
    monkeypatch.setenv("DATABRICKS_WORKSPACE_HOST", "host")
    monkeypatch.setenv("DATABRICKS_TOKEN", "tok")
    monkeypatch.setenv("DATABRICKS_WAREHOUSE_ID", "wh")
    client = mock.Mock()
    client.post.return_value = _mock_response(_databricks_payload("PENDING"))
    client.get.return_value = _mock_response(_databricks_payload("SUCCEEDED"))
    ctx = mock.MagicMock()
    ctx.__enter__.return_value = client
    ctx.__exit__.return_value = False
    with mock.patch("src.mcp_server.httpx.Client", return_value=ctx), \
            mock.patch("time.sleep"):
        out = run_databricks_sql("SELECT 1")
    assert out["state"] == "SUCCEEDED"
    assert client.get.called


def test_run_databricks_sql_rejects_write(monkeypatch):
    with pytest.raises(ValueError, match="read-only"):
        run_databricks_sql("DELETE FROM t")


def test_run_databricks_sql_missing_env(monkeypatch):
    monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
    monkeypatch.delenv("DATABRICKS_WORKSPACE_HOST", raising=False)
    with pytest.raises(ValueError, match="DATABRICKS_"):
        run_databricks_sql("SELECT 1")


# ── Postgres ─────────────────────────────────────────────────────────

def test_check_database(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:5432/d")
    cursor = mock.Mock()
    cursor.description = [("id",), ("status",)]
    cursor.fetchall.return_value = [(1, "PENDING")]
    ctx = mock.MagicMock()
    ctx.__enter__.return_value = cursor
    ctx.__exit__.return_value = False
    conn = mock.Mock()
    conn.cursor.return_value = ctx
    with mock.patch("src.mcp_server.psycopg.connect", return_value=conn) as connect:
        out = check_database("SELECT id, status FROM orders LIMIT 5")
    assert out["rows"] == [{"id": 1, "status": "PENDING"}]
    assert "read_only" in connect.call_args.kwargs["options"]


def test_check_database_rejects_write(monkeypatch):
    with pytest.raises(ValueError, match="read-only"):
        check_database("UPDATE orders SET status = 'X'")


# ── CloudWatch (ECS / Lambda) ────────────────────────────────────────

def _logs_client():
    logs = mock.Mock()
    logs.start_query.return_value = {"queryId": "q1"}
    logs.get_query_results.return_value = {
        "status": "Complete",
        "results": [[
            {"field": "@timestamp", "value": "2026-12-18T00:00:00Z"},
            {"field": "@message", "value": "ERROR boom"},
        ]],
    }
    return logs


def _ecs_client():
    ecs = mock.Mock()
    ecs.describe_services.return_value = {
        "services": [{"taskDefinition": "arn:aws:ecs:ap-southeast-2:1:task-definition/x:1"}]
    }
    ecs.describe_task_definition.return_value = {
        "taskDefinition": {"containerDefinitions": [
            {"logConfiguration": {"options": {"awslogs-group": "/ecs/my-service"}}}
        ]}
    }
    return ecs


def test_get_ecs_logs_confirms_group_from_task_definition(monkeypatch):
    monkeypatch.setenv("AWS_PROFILE", "prod-prof")
    monkeypatch.setenv("AWS_REGION", "ap-southeast-2")
    session = mock.Mock()
    session.client.side_effect = lambda name: (
        _ecs_client() if name == "ecs" else _logs_client()
    )
    with mock.patch("src.mcp_server.boto3.Session", return_value=session), \
            mock.patch("time.sleep"):
        out = get_ecs_logs("my-cluster", "my-service", minutes=60)
    assert out["log_groups"] == ["/ecs/my-service"]
    assert out["log_groups_confirmed"] is True
    assert out["events"][0]["@message"] == "ERROR boom"
    assert out["event_count"] == 1


def test_get_ecs_logs_missing_service(monkeypatch):
    session = mock.Mock()
    ecs = mock.Mock()
    ecs.describe_services.return_value = {"services": []}
    session.client.side_effect = lambda name: ecs if name == "ecs" else mock.Mock()
    with mock.patch("src.mcp_server.boto3.Session", return_value=session):
        with pytest.raises(ValueError, match="not found"):
            get_ecs_logs("c", "nope")


def test_get_lambda_logs(monkeypatch):
    session = mock.Mock()
    session.client.return_value = _logs_client()
    with mock.patch("src.mcp_server.boto3.Session", return_value=session), \
            mock.patch("time.sleep"):
        out = get_lambda_logs("my-function", minutes=30)
    assert out["log_groups"] == ["/aws/lambda/my-function"]
    assert out["log_groups_confirmed"] is True
    assert out["target"] == "lambda function my-function"


# ── New Relic ────────────────────────────────────────────────────────

def test_get_new_relic_logs(monkeypatch):
    monkeypatch.setenv("NEW_RELIC_API_KEY", "NRAK-x")
    monkeypatch.setenv("NEW_RELIC_ACCOUNT_ID", "123")
    payload = {"data": {"actor": {"account": {"nrql": {"results": [{"count": 5}]}}}}}
    client = mock.Mock()
    client.post.return_value = _mock_response(payload)
    ctx = mock.MagicMock()
    ctx.__enter__.return_value = client
    ctx.__exit__.return_value = False
    with mock.patch("src.mcp_server.httpx.Client", return_value=ctx):
        out = get_new_relic_logs(
            "SELECT count(*) FROM TransactionError SINCE 1 hour ago"
        )
    assert out["results"] == [{"count": 5}]
    assert out["account_id"] == "123"
    sent = client.post.call_args.kwargs["json"]
    assert sent["variables"]["accountId"] == 123
    assert "Api-Key" in client.post.call_args.kwargs["headers"]


def test_get_new_relic_logs_bad_account(monkeypatch):
    monkeypatch.setenv("NEW_RELIC_API_KEY", "NRAK-x")
    monkeypatch.setenv("NEW_RELIC_ACCOUNT_ID", "not-a-number")
    with pytest.raises(ValueError, match="must be a number"):
        get_new_relic_logs("SELECT 1 FROM Log")


# ── Jira ─────────────────────────────────────────────────────────────

def test_get_jira_issue(monkeypatch):
    monkeypatch.setenv("JIRA_URL", "https://x.atlassian.net")
    monkeypatch.setenv("JIRA_USERNAME", "a@b.c")
    monkeypatch.setenv("JIRA_API_TOKEN", "tok")
    issue = {
        "key": "ABC-123",
        "fields": {
            "summary": "Checkout fails",
            "status": {"name": "Open"},
            "priority": {"name": "High"},
            "issuetype": {"name": "Bug"},
            "created": "2026-12-18T01:00:00Z",
            "description": {"type": "doc", "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": "It breaks."}]}
            ]},
        },
    }
    comments = {"comments": [
        {"author": {"displayName": "Sam"}, "created": "2026-12-18T02:00:00Z",
         "body": {"type": "doc", "content": [
             {"type": "paragraph", "content": [{"type": "text", "text": "Same here."}]}
         ]}}
    ]}
    client = mock.Mock()
    client.get.side_effect = [_mock_response(issue), _mock_response(comments)]
    ctx = mock.MagicMock()
    ctx.__enter__.return_value = client
    ctx.__exit__.return_value = False
    with mock.patch("src.mcp_server.httpx.Client", return_value=ctx):
        out = get_jira_issue("abc-123")
    assert out["key"] == "ABC-123"
    assert out["summary"] == "Checkout fails"
    assert out["description"] == "It breaks."
    assert out["comments"][0]["author"] == "Sam"
    assert out["comments"][0]["body"] == "Same here."


# ── Through the real MCP protocol ────────────────────────────────────

def test_tool_executes_through_mcp_protocol(monkeypatch):
    """Call get_jira_issue via fastmcp.Client (in-memory MCP transport)."""
    monkeypatch.setenv("JIRA_URL", "https://x.atlassian.net")
    monkeypatch.setenv("JIRA_USERNAME", "a@b.c")
    monkeypatch.setenv("JIRA_API_TOKEN", "tok")
    issue = {
        "key": "ABC-9",
        "fields": {
            "summary": "Slow query",
            "status": {"name": "Open"},
            "priority": {"name": "Medium"},
            "issuetype": {"name": "Bug"},
            "created": "2026-12-18T01:00:00Z",
            "description": None,
        },
    }
    client = mock.Mock()
    client.get.side_effect = [_mock_response(issue), _mock_response({"comments": []})]
    ctx = mock.MagicMock()
    ctx.__enter__.return_value = client
    ctx.__exit__.return_value = False

    async def _call():
        from fastmcp import Client

        async with Client(mcp) as mcp_client:
            return await mcp_client.call_tool(
                "get_jira_issue", {"issue_key": "ABC-9"}
            )

    with mock.patch("src.mcp_server.httpx.Client", return_value=ctx):
        result = asyncio.run(_call())
    data = getattr(result, "data", None)
    if data is None:
        data = json.loads(result.content[0].text)
    assert data["key"] == "ABC-9"
    assert data["summary"] == "Slow query"


def test_server_registers_six_tools():
    async def _list():
        from fastmcp import Client

        async with Client(mcp) as mcp_client:
            return await mcp_client.list_tools()

    tools = asyncio.run(_list())
    names = {t.name for t in tools}
    assert names == {
        "get_jira_issue",
        "run_databricks_sql",
        "check_database",
        "get_ecs_logs",
        "get_lambda_logs",
        "get_new_relic_logs",
    }
