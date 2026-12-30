# Release and Maintenance Checker

A read-only support utility skill that reconciles a support analyst's open Jira tickets against verified environment installations across Microsoft Teams, Confluence release-planning pages, and DevOps upgrade tickets.

Instead of relying on memory or simple version comparisons, the skill verifies connector access up front, pulls deployment validation posts from the maintenance channel as the source of truth, runs a branch-aware Python matching script (handling backported hotfixes and release dates), and outputs actionable status-transition tables without making any writes.

**What this demonstrates:** pre-flight identity and permission checks, multi-source reconciliation with an explicit source-of-truth hierarchy, script-assisted branch/version matching instead of error-prone visual inspection, and safe scheduled-run reporting.

**What's been changed:** this is a redacted copy of a skill I use at work, shared with my company's approval. Organization, client and product names, account and page IDs, ticket numbers, versions and dates have been removed or replaced with made-up ones. The checking steps and status rules are still shown, because they are the main part of the design.

[Read the skill](SKILL.md)
