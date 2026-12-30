# Authenticated Web Workflow

A reusable pattern for running AI assistant tasks on websites where a user is already signed in—without letting the assistant act blindly or mix personal data into site instructions.

## What it does
- **Pre-flight checks:** confirms login and page access before starting work.
- **Proposal before action:** gathers current page details and presents a clear plan for human approval before making changes.
- **Post-action verification:** checks that the site actually reflects the approved change instead of assuming success, and avoids blindly retrying uncertain actions.
- **Clean separation:** keeps user preferences, site-specific rules, and core workflow steps in separate files so the pattern can be reused across different websites.

**What this demonstrates:** turning a one-off browser task into a repeatable workflow, designing explicit human-approval checkpoints, and building privacy and verification into AI instructions.

*Note: This is an instruction-based skill for an assistant with compatible browser tools, not a standalone application.*

[Read the full skill](SKILL.md) · [Browse the supporting guides](references/)
