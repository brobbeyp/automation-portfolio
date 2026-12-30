# Client Support List Updater

A spreadsheet-automation skill that refreshes a weekly client support tracker in Excel directly from Jira while preserving previous support notes as cell comments.

The skill reads open rows, normalizes copied ticket keys (including non-breaking hyphens), batches Jira JQL queries to keep payload sizes manageable, enforces release-version annotations on Pending Client Acceptance and Closed rows, writes values/fills and cell notes in separate Office.js calls to avoid API exceptions, re-sorts cleanly around active filters, and reads back the sheet to verify consistency.

**What this demonstrates:** resilient Excel/Office.js automation, batched API fetching, human-approval gates for ambiguous or missing fields, non-destructive note history preservation, and post-write verification.

This is a redacted, generalized copy of a workplace utility skill. Client names, organization names, personal names, product names, Jira URLs, and example ticket numbers have been replaced with placeholders.

[Read the skill](SKILL.md)
