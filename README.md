# Multi-agent debug platform

A fast, MCP-based, multi-agent debugging system for support engineers.
A bug comes from Jira; the platform tests the points in the ticket, checks
the supporting database, pulls ECS / Lambda logs from New Relic and
CloudWatch, understands the code flow, and hands the engineer an
evidence-first report with a fix — so resolution takes minutes, not hours.

Works generically with **Claude Code**, **Codex CLI**, and **OpenCode**:
the same MCP servers and the same agent instructions, only the config file
differs. Built for enterprise AWS with **multiple landing-zone accounts**
(one SSO profile per environment). **All sensitive values come from `.env`
only** — you provide the `.env`, nothing else.

> **Honest scope:** no live Jira, Databricks, New Relic, or AWS account was
> available where this was built. MCP server names, URLs, tools, and config
> formats were verified against public documentation on 2026-12-18 (sources
> below), and every unit test passes with mocked calls and no network.
> Before first production use, run `scripts/setup.sh`, fill in `.env`, run
> `python -m src.cli validate`, then debug one known ticket end to end and
> compare the report against a manual investigation.

## Architecture

```mermaid
flowchart TD
    E["Engineer\n--jira ABC-123 --service my-svc --env prod"] --> C["Coordinator (AGENTS.md)\nbuilds sessions/ABC-123.json"]
    C --> J["jira-intake\n(jira MCP)"]
    C --> D["databricks-sql\n(Databricks SQL MCP)"]
    C --> B["database-check\n(Postgres MCP)"]
    C --> L["logs\n(New Relic + CloudWatch MCPs\n+ read-only aws CLI)"]
    C --> F["code-flow\n(reads the repo)"]
    J & D & B & L & F --> R["resolution\nrenders reports/ABC-123.md"]
    R --> E
```

Six specialists, each with one system and one toolset, fanned out in
parallel. The coordinator (`AGENTS.md`) builds the session bundle, fans
out, synthesises, and hands back the report. Full design:
[`docs/architecture.md`](docs/architecture.md).

## Quickstart

```bash
git clone https://github.com/deb888/multi-agent-debug-platform.git
cd multi-agent-debug-platform

cp .env.example .env   # fill in ONLY your values; never commit .env
./scripts/setup.sh     # check-only: tools, configs, tests

# Log in yourself — the agent NEVER logs in (session-first auth)
aws sso login --profile your-prod-profile
export AWS_PROFILE=your-prod-profile

python -m src.cli validate   # .env completeness + aws sts per env (read-only)
```

### Debug a ticket

```bash
# ECS service (name, cluster/service, or ARN)
python -m src.cli debug --jira ABC-123 --service my-cluster/my-service --env prod --window 60

# Lambda function (name or ARN)
python -m src.cli debug --jira ABC-124 --service my-function --env staging

# Bare ECS service name — pass the cluster
python -m src.cli debug --jira ABC-125 --service my-service --cluster my-cluster --env dev
```

Then paste the bundle path (`sessions/ABC-123.json`) to your agent client
and say: *"Debug this ticket following AGENTS.md."* The coordinator fans
out to the six agents and returns `reports/ABC-123.md` plus a draft Jira
comment — **draft only, never auto-posted**.

## Client setup

| Client | Config file (in this repo) | How it is picked up |
|---|---|---|
| Claude Code | `.mcp.json` | Project file, loaded automatically |
| Codex CLI | `.codex/config.toml` | Project file, loaded when the project is trusted |
| OpenCode | `opencode.json` | Project file, loaded automatically |

Or add servers with the CLIs:

```bash
# Claude Code
claude mcp add jira -- uvx mcp-atlassian
claude mcp add --transport http databricks-sql https://YOUR-HOST/ai-gateway/mcp-services/system.ai.dbsql
claude mcp add --transport http newrelic https://mcp.newrelic.com/mcp/

# Codex
codex mcp add jira -- uvx mcp-atlassian
codex mcp add databricks-sql --url https://YOUR-HOST/ai-gateway/mcp-services/system.ai.dbsql
codex mcp add newrelic --url https://mcp.newrelic.com/mcp/

# OpenCode
opencode mcp add jira -- uvx mcp-atlassian
opencode mcp add newrelic --url https://mcp.newrelic.com/mcp/
```

## The MCP servers

| Server | What it does | Transport / run |
|---|---|---|
| **debug-tools** | The local FastMCP server — executes all six checks in one place (see below) | `python -m src.mcp_server` (this repo, stdio) |
| **jira** | Read tickets, search with JQL, draft comments | `uvx mcp-atlassian` (community, MIT — not official Atlassian) |
| **databricks-sql** | Run SQL on a warehouse, read-only by default | Hosted: `https://<host>/ai-gateway/mcp-services/system.ai.dbsql` — nothing to install |
| **newrelic** | NRQL, logs, error groups, entity analysis | Hosted: `https://mcp.newrelic.com/mcp/` (EU: `mcp.eu.newrelic.com`, JP: `mcp.jp.newrelic.com`) |
| **cloudwatch** | Log groups, Logs Insights, alarms, metrics | `uvx awslabs.cloudwatch-mcp-server@latest` (AWS Labs) |
| **postgres** | Read-only SQL on the supporting DB (RDS) | `npx -y @modelcontextprotocol/server-postgres <DATABASE_URL>` |

