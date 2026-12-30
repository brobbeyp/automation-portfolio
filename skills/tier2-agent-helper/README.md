# Tier 2 Agent Helper

A two-stage, read-only support skill that separates ticket investigation from communication drafting.

In **Part 1 (Planner)**, the skill runs a bounded research routine across Jira, Confluence, and Microsoft Teams to identify likely root cause, impact score, priority, valid workflow transitions, installed environment versions, and maintenance windows—then builds an internal handoff brief. In **Part 2 (Drafter)**, it generates plain-text customer replies, internal notes, engineering bug reports, DevOps requests, and service requests strictly from that brief using house-style templates, without inventing facts or exposing internal details to customers.

**What this demonstrates:** Planner/Drafter separation of concerns, bounded tool-call budgets, strict read-only and PII/internal-leakage guardrails, workflow state-machine validation, and reusable structured templates across 25+ support scenarios.

This is a redacted, generalized copy of a workplace utility skill. Organization names, tenant/channel/page/field IDs, proprietary product names, client lists, maintenance schedules, and internal policies have been replaced with generic equivalents and placeholders.

[Read the skill](SKILL.md)
