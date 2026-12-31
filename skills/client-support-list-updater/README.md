# Client Support List Updater

An AI assistant skill that refreshes a weekly client support tracker in Excel from Jira, while keeping earlier support notes as cell comments.

## What it does
- **Updates each open ticket:** fills in status and days open, and writes a short dated note where there has been new activity.
- **Requires a release version:** tickets that are closed or awaiting client acceptance must show the version that fixed them, or why there isn't one.
- **Asks before filling gaps:** proposes values for blank fields and unknown versions, and waits for my approval before writing them.
- **Checks its own work:** sorts the sheet, then reads it back to confirm the result matches the plan.

**What this demonstrates:** reliable spreadsheet automation, fetching data in small batches, keeping note history, asking for approval when information is missing, and verifying the result after writing.

**Result:** I estimate the update used to take at least two hours by hand. It now takes two prompts. This is my estimate, not a measured time.

*Note: This is a redacted copy of a skill I created to apply AI to my day-to-day workflows as a technical support analyst. Organization, client, personal, and product names, links, ticket numbers, and versions have been removed or replaced with made-up ones. The steps, sheet layout, and category names are still shown.*

[Read the full skill](SKILL.md) · [See how I use it](../../case-studies/support-workflow.md#client-support-list-update)