### The local FastMCP server (`src/mcp_server.py`)

`debug-tools` is the server that actually **executes** the checks — a
FastMCP Python file, not just a config entry. The agents prefer it; the
five hosted/community servers above are the fallback when it is not
running. Run it standalone to test it:

```bash
python -m src.mcp_server        # stdio transport (what the configs use)
fastmcp run src/mcp_server.py   # same, via the FastMCP CLI
```

| Tool | What it executes |
|---|---|
| `get_jira_issue` | Jira REST API: summary, status, priority, description, comments |
| `run_databricks_sql` | Databricks Statement Execution API, polled to completion; read-only SQL only |
| `check_database` | Postgres, inside a `READ ONLY` transaction |
| `get_ecs_logs` | ECS service → task definition log group → CloudWatch Logs Insights |
| `get_lambda_logs` | `/aws/lambda/<name>` → CloudWatch Logs Insights |
| `get_new_relic_logs` | NRQL via the NerdGraph GraphQL API |

All six tools read their credentials from `.env` only, return evidence
shaped JSON (source, query run, rows/events, counts), and refuse writes:
SQL is allowlisted to read statements, Postgres is read-only by
transaction, and the AWS tools only describe/get/list and run Logs
Insights queries. Tests in `tests/test_mcp_server.py` drive the tools
through the real MCP protocol with mocked APIs — no network, no creds.

Details per server, including the tools each agent may call:

- **Jira** — `jira_get_issue`, `jira_search` (JQL), `jira_transition_issue`,
  `jira_add_comment` (draft only — the agent never calls these two without
  human approval). Auth: `JIRA_URL` + `JIRA_USERNAME` + `JIRA_API_TOKEN`
  (Cloud), or `JIRA_PERSONAL_TOKEN` (Server/Data Center 8.14+).
- **Databricks SQL** — `execute_sql`, `execute_sql_read_only`,
  `poll_sql_result` (async: poll the `statement_id`). Beta: an account
  admin must enable the **Enhanced Unity Gateway** preview, otherwise calls
  return *"The MCP service is administratively suspended"*. Fallback:
  `https://<host>/api/2.0/mcp/sql` (Public Preview, needs Managed MCP
  Servers enabled). Read-only: set `disallow_writes=true` in
  `system.ai.dbsql_policy`. Warehouse via `_meta warehouse_id`. 90-second
  SQL timeout.
- **New Relic** — `execute_nrql_query`, `natural_language_to_nrql_query`
  (OAuth only), `analyze_entity_logs`, `list_recent_logs`,
  `list_entity_error_groups`, `list_available_new_relic_accounts`. Auth:
  OAuth, or a User API key (`NRAK-…`) in the `Api-Key` header. AI analysis
  tools need OAuth.
- **CloudWatch** — `describe_log_groups`, `analyze_log_group`,
  `execute_log_insights_query`, `get_logs_insight_query_results`, plus
  metrics/alarms tools. Needs AWS credentials + IAM `logs:Describe*` /
  `logs:Get*`. Runs locally on the same host as the client.
- **Postgres** — one `query` tool; every query runs inside
  `BEGIN TRANSACTION READ ONLY`. Note: `@modelcontextprotocol/server-postgres`
  is deprecated (last publish Dec 2024, archived repo) but still works; the
  recommended swap is the maintained `postgres-mcp-hardened`, which adds
  SQL validation, timeouts, and cost limits. Either way, use a dedicated
  read-only role (`SELECT` only + `statement_timeout`) — see below.

**Deliberately NOT included:** `awslabs.aws-api-mcp-server`. Its own docs
warn it executes AWS CLI commands as instructed by the AI, is vulnerable to
prompt injection, and should not be connected to untrusted data sources.
ECS status goes through the plain `aws` CLI (`describe-services`,
`describe-tasks`) with an explicit allowlist in `agents/logs.md`.

## .env — the only place secrets live

Copy `.env.example` to `.env` and fill in your values. Nothing in this repo
works without it, and nothing in this repo contains a real value.

