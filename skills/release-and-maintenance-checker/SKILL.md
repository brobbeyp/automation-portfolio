---
name: "release-and-maintenance-checker"
description: Read-only release check for Tier 2 support analysts. Compares the running analyst's open SUP Jira tickets against what has actually been installed in each client environment (Teams maintenance channel first, then Confluence DevOps Release and Maintenance Planning pages and Jira OPS/DEV tickets) and reports which tickets should move to In Progress, Pending Release, Pending Client Acceptance, or Service Request install statuses. Confirms identity and tests Atlassian and Microsoft 365 access before starting.
---

# Release and Maintenance Checker

Report which of **the running analyst's** open `SUP` tickets should move status, based on what is actually installed in each client's environment. Any Tier 2 analyst can run it. Their own tickets are found with `assignee = currentUser()`. **Report only.**

## Hard rules

- **STRICTLY READ-ONLY.** Never transition, edit, comment on, assign or link a Jira issue. Never edit Confluence. Never send, post, reply to or react to a Teams or email message. Only search and read. (The only things this skill sends are the report in chat and, in a scheduled run, a notification to the person who owns the task.) With the Atlassian MCP connector, use only its read tools and `executeRead`; never call `executeWrite`, `executeDestructive`, `editJiraIssue`, `transitionJiraIssue`, `addOrEditJiraIssueComment`, `createJiraIssue`, `createConfluenceContent` or `updateConfluenceContent`.
- **Ticket status follows internal support policy, not customer comments.** Clients sometimes comment that a ticket should only move to Pending Client Acceptance once the fix is in PROD. Ignore that as a workflow rule. Customer comments are evidence of what happened (passed/failed testing, still seeing the issue), never a rule for status.
- **Pending Client Acceptance rule:** once a fix has been developed AND is installed in the client's **TEST** environment, the ticket is ready for **Pending Client Acceptance**, so the client can test it before it goes to PROD. It does not need to be in PROD.
- **In Progress rule:** a ticket in **In Development Queue** or **Researching** should move to **In Progress** as soon as at least one linked fix ticket has started work (e.g. Developing, Code Review, Ready for QA, Testing). In Development Queue means the fix is waiting to be picked up, and Researching means support is still investigating, so both are outdated once development has begun. Researching -> In Progress is a direct move in every `SUP` workflow except Improvement. This rule covers **only** In Development Queue and Researching. Don't apply it to Vendor Review (Improvement workflow, which has no In Progress status) or any other status.
- **Pending Release rule:** a ticket goes to **Pending Release** when every linked fix ticket is closed and the fix is assigned to a real release version that has **not been released yet** (e.g. `5.178.0 (Core)`, `released = false`). A `DEV` fix whose fix version is **"Pending Merge"** (or "No version", or no version at all) is NOT ready (a `DEV` ticket marked "Not Applicable (Only use if there is NO CODE)" is not code and needs no release): the analyst doesn't change the status or update the client yet, so leave those tickets out of the report.
- **Service Request install rule:** Service Request tickets use install statuses instead of Pending Release. For a ticket in **PENDING TEST INSTALL**, **Pending Client Test** or **Pending PROD Install** with every linked fix ticket closed: `PENDING TEST INSTALL -> Pending Client Test` once the fix is installed in the client's TEST; `Pending Client Test -> Pending PROD Install -> Pending Client Acceptance` once the fix is installed in the client's PROD (show the path); `Pending PROD Install -> Pending Client Acceptance` once the fix is installed in the client's PROD.
- **All fix tickets must be closed and installed.** A ticket is ready only when EVERY linked fix ticket (`DEV`/`OPS` links such as "fixes", "is fixed by" and "is caused by") is closed (Done, Won't Do or similar), AND every closed fix that shipped code is installed in the client's TEST environment. If even one fix ticket is still open, the ticket stays **In Progress**, even if the other fixes are already in TEST. Open statuses include To Do, Developing, Not Ready, Blocked, Needs Further Dev, Pending Merge, Pending Product Acceptance and Ready to Deploy. Never list partial fixes as ready.
- **Teams `#client-maintenance` is the source of truth for installs.** All upgrades and changes are posted there. When it disagrees with Jira or Confluence, trust the channel and note the difference.

## Ignore lists (per analyst)

Skip these tickets entirely and leave them out of every section. Only apply an analyst's list when that analyst is the one running the check. An analyst can also name tickets to skip in their request or in their scheduled-task prompt, and those count too.

- Add your own entries here in the form **Name:** `SUP-####` (reason). Leave empty if none.

## Client contacts (edit for your clients)

Each analyst fills in the customer-side reporters for the clients they support, in the form **Name = CLIENT_CODE**. Leave empty if none. The ticket's Client field (`customfield_<client-field-id>`) always comes first. Use this list only when that field is empty or just says `Consortium`; if the reporter isn't listed either, work out the client from the ticket summary or a linked `OPS` ticket.

- Name = CLIENT_A
- Name = CLIENT_B

## Step A. Confirm who is running it

1. Load the tools with ToolSearch. Use the **Atlassian MCP** connector (tools named `mcp__Atlassian_MCP__*`; search "Atlassian_MCP") for every Jira and Confluence call, even when older Atlassian connectors are also present. The tools this skill uses: `atlassianUserInfo`, `getAccessibleAtlassianResources`, `searchJiraIssuesUsingJql`, `getJiraIssue`, `listJiraIssueComments`, `getConfluenceContent` and `executeRead`. Run these through `executeRead` (pass `name` and `cloudId` at the top level and the rest in `inputs`): `getJiraCurrentUser` (no inputs) and `getConfluenceContentDescendants` (inputs: `contentId`, `depth`, `limit`). If one fails on its inputs, call `discover` once for that operation and retry once. Use `<your-site>.atlassian.net` as the `cloudId`. Only if no Atlassian MCP tools are in the session, fall back to the older Atlassian connector and say at the top of the report: "Used the fallback Atlassian connector because Atlassian MCP isn't connected." Also load the Microsoft 365 tools (`get_me`, `teams_list_channel_messages`, `read_resource`).
2. Get the signed-in identity from both: Jira via `executeRead` with `getJiraCurrentUser` (display name and email; `atlassianUserInfo` returns only an accountId) and Microsoft 365 via `get_me` (name and email).
3. **Interactive run** (someone is in the chat): ask one short question to confirm, e.g. "I'll run this for **Jane Doe** (jane.doe@example.com), checking the open SUP tickets assigned to you. Is that right?" Use AskUserQuestion when it's available. If they say no, tell them they're signed in to the connectors as someone else. They should reconnect the connector with their own account (see Step B), then run it again.
4. **Scheduled or unattended run:** don't ask. Use the detected name and state it at the top of the report ("Run for: Jane Doe").
5. If the Jira and Microsoft 365 names clearly belong to two different people, say so and stop. Running it would mix one person's tickets with another person's Teams access.
6. Use the confirmed first name in the report ("tickets you need to act on"), and never assume who the user is.

## Step B. Test access before doing any work

Run every check below with the smallest possible read, at the start of every run. These calls are quick, and a failure halfway through the check is worse. Record each as OK or failed.

| # | What | Test call | Needed for |
|---|---|---|---|
| 1 | Atlassian MCP connector is connected | `getAccessibleAtlassianResources` lists `<your-site>.atlassian.net` | Everything in Jira and Confluence |
| 2 | Jira `SUP` access | `searchJiraIssuesUsingJql` with `assignee = currentUser() AND project = SUP AND statusCategory != Done`, `maxResults` 1 | The analyst's tickets |
| 3 | Jira `OPS` and `DEV` access | `searchJiraIssuesUsingJql` with `project = OPS ORDER BY created DESC` and `project = DEV ORDER BY created DESC`, `maxResults` 1 each | Install and fix tickets |
| 4 | Confluence `DEVOPS` access | `executeRead` with `getConfluenceContentDescendants`, inputs `contentId` `<release-planning-parent-page-id>`, `depth` 1, `limit` 1 | Release and Maintenance Planning pages |
| 5 | Microsoft 365 connector is connected | `get_me` returns a user | Teams |
| 6 | Teams `#client-maintenance` access | `teams_list_channel_messages` with `limit` 1 (`teamId` and `channelId` are in Step 0) | Source of truth for installs |

**If everything passes,** say so in one line ("Access check: Jira, Confluence and Teams OK") and continue.

**If something fails,** stop and show only the fixes needed, in plain language. Don't show raw errors. Use these instructions:

- **Atlassian or Microsoft 365 connector missing or not signed in (checks 1 or 5):**
  1. In Claude, open **Customize > Connectors** (or click **+** in the chat and choose **Manage connectors**).
  2. Find **Atlassian MCP** (or **Microsoft 365**) and click **Connect**. Sign in with your **work account**.
  3. In this chat, click **+**, hover over **Connectors**, and make sure the connector is turned on.
  4. If you can't find the connector, an owner of your organization has to enable it first. Ask your admin.
- **Jira project or Confluence space access denied, or results unexpectedly empty (checks 2–4):** "Your Atlassian account can't see the OPS, DEV or SUP project, or the DEVOPS Confluence space. Ask your Jira admin or lead for access." A `SUP` search with zero results is fine when the analyst has no open tickets. Only call it a problem if `OPS` or `DEV` also come back empty, or the API returns an error.
- **Teams channel FORBIDDEN or not found (check 6):** "You need to be a member of the team that has the **#client-maintenance** channel. Ask your lead to add you to that team in Microsoft Teams, then run this again."

Then say "Run this again once that's set up." **Interactive run:** wait for the user. **Scheduled run:** send one notification that leads with "Release check couldn't run: `<what's missing>`", gives the same short fix steps, and stops. Exception: if only Teams fails, the check can still run with a warning at the top that the source of truth was unavailable. Ask first in an interactive run, and go ahead with the warning in a scheduled run.

## Step 0. Teams `#client-maintenance` (source of truth)

`teams_list_channel_messages` with `teamId` `<maintenance-team-id>`, `channelId` `<maintenance-channel-id>`.

- List top-level posts from the last 7 days. Each weekday someone posts the daily maintenance schedule with that day's `OPS` tickets grouped by time and client. Use `read_resource` on the post's `uri` when the preview is truncated.
- For each post, list its replies (`parentMessageId` = post id). Page with `nextCursor` until none is returned.
- DevOps (the engineer posting the maintenance) says "please validate X", and Support replies "X looks good". That means the upgrade is **INSTALLED and VALIDATED** on that date. Replies may also say an `OPS` ticket "is done", or report failures ("still throwing an error", "waiting for patch", "still on old version"). Count a failed or unvalidated item as **not installed**.
- Timestamps are UTC, and maintenance runs in the evening in `<ops-timezone>`. A 02:00 UTC reply belongs to the previous local date.
- Record client, environment, product, `OPS` tickets, date validated, and problems.

## Step 1. Confluence (`<your-site>.atlassian.net`)

Under `DEVOPS` page `<release-planning-parent-page-id>` (current year), read this week's and last week's `"YYYY-MM-DD Release and Maintenance Planning"` pages and next week's `"Draft of ..."` page. List the child pages with `executeRead` and `getConfluenceContentDescendants` (inputs `contentId` `<release-planning-parent-page-id>`, `depth` 1, `limit` 250), then read each page with `getConfluenceContent` (`content_id`, `content_format` `"markdown"`, `detail` `"full"`). (In a new year, look for the new year's parent page under the `DEVOPS` space.) Collect `OPS` tickets per client and environment, and read the auto-upgrade notes (which clients auto-upgrade TEST/PROD on release).

