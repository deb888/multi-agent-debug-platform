# Architecture

## What this is

A multi-agent debugging platform for support engineers. One command turns a
Jira ticket + a service name into an evidence-first debug report: what the
ticket claims, what the data says, what the logs say, which code line
failed, and what to fix — with a draft Jira comment a human approves.

It is client-generic: the same MCP servers and the same agent instructions
work in Claude Code, Codex CLI, and OpenCode. Only the config file differs
(`.mcp.json`, `.codex/config.toml`, `opencode.json`).

## The six agents

```
engineer: --jira ABC-123 --service <ecs|lambda> --env prod --window 60
        │
        ▼
  ┌─────────────┐
  │ coordinator │  AGENTS.md — builds the session bundle, fans out,
  │             │  synthesises, hands back the report.
  └──────┬──────┘
         │  parallel
    ┌────┼───────────────────────┬───────────────────┐
    ▼    ▼                       ▼                   ▼
 jira-  databricks-         database-            logs
 intake sql                  check             (New Relic
 (jira) (databricks-sql)     (postgres)         + CloudWatch
                                                + aws CLI)
    │    │                       │                   │
    └────┼───────────────────────┴───────────────────┘
         ▼
   code-flow (reads the repo, maps log lines to code lines)
         │
         ▼
   resolution (synthesises, renders reports/<key>.md)
```

Why six, not one: each agent holds one system's context and one toolset.
The logs agent never sees the database password; the SQL agent never sees
AWS. A single agent with all tools would mix credentials and produce
longer, less checkable answers. Parallel fan-out is also the speed win:
the five evidence agents run at once instead of in sequence.

## Session bundle

`python -m src.cli debug` writes `sessions/<jira-key>.json`: Jira key, env,
AWS profile/region/role, resolved target (ECS cluster/service or Lambda
function), log groups, Databricks warehouse, UTC time window, and the
read-only `aws` CLI commands that pin down the exact log groups. It
contains no secrets. Every agent reads the bundle, so nothing is
re-interpreted from chat.

## Multi landing-zone AWS

Enterprise AWS here means several accounts (one per landing zone /
environment), reached by SSO profiles, not by long-lived keys.

- `.env` holds one SSO profile, region, and optional cross-account role per
  env: `AWS_PROFILE_DEV/STAGING/PROD`, `AWS_REGION_*`, `AWS_ROLE_ARN_*`.
- The CLI validates only the chosen env's variables, so a missing prod
  profile never blocks a dev debug session.
- Auth is session-first: the engineer runs
  `aws sso login --profile <env-profile>` before starting. The agent never
  logs in. `python -m src.cli validate` checks each env's profile with a
  read-only `aws sts get-caller-identity`.
- Cross-account: if `AWS_ROLE_ARN_<ENV>` is set, the agent assumes that
  role in the target account (the role's trust policy must allow the SSO
  identity). If it is blank, the SSO profile is used directly.
- The CloudWatch MCP server inherits the client's AWS session, so the
  engineer exports `AWS_PROFILE=<env-profile>` before launching the agent
  client. The `aws` CLI calls in the logs agent always pass `--profile`
  and `--region` explicitly from the bundle, so they never depend on shell
  state.
- Least privilege: the IAM policies in `docs/iam-policies/` are read-only
  (`logs:Describe*`/`logs:Get*`, `ecs:Describe*`, `lambda:GetFunction`,
  `sts:AssumeRole` for the debug role only). Attach them to the SSO
  permission set or the cross-account role. Nothing in this platform needs
  write access to AWS.

## Evidence rules

- Every claim in the final report names its source: agent + tool + location
  (log group, table, file:line, Jira field).
- A claim without a source is deleted, not softened.
- Contradictions between agents are reported, not resolved silently.
- Confidence is computed, not felt: high = logs + data + code agree;
  medium = two agree; low = one source, and the report names the check
  that would settle it.

## Safety

- Read-only by default everywhere: Databricks `disallow_writes=true`,
  Postgres read-only transaction + SELECT-only role + `statement_timeout`,
  CloudWatch/New Relic read APIs, `aws` CLI describe/get/list only.
- No `awslabs.aws-api-mcp-server`: its own docs warn it executes AWS CLI
  commands as instructed by the AI and is vulnerable to prompt injection,
  and say not to connect it to untrusted data sources. ECS status goes
  through the plain `aws` CLI with an explicit allowlist in `agents/logs.md`.
- No writes without human approval: no Jira posts or transitions, no SQL
  writes, no AWS mutations. The resolution agent drafts; a human posts.
- Secrets only from `.env`. `.env` is gitignored. No secret is ever printed
  by the CLI, written to a session bundle, or pasted into a report.
- Time-boxed queries: Databricks has a 90-second SQL timeout; the Postgres
  role has `statement_timeout`; Logs Insights queries are bounded by the
  session window. A slow query fails fast instead of running up a bill.

## What is NOT verified live

No live Jira, Databricks, New Relic, or AWS account was available where
this was built. The MCP server names, URLs, tools, and config formats were
verified against public documentation on 2026-12-18 (see README sources),
and every unit test passes with mocked subprocess calls and no network.
Before first production use: run `scripts/setup.sh`, fill in `.env`, run
`python -m src.cli validate`, then debug one known ticket end to end and
compare the report against a manual investigation.