| Group | Variables |
|---|---|
| Jira | `JIRA_URL`, `JIRA_USERNAME`, `JIRA_API_TOKEN` (or `JIRA_PERSONAL_TOKEN`) |
| Databricks | `DATABRICKS_WORKSPACE_HOST`, `DATABRICKS_WAREHOUSE_ID`, `DATABRICKS_TOKEN` |
| New Relic | `NEW_RELIC_API_KEY`, `NEW_RELIC_ACCOUNT_ID`, `NEW_RELIC_REGION` (us/eu/jp), `NEW_RELIC_MCP_URL` |
| AWS per env | `AWS_SSO_START_URL`, `AWS_SSO_REGION`, `AWS_PROFILE_DEV/STAGING/PROD`, `AWS_REGION_DEV/STAGING/PROD`, `AWS_ROLE_ARN_DEV/STAGING/PROD` (optional cross-account role), `AWS_DEFAULT_ENV` |
| Database | `DATABASE_URL` (read-only role only) |
| Defaults | `DEBUG_DEFAULT_TIME_WINDOW_MINUTES`, `DEBUG_DEFAULT_ENV` |

Read-only database role (run once, as a DBA):

```sql
CREATE ROLE debug_readonly LOGIN PASSWORD 'strong-random-password';
GRANT USAGE ON SCHEMA public TO debug_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO debug_readonly;
ALTER ROLE debug_readonly SET statement_timeout = '10s';
```

## Safety rules (enforced by the agent instructions)

1. **Read-only by default, everywhere.** Databricks `disallow_writes`,
   Postgres read-only transaction + SELECT-only role, CloudWatch/New Relic
   read APIs, `aws` CLI describe/get/list only.
2. **No writes without human approval.** No Jira posts or transitions, no
   SQL writes, no AWS mutations. Drafts only.
3. **Session-first auth.** You run `aws sso login` yourself. The agent
   never logs in, never creates keys, never prints a secret.
4. **Evidence, not vibes.** Every claim in the report names its source.
   Contradictions are reported, not resolved silently.
5. **`.env` never committed.** It is in `.gitignore`; the CLI never prints
   a secret and never writes one into a bundle or report.

## Project layout

```
.
├── AGENTS.md                  coordinator prompt (all three clients read this)
├── CLAUDE.md                  pointer to AGENTS.md (Claude Code entry point)
├── .mcp.json                  Claude Code MCP config (6 servers)
├── .codex/config.toml         Codex MCP config (same 6 servers)
├── opencode.json              OpenCode MCP config (same 6 servers)
├── .env.example               every value you must supply (placeholders only)
├── src/
│   ├── cli.py                 debug (bundle) + validate (read-only checks)
│   ├── config.py              .env loading + per-env validation
│   ├── mcp_server.py          FastMCP server: debug-tools (6 tools, executes the checks)
│   ├── targets.py             ECS ARN/name vs Lambda parsing, log groups
│   └── report.py              renders templates/debug-report.md
├── agents/                    one file per specialist (6 agents)
├── templates/debug-report.md  evidence-first report template
├── docs/
│   ├── architecture.md        orchestration, landing zones, safety
│   └── iam-policies/          read-only least-privilege IAM JSON
├── scripts/setup.sh           check-only prerequisite script
├── tests/                     pytest, no credentials, no network
├── ci/github-actions-ci.yml   CI workflow — MOVE to .github/workflows/ after cloning
└── sessions/ reports/         generated per run (gitignored)
```

## CI

The workflow lives in `ci/github-actions-ci.yml` — **not** in
`.github/workflows/`, because the GitHub integration used to push cannot
create workflow files. After cloning, move it:

```bash
mkdir -p .github/workflows
mv ci/github-actions-ci.yml .github/workflows/ci.yml
```

It runs `pytest`, `bash -n` on `setup.sh`, and JSON/TOML validation on
every push and pull request to `main`.

## Verified sources (checked 2026-12-18)

- Databricks SQL MCP server — Microsoft Learn / Databricks docs:
  `https://learn.microsoft.com/azure/databricks/agents/mcp-tools/databricks-sql`
- Databricks MCP servers compared — `https://governedgroundtruth.com/guides/databricks-mcp-servers`
- New Relic MCP server — `https://docs.newrelic.com/docs/agentic-ai/mcp/overview`
  (setup, tool reference); endpoint `https://mcp.newrelic.com/mcp/`
- CloudWatch MCP server (AWS Labs) — `https://awslabs.github.io/mcp/servers/cloudwatch-mcp-server`
- mcp-atlassian — `https://github.com/sooperset/mcp-atlassian`
- Postgres MCP server — `@modelcontextprotocol/server-postgres` (deprecated);
  hardened alternative `postgres-mcp-hardened`
- Codex MCP config — `https://developers.openai.com/codex/mcp`
  (via `~/.codex/config.toml`, `[mcp_servers.<name>]`)
- OpenCode MCP config — `https://opencode.ai/docs/mcp-servers`
  (`opencode.json`, `mcp.servers`, `{env:NAME}` substitution)

## License

MIT. The MCP servers themselves keep their own licences (mcp-atlassian MIT;
awslabs servers Apache-2.0; Databricks and New Relic servers are hosted
services governed by their terms).