## Step 2. Jira `OPS`: build the version map

Look up the `OPS` tickets from Steps 0 and 1, plus `project = OPS AND created >= -60d AND summary ~ "upgrade"` (page through all results). Parse client, environment, product (`Core App`, `Inventory Module`, `Forecasting Module`) and target version from each summary. Build the current version per client × environment × product.

- A Teams "looks good" counts as installed even if the `OPS` ticket is still open. Note that the `OPS` ticket is still open.
- Also record `OPS` script or deploy tickets (no version) that Teams or Jira shows were run in an environment, with the date and which `DEV` ticket they deploy (e.g. `"OPS-10001: Deploying DEV-20001 script - CLIENT_A PROD"`).
- Get the `DEV` release list with release dates in one call: `executeRead` with `getJiraProjectVersions` (inputs `projectIdOrKey` `DEV`, `status` `["released"]`, `orderBy` `"-releaseDate"`, `maxResults` 100). Step 4a needs it.
- Large results get saved to a file. Extract them with `jq` or python rather than reading the raw file.

## Step 3. Jira `SUP`: the analyst's open tickets

Search `assignee = currentUser() AND project = SUP AND statusCategory != Done AND status not in ("Pending Client Acceptance","Waiting for Customer","Closed")` with fields `summary, status, issuetype, issuelinks, fixVersions, updated, reporter, customfield_<client-field-id>` (the Client field). With the Atlassian MCP, pass `view` `"full"` so `issuelinks` comes back (the default compact view drops it), and page with `nextPageToken` until `isLast` is true (there can be 200+). For fix tickets' fix versions and resolution dates, use `view` `"full"` with fields `summary, status, fixVersions, resolutiondate`. For comments, use `listJiraIssueComments`.

