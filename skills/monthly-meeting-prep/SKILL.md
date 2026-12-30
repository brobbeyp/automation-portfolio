---
name: "monthly-meeting-prep"
description: "Prepare a client meeting prep doc for a client account: open SUP tickets assigned to the person running it, the main contact's tickets needing a reply, uninstalled fixes, and Pending Client Acceptance."
---

# Monthly client meeting prep

Build a meeting prep document for one client account. Read-only: make no Jira or Teams changes and post nothing.

## Inputs
Ask for any that are missing, in one question:
- Client name and Jira organization code (e.g. `CLIENT_A`)
- Main client contact on the call
- Tickets to ignore (e.g. ones another tech is handling), or none

## Tools
Use the Atlassian MCP connector (tools named `mcp__Atlassian_MCP__*`; load them with ToolSearch, query "Atlassian_MCP") for every Jira and Confluence read, even when older Atlassian connectors are also present. Tools: `searchJiraIssuesUsingJql`, `getJiraIssue`, `listJiraIssueComments` and `executeRead`. Run `lookupJiraAccountId` through `executeRead` (pass `name` and `cloudId` at the top level, `inputs: {query: "<name or email>"}`); if it fails on its inputs, call `discover` once and retry once. Use only read tools and `executeRead`; never `executeWrite`, `executeDestructive` or any create, edit, comment or transition tool. Only if no Atlassian MCP tools are in the session, use the fallback Atlassian connector and say so in the final reply. For Teams, use the Microsoft 365 connector (`teams_list_channel_messages`, `read_resource`).

## Gather
1. Open `SUP` tickets assigned to the user for this client. Filter on the Organizations field, not text search (text search pulls in other clients). JQL: `project = SUP AND assignee = currentUser() AND statusCategory != Done AND cf[<org-field-id>] = "<CLIENT>"`. Cloud ID: `<your-cloud-id>` (or `<your-site>.atlassian.net`). Request only the fields needed (`summary`, `status`, `priority`, `reporter`, `updated`, `fixVersions`, `issuelinks`, `comment`) with `view` `"full"` (the default compact view drops `issuelinks` and comments), page with `nextPageToken` until `isLast` is true, and process large results with a script from the saved output file.
2. The contact's tickets. Look up their Jira account with `lookupJiraAccountId` (through `executeRead`), find tickets they reported, and read the latest comments. Flag a ticket as needing a response only if the contact's comment is the latest and asks something of us. An acknowledgment ("I'll check") is not a request. If a ticket is assigned to someone else, say so and don't treat it as the user's.
3. Latest comments on every ticket. The search's comment field lists comments oldest first with a total; if the total is more than the comments returned, read the newest with `listJiraIssueComments` for that ticket. Ignore automated triage recommendation comments.
4. Install status and current releases. Establish the current `Core App`, `Inventory Module` and `Forecasting Module` versions for BOTH PROD and TEST. For each environment and product, take the latest `OPS` upgrade ticket with status Done (search e.g. `project = OPS AND summary ~ "<CLIENT>" AND summary ~ "Upgrade" ORDER BY created DESC`; summaries read like `<CLIENT> PROD | Upgrade Core App to X from Y`). Ignore tickets that are not Done. Some tickets don't name the environment; don't assign those to an environment you can't confirm. Check the Teams `#client-maintenance` channel first (`<DevOps team>`), then `OPS` upgrade tickets for the client and confirm they are Done. Compare each ticket's fix version with the installed `Core App` and `Inventory Module` versions. Never guess whether a version is released or installed; if installed status can't be confirmed, say so.

## Build the document
Create the doc first with title, byline and outline before any research. Title: `<Client> Client Meeting Prep – <date>`. Sections, in order:
1. **Current releases in `<Client>`**: a short two-line bullet list, one line each for PROD and TEST, in the form `**<CLIENT> PROD:** Core App X, Inventory Module Y, Forecasting Module Z`. Versions only: no `OPS` links, dates or intro sentence. Leave out a product whose version can't be confirmed for that environment. Keep the `OPS` ticket keys and dates in your working notes, not the doc.
2. **`<Contact>`'s tickets**: table with Ticket, Status, Latest update, What's needed. Lead with whether anything is waiting on a reply from us.
3. **Discuss first**: table with Issue, Summary, Latest update, What's needed. Include P1/P2 tickets, active problems, tickets waiting on the client, and Pending Client Acceptance tickets that are high priority or likely to draw questions. Group related tickets (e.g. a recurring performance thread) and say they are one thread.
4. **Fix done but not installed in PROD**: table with Issue, What it fixes, Release version. Compare against the PROD versions in the Current releases section, and exclude fixes already at or below them. If a fix is already in TEST, say so in the What it fixes cell.
5. **Pending Client Acceptance**: plain list of key and title. Note any of the contact's tickets in this status that belong to someone else.
Omit tickets that need nothing from the user.

## Formatting rules
- Bold every point that involves the main contact, including whole table rows.
- Link each `SUP` ticket to `https://<your-site>.atlassian.net/servicedesk/customer/portal/<portal-id>/SUP-XXXXX`. Link `OPS`/`DEV` tickets to `https://<your-site>.atlassian.net/browse/KEY`.
- Use exact dates from comments. Short, specific wording, no filler.
- No workaround unless one is confirmed on the ticket or the linked `DEV` ticket.
- Don't point out `DEV` tickets sitting in To Do as something the user can act on, except where the client is likely to ask about the timeline.
- Don't @-tag colleagues or post to Teams or Jira.

## Finish
Reply with the doc link and one line on what's in it, plus a one-line note of any assumption (e.g. how the client's tickets were defined). Don't repeat the document in chat.
