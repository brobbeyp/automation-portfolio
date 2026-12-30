# Client Support List Updater

A spreadsheet-automation skill that refreshes a weekly client support tracker in Excel directly from Jira while preserving previous support notes as cell comments.

The skill reads open rows, normalizes copied ticket keys (including non-breaking hyphens), batches Jira JQL queries to keep payload sizes manageable, enforces release-version annotations on Pending Client Acceptance and Closed rows, writes values/fills and cell notes in separate Office.js calls to avoid API exceptions, re-sorts cleanly around active filters, and reads back the sheet to verify consistency.

**What this demonstrates:** resilient Excel/Office.js automation, batched API fetching, human-approval gates for ambiguous or missing fields, non-destructive note history preservation, and post-write verification.

**Result:** I estimate the update used to take at least two hours by hand. It now takes two prompts. This is my estimate, not a measured time.

**What's been changed:** this is a redacted copy of a skill I use at work, shared with my company's approval. Organization, client, personal and product names, links, ticket numbers and versions have been removed or replaced with made-up ones. The steps, sheet layout and category names are still shown.

[Read the skill](SKILL.md)
