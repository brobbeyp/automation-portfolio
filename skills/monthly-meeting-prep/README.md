# Monthly Client Meeting Prep

An AI assistant skill that prepares a client meeting brief from support tickets, release records, and maintenance updates. It makes no changes in Jira or Teams and writes only the brief.

## What it does
- **Finds what is waiting on us:** checks whether the main client contact is owed a reply, and tells a real request apart from a simple acknowledgment.
- **Confirms what is installed:** works out the current Test and Production versions from maintenance posts and upgrade tickets. Anything it can't confirm is reported as unconfirmed.
- **Builds the brief:** puts installed versions, priority issues, fixes waiting for Production, and tickets awaiting client acceptance in the same order every time.

**What this demonstrates:** combining several sources without changing them, comparing installed versions with fixed versions, and producing a consistent document that is honest about gaps.

*Note: This is a redacted copy of a skill I created to apply AI to my day-to-day workflows as a technical support analyst. Organization, client, and product names, account IDs, and internal links have been replaced with placeholders. The steps and document layout are still shown.*

[Read the full skill](SKILL.md) · [See how I use it](../../case-studies/support-workflow.md#monthly-client-meeting-prep)
