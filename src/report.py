"""Render the final debug report from the template.

The template uses {{PLACEHOLDER}} tokens. Every token must be supplied;
a missing token is a bug, not something to silently leave in the report.
"""

from __future__ import annotations

import re
from pathlib import Path

TOKEN_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "templates" / "debug-report.md"


def render_report(values: dict[str, str], template_path: Path | None = None) -> str:
    """Substitute all {{TOKEN}} placeholders. Raises KeyError on a missing one."""
    template = (template_path or TEMPLATE_PATH).read_text(encoding="utf-8")
    missing = {m.group(1) for m in TOKEN_RE.finditer(template)} - set(values)
    if missing:
        raise KeyError(f"Report template needs value(s) for: {', '.join(sorted(missing))}")
    return TOKEN_RE.sub(lambda m: values[m.group(1)], template)


def write_report(jira_key: str, text: str, out_dir: Path | None = None) -> Path:
    """Write reports/<jira-key>.md and return its path."""
    out = out_dir or Path(__file__).resolve().parent.parent / "reports"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{jira_key}.md"
    path.write_text(text, encoding="utf-8")
    return path