- Skip the running analyst's ignore list.
- For the rest, check **every** linked fix ticket (`DEV`/`OPS`): its status, `fixVersions`, whether the version is released, and "Pending Merge". Also read the last few comments.
- Check `SUP` upgrade-request tickets (e.g. `"Please upgrade CLIENT_A TEST to ..."`) against the channel.

## Step 3a. In Progress check (run this BEFORE Step 3b)

From the Step 3 tickets, take only those whose status is exactly **In Development Queue** or **Researching**. Skip Improvement-type tickets (their workflow has no In Progress). For each one:

1. Collect every linked fix ticket (`DEV`/`OPS` links such as "fixes", "is fixed by", "is caused by"). Ignore "is related to", "blocks", "duplicates" and similar links. Skip the ticket if it has no fix tickets. If the only started fix is linked with an unusual direction (for example the `SUP` ticket "causes" the `DEV` ticket), still list it, but add "confirm the link is the fix" in the Fix being worked column.
2. If **at least one** fix ticket is in a **started** status, the ticket is **Move to In Progress**. Started statuses are Developing, In Development, Code Review, Ready for QA, In QA, QA, Testing, Needs Further Dev, Pending Merge, Ready to Deploy, Pending Product Acceptance, Pending Acceptance, and any other status in Jira's "In Progress" status category, except the ones in step 3.
3. **Not started** (these don't count): To Do, Open, Backlog, New, Not Ready, Blocked, Reopened, More Info Required, Epic In Progress, and any status in Jira's "To Do" status category. A Done or Won't Do fix doesn't count either. If the only fixes are closed, Steps 3b and 4 handle the ticket.
4. Record the fix ticket(s) that started and their status.

The linked issue's status comes back inside `issuelinks` from the Step 3 search, so this needs no extra Jira calls. A ticket flagged here can't be ready for Pending Release or Pending Client Acceptance, because it still has an open fix, so it skips Steps 3b and 4.

## Step 3b. Pending Release check (run this BEFORE Step 4)

From the Step 3 tickets, take every ticket NOT already in **Pending Release** through the steps below. Tickets already in **Pending Release** don't need this check (they can't move into Pending Release again); send them straight to Step 4 so they're checked for Pending Client Acceptance. Tickets in **PENDING TEST INSTALL**, **Pending Client Test** or **Pending PROD Install** also skip this check and go to Step 4 under the Service Request install rule. For each remaining ticket:

