# Monthly Client Meeting Prep

A read-only support utility skill that prepares a structured client meeting brief from Jira tickets, release records, and deployment channel updates.

The skill gathers open tickets for a client, checks whether the primary client contact is waiting on a reply, reconciles installed TEST and PROD versions from maintenance logs and upgrade tickets, and produces a concise meeting document with priority discussion items and fixes awaiting production rollout.

**What this demonstrates:** bounded read-only MCP orchestration across Jira and Teams, distinguishing real client requests from routine acknowledgments, reconciling installed software versions against fixed versions, and structured document generation with strict formatting guardrails.

**What's been changed:** this is a redacted copy of a skill I use at work, shared with my company's approval. Organization, client and product names, account IDs and internal links have been replaced with placeholders. The steps and document layout are still shown.

[Read the skill](SKILL.md)
