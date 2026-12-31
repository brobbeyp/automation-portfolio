# Release and Maintenance Checker

An AI assistant skill that checks which open support tickets are ready to move forward, based on what is actually installed in each client's Test and Production environments. It only reads and reports: I make every status change.

## What it does
- **Access check first:** confirms who is running it and that Jira, Confluence, and Teams can be read before doing any work.
- **One source of truth:** treats posts in the Teams maintenance channel as the record of what is installed, and notes when other sources disagree.
- **Careful version matching:** uses a short Python script to compare fixes with installed versions, because a higher version number does not always contain an earlier fix.
- **Clear result:** lists the tickets ready to change status, with the evidence for each, and marks unclear cases for a human check.

**What this demonstrates:** checking access up front, resolving conflicts between sources, using code where judging by eye is error-prone, and reporting safely on a schedule.

*Note: This is a redacted copy of a skill I created to apply AI to my day-to-day workflows as a technical support analyst. Organization, client, and product names, account and page IDs, ticket numbers, versions, and dates have been removed or replaced with made-up ones. The checking steps and status rules are still shown, because they are the main part of the design.*

[Read the full skill](SKILL.md) · [See how I use it](../../case-studies/support-workflow.md#release-and-maintenance-checker)