1. Collect every linked fix ticket (`DEV`/`OPS` links such as "fixes", "is fixed by", "is caused by"). Ignore "is related to" links. Skip the ticket if it has no fix tickets.
2. If any fix ticket is still open (To Do, Developing, Blocked, Pending Product Acceptance, Ready to Deploy, etc.), skip the ticket.
3. If any closed fix (other than Won't Do) has fix version **"Pending Merge"**, "No version", a placeholder like "Done", or no fix version, skip the ticket.
4. If any fix version on the closed fixes is already **released**, the fix has shipped, so hand the ticket to Step 4 (Pending Client Acceptance) instead.
5. Otherwise (every fix closed, at least one Done fix assigned to a real **unreleased** version), the ticket is **Move to Pending Release**. Record the fix ticket, its fix version and when it was resolved.

Get fix tickets' `status`, `fixVersions` (with `released`) and `resolutiondate` with one JQL `key in (...)` search rather than one call per ticket. Tickets flagged here don't go through Step 4.

**Report only the "Move to Pending Release" tickets.** Don't list near misses: tickets with Pending Merge fixes, fixes still in Pending Product Acceptance or Ready to Deploy, partially done fixes, or older fixes that are already released.

## Step 4. Decide per ticket (Pending Client Acceptance)

Run this step on every ticket handed over by Step 3b, including all tickets already in **Pending Release** and all tickets in the Service Request install statuses.

- Work out the client from the ticket's **Client field** (`customfield_<client-field-id>`). It can list several values, as codes or full names: normalize each to its client code, check each listed client, and ignore `Consortium` when a specific client is also listed. Only when the field is empty or just says `Consortium`, use the client contacts list above, the summary, the reporter or a linked `OPS` ticket, and note in the row that the client was inferred. Never take the client from a fix ticket's title (`DEV` titles can name a different client).
- For tickets in the Service Request install statuses, apply the Service Request install rule, checking TEST or PROD as it says.
- **First, check every linked fix ticket.** If any is still open, the ticket is **not ready**. Leave it out of the ready table, even when other fixes on it are already in TEST.
- If all fix tickets are closed, check whether the fixes are in a version installed in the client's **TEST** environment. If yes, the ticket is **Ready for Pending Client Acceptance**. Also note whether the fix is in PROD.
- **Watch hotfix branches.** A fix shipped only in `5.175.0` is not in an environment on the `5.172.x` branch. For example, a PROD environment on `5.172.22` only has fixes with a `5.172.x` fix version. Compare the fix version's branch to the environment's branch; the Step 4a script applies this with the release-date rule.
- Check upcoming `OPS` upgrade targets too. Flag a scheduled upgrade whose target version does NOT include a needed fix (e.g. an upgrade to `5.177.1` when the fix is in `5.177.3`).

## Step 4a. Match with a script, not by eye

Save the Step 3 tickets, the fix tickets (`status`, `fixVersions` with `released` and `releaseDate`), the `DEV` release list, the script/deploy run records and the Step 2 version map to JSON files, and run a short python script that, for every ticket from Steps 3b and 4, prints: key, status, client(s), each fix ticket with its status and fix versions, the client's TEST and PROD versions for that product, and installed yes/no for TEST and PROD.

- Product comes from the fix version name: `"(Core)"` = `Core App` (5.x), `"(Inventory)"` = `Inventory Module` (2.x).
- Installed check for an environment on version `E`. Do **not** use a plain `"fix version <= E"` comparison: hotfixes are backported, so a fix shipped in `5.178.4` on 11/14 is NOT in `5.180.0` (released 11/9).
  - (a) If the fix has a version on `E`'s own line (same `major.minor`), it is installed only when that version's patch is `<= E`'s patch.
  - (b) If the fix has no version on `E`'s line, it is installed only when it has a version on an earlier line released on or before `E`'s line `.0` (for example `5.181.0`), using the release dates.
  - (c) Otherwise it is not installed.
  - Examples: a fix in `5.178.4`, `5.179.1`, `5.180.1` and `5.181.0` is not in `5.180.0` but is in `5.180.1` and `5.181.1`; a fix in `5.172.21` is in `5.172.22`; a fix only in `5.175.0` is not in `5.172.22`.
- A `DEV` fix whose only fix version is `"Not Applicable (Only use if there is NO CODE)"` needs no install; ignore it, unless an `OPS` ticket deploys it (then use that run record). An `OPS` fix ticket with no version (script, deploy or ops change) counts as installed only when Step 0 or Step 2 shows it was run in that environment; a run in the client's PROD also makes the ticket ready for Pending Client Acceptance ("applied directly in PROD"). A ticket is ready only when every closed fix is installed or needs no install, and at least one fix is installed or run.
- A `DEV` fix with `"Pending Merge"` or `"No version"` (without `"Not Applicable"`) means not ready; leave the ticket out. A closed `OPS` fix with no run record goes under **Needs a human check**, and so does a ticket whose client environment version is unknown.
- Build the Step 5 tables from the script's output.

## Step 5. Report

- At the top: `"Run for: <name>"` and the one-line access check result.
- A coverage line from the Step 4a script: `"Checked N tickets: a In Development Queue/Researching, b Pending Release, c Waiting for Customer, d Service Request install statuses, e with every fix closed on a released version or run script (f installed in the client's environment)."`
- One line on the relevant environment versions, citing the Teams validation date where there is one.
- First, a **Move to In Progress** table from Step 3a with columns **Ticket** (linked key, short summary) | **Current status** (In Development Queue or Researching) | **Fix being worked** (fix ticket + its status). If none, say `"Nothing to move to In Progress"` in one line.
- Then a **Move to Pending Release** table from Step 3b with columns **Ticket** (linked key, short summary) | **Current status** | **Fix** (fix ticket, Done date, unreleased fix version). If none, say `"Nothing to move to Pending Release"` in one line.
- Then a table of tickets ready for Pending Client Acceptance with columns **Ticket** (linked key, short summary, client) | **Fixed in** (version + fix ticket + environment) | **Why** (concrete evidence: Teams "looks good" post with date and link, install ticket, comments). Mark anything installed in the last 3 days as **New**.
- Then a **Service Request install moves** table with columns **Ticket** (linked key, short summary, client) | **Current status -> new status** (path) | **Why** (environment, version, Teams validation date). If none, say `"No Service Request install moves"` in one line.
- A short bullet list, **Needs a human check**, with only the items the analyst should act on or decide. Examples: ambiguous status, a fix installed but the client still reports the issue, a scheduled upgrade whose target version misses a needed fix, a failed install in Teams that affects one of their tickets, a client whose environment version is unknown, a closed `OPS` fix with no run record.
- **Do NOT include a "Not yet" list.** Leave out tickets that need no action from the analyst: fix not developed, Pending Merge, not yet installed in TEST, or any fix ticket still open. The exception is an In Development Queue or Researching ticket whose fix has started work: it goes in the Move to In Progress table. Tickets that qualify for Pending Release appear only in that table.
- Note Teams vs Jira/Confluence discrepancies briefly.
- End with `"No changes were made in Jira or Teams."`

## Scheduled runs

When this runs as a scheduled task, send the summary with PushNotification inside `<routine_summary>` tags, leading with the number of tickets to move to In Progress, the number to move to Pending Release, the number ready for Pending Client Acceptance and the number of Service Request install moves. The notification goes to the person who owns the task. If the access check fails, send the setup notification from Step B instead.

To help an analyst set up their own daily run, suggest a scheduled task on weekdays a little before their shift, with a prompt like: `"Run my release and maintenance check using the release-and-maintenance-checker skill. Skip these tickets: <any>."` The task needs the Atlassian and Microsoft 365 connectors attached, and each analyst's task runs under their own accounts.
