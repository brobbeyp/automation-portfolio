# Tier 2 Agent Helper

An AI assistant skill that researches a support ticket, plans the next steps, and drafts the replies for a person to review. It only reads and drafts: it never posts a comment, changes a ticket, or sends a message.

## What it does
- **Part 1, the planner:** researches a ticket across Jira, Confluence, and Teams within a fixed limit. It gives a likely cause with a confidence level, a recommended priority and status, and next steps.
- **Part 2, the drafter:** writes the customer reply or engineering ticket from the planner's brief, without adding facts or exposing internal details.

**What this demonstrates:** separating decisions from writing, limiting research, protecting private information, stating uncertainty, and leaving the final decision to a person.

*Note: This is a shortened public version of a skill I created to apply AI to my day-to-day workflows as a technical support analyst. The design and safety rules are real. Internal scoring, workflow details, and the full template set have been removed and replaced with simplified examples. The versions, ticket numbers, and sample case are made up.*

[Read the full skill](SKILL.md) · [See how I use it](../../case-studies/support-workflow.md#tier-2-agent-helper)
