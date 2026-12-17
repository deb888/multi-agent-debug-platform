# Debug report — {{JIRA_KEY}}

| Field | Value |
|---|---|
| Jira | {{JIRA_KEY}} — {{JIRA_URL}} |
| Environment | {{ENV}} (AWS profile `{{AWS_PROFILE}}`, region `{{AWS_REGION}}`) |
| Target | {{TARGET_KIND}} — {{TARGET_DISPLAY}} |
| Time window | {{WINDOW_MINUTES}} min, {{WINDOW_START_UTC}} → {{WINDOW_END_UTC}} |
| Generated | {{GENERATED_UTC}} |

## 1. What the ticket says

{{TICKET_SUMMARY}}

Test points from the ticket, each checked:

| # | Point from ticket | Verdict | Evidence |
|---|---|---|---|
| 1 | {{POINT_1}} | {{VERDICT_1}} | {{EVIDENCE_1}} |

## 2. Timeline (UTC)

{{TIMELINE}}

## 3. Evidence

Every claim below names its source. A claim without a source is not a finding.

| Claim | Source | Link / location |
|---|---|---|
| {{CLAIM_1}} | {{SOURCE_1}} | {{LINK_1}} |

## 4. Root cause

{{ROOT_CAUSE}}

Confidence: {{CONFIDENCE}} (high / medium / low — low means "needs one more check", named below).

## 5. Fix

{{FIX}}

## 6. How to verify the fix

1. {{VERIFY_1}}
2. {{VERIFY_2}}

## 7. Open questions / next checks

{{OPEN_QUESTIONS}}

## 8. Draft Jira comment (NOT posted — needs human approval)

> {{JIRA_COMMENT_DRAFT}}
