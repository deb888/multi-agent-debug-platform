#!/usr/bin/env bash
# setup.sh — check-only prerequisites for the multi-agent debug platform.
# Safe to run: it installs nothing and changes nothing. It only reports.
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1

ok=0; fail=0
say_ok()   { echo "  OK   $1"; ok=$((ok+1)); }
say_fail() { echo "  FAIL $1"; fail=$((fail+1)); }
say_info() { echo "  INFO $1"; }

echo "Multi-agent debug platform — prerequisite check"
echo "Root: $ROOT"
echo

echo "[1] Tools on PATH"
for tool in python3 uvx npx aws; do
  if command -v "$tool" >/dev/null 2>&1; then
    say_ok "$tool ($(command -v "$tool"))"
  else
    say_fail "$tool not found — install it before first use"
  fi
done
if command -v claude >/dev/null 2>&1; then say_ok "claude CLI"; else say_info "claude CLI not found (only needed for Claude Code)"; fi
if command -v codex >/dev/null 2>&1; then say_ok "codex CLI"; else say_info "codex CLI not found (only needed for Codex)"; fi
if command -v opencode >/dev/null 2>&1; then say_ok "opencode CLI"; else say_info "opencode CLI not found (only needed for OpenCode)"; fi

echo
echo "[2] Python version (3.12 required)"
pyver="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || echo "?")"
if [ "$pyver" = "3.12" ]; then say_ok "python3 $pyver"; else say_fail "python3 is $pyver, need 3.12"; fi

echo
echo "[3] Config files parse"
python3 - "$ROOT" <<'PY'
import json, sys, tomllib
from pathlib import Path
root = Path(sys.argv[1])
names = set()
for f in [".mcp.json", "opencode.json"]:
    try:
        data = json.loads((root / f).read_text())
        servers = data.get("mcpServers") or data.get("mcp", {}).get("servers", {})
        names |= set(servers)
        print(f"  OK   {f}: {len(servers)} servers")
    except Exception as e:
        print(f"  FAIL {f}: {e}")
try:
    t = tomllib.loads((root / ".codex" / "config.toml").read_text())
    names |= set(t.get("mcp_servers", {}))
    print(f"  OK   .codex/config.toml: {len(t.get('mcp_servers', {}))} servers")
except Exception as e:
    print(f"  FAIL .codex/config.toml: {e}")
expected = {"jira", "databricks-sql", "newrelic", "cloudwatch", "postgres"}
codex_names = {n.replace("_", "-") for n in names}
missing = expected - codex_names
if missing:
    print(f"  FAIL missing server(s) across configs: {sorted(missing)}")
else:
    print("  OK   all 3 configs name the same 5 servers")
PY

echo
echo "[4] .env"
if [ -f .env ]; then
  say_ok ".env exists"
else
  say_fail ".env missing — copy .env.example to .env and fill in your values"
fi
if [ -f .env.example ]; then say_ok ".env.example present"; fi

echo
echo "[5] Tests (no credentials, no network)"
PYTEST="python3 -m pytest"
[ -x .venv/bin/python ] && PYTEST=".venv/bin/python -m pytest"
if $PYTEST tests/ -q >/dev/null 2>&1; then
  say_ok "pytest passes"
else
  say_fail "pytest failed — run: $PYTEST tests/ -q"
fi

echo
echo "Summary: $ok ok, $fail fail"
if [ "$fail" -gt 0 ]; then
  echo "Next steps:"
  echo "  1. cp .env.example .env  (then fill in your values)"
  echo "  2. aws sso login --profile <your-env-profile>"
  echo "  3. python -m src.cli validate"
  echo "  4. python -m src.cli debug --jira ABC-123 --service <ecs|lambda> --env dev"
  exit 1
fi
echo "Ready. Run: python -m src.cli validate"
