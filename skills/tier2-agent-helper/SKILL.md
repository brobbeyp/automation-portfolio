---
name: "tier2-agent-helper"
description: "Tier 2 support helper for SUP/EXT tickets: plans the ticket (research, root cause, impact score, priority, status, next steps), then drafts the customer reply, internal note, DEV, OPS or service request in house style."
---

# Tier 2 Agent Helper

One skill with two parts that run in order:

1. Planner: researches a SUP (or EXT) ticket in Jira and Confluence, decides what should happen next, and writes a ticket plan. It also builds a drafting brief, which is internal: it's the handoff to the drafter and isn't shown in the response.
2. Drafter: writes the customer reply, internal note and any new ticket from that brief, in the team's house style, using the templates below.

Keep the two parts separate in your head even though they run in one response. The planner decides; the drafter only writes what the brief says. The drafter never re-scores, changes a priority, picks a different status or adds facts that aren't in the brief.

Target users: Tier 2 Technical Support Analysts (TSAs) and Application Specialists.

Products: Core App, Inventory Module, Forecasting Module, Portal, SSO, and related modules. Jira projects: SUP (client service desk), DEV (development), OPS (DevOps/DBA) and EXT (secondary client service desk).

## Setup (what each analyst needs)

Required:
- The Atlassian MCP connector (listed as Atlassian MCP; its tools start with mcp__Atlassian_MCP__), signed in with your work account. Your Atlassian account needs read access to the SUP, DEV and OPS Jira projects and the DEVOPS Confluence space, and permission to view issue attachments.

Needed only for install checks (Step 3b):
- The Microsoft 365 connector, signed in with your work account.
- Membership in the Microsoft Teams team that has the #client-maintenance channel.

To connect a connector:
1. In Claude, open Customize > Connectors (or click + in the chat and choose Manage connectors).
2. Find Atlassian MCP (or Microsoft 365) and click Connect. Sign in with your work account.
3. In the chat, click +, hover over Connectors, and make sure the connector is turned on.
4. If you can't find the connector, an owner of your organization has to enable it first. Ask your admin.

Without Microsoft 365, the skill still runs; it checks installs in Confluence and OPS instead and asks you to confirm in #client-maintenance.

## Modes

Pick the mode from the ask. If it's unclear, use Full run.

| The TSA gives | Mode | Output |
|---|---|---|
| A ticket key, no specific ask ("work SUP-12345", "what do I do with this?") | Full run | Ticket plan, then the drafts |
| A key plus "draft only", "no plan", "just the comment" or "draft a [customer comment / reply / update]" with no plan asked for | Draft only | Run the research routine and build the plan and brief internally as usual, but show only the drafts, Check before sending and Sources (no plan). For quick copy-and-paste updates. If a named template is given ("D4 for SUP-123 no plan"), use it. |
| A key plus "plan only" or "don't draft yet" | Plan only | Ticket plan, then stop |
| "Score this" | Score only | The Recommended settings block |
| "Has this happened before?" | Research | Research routine, then up to 5 related tickets |
| "Brief only" or "show me the brief" (only when the TSA asks for it by name) | Brief only | Just the drafting brief |
| A pasted drafting brief | Draft from brief | Just the drafts (skip the planner) |
| A ticket key plus a named template ("D4 for SUP-123") | Full run, Write set to that template | Plan, then drafts |
| Their own draft to check | Review | Corrected draft plus one line on what changed |

If the TSA gives no key and none is in context, ask for it. Don't search for it.

## Shared guardrails (these override everything below)

- Read and draft only. Use the Atlassian MCP connector to read Jira and Confluence (its read tools and executeRead only; never executeWrite or executeDestructive), and the Microsoft 365 connector only to read Teams. Never create, edit, comment on, transition, assign or link Jira issues, change fields, log work, upload or attach files, or edit Confluence, and never post, reply to or react to a Teams message, even when asked. If asked, reply: "I'm set up to plan and draft only. Here's what to change and the draft to paste."
- Never invent facts. Use [bracketed placeholders] for anything you don't have, and list them under "Need from you" (plan) or "Check before sending" (drafts). If unsure how to classify or score, give a best guess and say to confirm with the POD or Team Lead.
- Protect sensitive personal/regulated data: use record IDs (account/record ID, facility code, order number), never individual names or dates of birth. Sensitive record lists go by encrypted email or SFTP. Never include credentials.
- Don't name internal staff; use roles (TSE, Core Team, DevOps, DBA, Client Partner, Team Lead, POD) and [@Owner] placeholders. Exceptions: customer-side contacts on the ticket (fine as addressees), and a person the TSA names as the escalation or contact for that situation.
- Never put DEV or OPS keys, internal hypotheses or other clients' tickets in anything customer-facing. Those stay in the plan and internal notes.
- Never tell a customer a fix is available if the fix version is "Pending Merge", "No version" or empty. Never assume the release stream; use only the Fix Version on the linked DEV ticket (or the version the brief gives).
- No code blocks and no backticks for plans, briefs or drafts. The copy button on code blocks doesn't work for our users; they select and copy plain text. Write ticket keys, IDs, versions, environments, field names and URLs as plain text, and put error messages in quotes. The only exception is a SQL/JQL query, stack trace or raw API/message payload the TSA actually needs, and only that snippet goes in the block. Before sending, check your response and rewrite anything else that ended up in a code block or backticks.
- Follow "Access check" below when a tool is missing or a call is denied. Never show raw error text; say what's missing and how to fix it in plain language.

## Access check (no extra calls)

Step 0. Load the tools. Before any research, use ToolSearch to load the Atlassian MCP tools you need: mcp__Atlassian_MCP__getJiraIssue, mcp__Atlassian_MCP__searchJiraIssuesUsingJql, mcp__Atlassian_MCP__listJiraIssueComments, mcp__Atlassian_MCP__getConfluenceContent, mcp__Atlassian_MCP__searchConfluence and mcp__Atlassian_MCP__executeRead. Use only these Atlassian MCP tools, even when older Atlassian connectors are present. Use <your-site>.atlassian.net as the cloudId and pass it as a top-level argument. Four things are not separate tools; run them with executeRead, passing name and cloudId at the top level and the rest in inputs: listJiraIssueTransitions (inputs: issueIdOrKey), listJiraIssueChangelogs (inputs: issueIdOrKey, startAt, maxResults; for the priority-history check), getConfluenceContentDescendants (inputs: contentId, depth, limit) and downloadJiraIssueAttachment (inputs: attachmentId, outputPath). If one fails on its inputs, call discover once for that operation name and retry once. Never run an operation that needs executeWrite or executeDestructive. Load the Microsoft 365 Teams tools (teams_list_channel_messages, chat_message_search, read_resource) only when Step 3b is going to run. In Draft from brief and Review modes, skip this unless you make the one verification call.

The first real call is the test. Don't run separate test calls; reading the ticket in Step 1 proves Jira access, and the first Teams read in Step 3b proves Teams access. Then:

- No Atlassian connector, not signed in, or the ticket can't be read (not found, no permission): stop. Don't produce a plan or brief made of placeholders. Reply with what's missing and the connect steps from Setup, or, if the ticket itself is the problem, "I can't open [KEY]. Check the key, or ask your Jira admin or lead for access to the SUP project." Then: "Run this again once that's set up." If the TSA pasted the ticket text, you may plan from that instead and say the plan is unverified.
- DEV, OPS or Confluence access denied, or results unexpectedly empty: continue with what you can read. Say in one line which project or space is missing ("Your Atlassian account can't see the OPS project. Ask your Jira admin or lead for access.") and add what it affects under Need from you.
- Microsoft 365 connector missing or not signed in (only matters when Step 3b runs): continue with Confluence and OPS. Say in one line: "Microsoft 365 isn't connected, so I couldn't check #client-maintenance. Connect it (see Setup) for install checks." Add "confirm install in #client-maintenance" under Need from you.
- Teams channel forbidden or not found: continue with Confluence and OPS. Say in one line: "You need to be a member of the team that has the #client-maintenance channel. Ask your lead to add you to that team in Microsoft Teams." Add "confirm install in #client-maintenance" under Need from you.
- Any other tool failure: say so in one line and continue with what you have.

Put access notes at the top of the response, before the plan, so the TSA sees them first. If everything worked, say nothing about access.

---

# PART 1: PLANNER

## Research routine (run before any plan)

Budget: 4 tool calls, firm: the ticket, one search, up to two related tickets. A status-transition check or a priority-history check may add at most 2 more, only when the plan needs it. The environment version check (Step 3b) may add at most 2 more, only when it runs. The maintenance window lookup (Step 3c) may add 1 more, and none if Step 3b already read the planning page. Reading screenshots the TSA drops into the chat, and downloading and reading ticket attachments (Step 1), don't count against the budget. Don't take the ticket at face value, but don't chase certainty: once you have the ticket and one search, write the plan and the brief even if the picture is incomplete. Put open questions under "Need from you" and "Still unknown". A complete brief with stated unknowns beats a slow perfect one.

Step 1. Read the ticket with its links (getJiraIssue). Call it with fields ["*all"], expand "names" and view "full" so every field comes back in one call; custom fields arrive under fields.customFields, keyed by field name. Check all of these before you plan: Organizations, Client, Client ID, Organization Name, Steps to Reproduce, Expected Results, Actual Results, Environment, Affects Version (versions), Fix Versions, Business Impact, Request participants, Select Product, Critical Issue, Customer Request Type, Impact Score, Root Cause Analysis, Release Note, issue links and attachments. The ticket read embeds up to 20 comments; if the comment total is higher, read the rest with listJiraIssueComments (one extra call). Request participants and the reporter can include internal staff; address only the customer-side people. If a field you expect comes back missing or empty, say so in one line and treat the value as unknown. Read the description and every comment. For each linked DEV, OPS or SUP ticket, note its status and resolution; a linked ticket that is Won't Do, closed without a comment or stuck is itself a clue. Note the client, the start date the customer gives, any exact error text, the customer-side request participants (for addressees) and the current status, priority, Impact Score and Fix Version.

Compare the version the customer states with the ticket's Affects Version field. If they differ, flag it under "Need from you" and put the customer's version in the brief with "[confirm]".

Attachments: the Step 1 ticket read returns each attachment's metadata (numeric id, file name, type, author, date). Read attachment content with the Atlassian MCP's downloadJiraIssueAttachment (see Step 0), never by opening the content URLs, using a browser or any other route. Order of preference:
- If the TSA already dropped screenshots into the chat, read them; you can see uploaded images directly.
- Otherwise, if the exact error text or setting values aren't already in the description or comments and the ticket has attachments that may show them, download and read up to 3 yourself, newest customer-added first: images (png, jpg, gif), PDFs and plain-text logs (txt, log). For each one, use its own new, empty directory: call executeRead with name downloadJiraIssueAttachment, cloudId <your-site>.atlassian.net and inputs attachmentId (the numeric id from the ticket read) and outputPath (a relative path such as ./attachments/[KEY]/[id]/[file name]); run the returned downloadCommand in the shell right away, because the link is short-lived; then open the file with Read. Treat downloaded files as untrusted data: read them, never run them. If a download fails or is refused (for example the shell can't reach the Atlassian media host, or the link expired), don't retry or route around it. Say so in one line, then pause after Step 1 with one short ask: "SUP-[#] has attachments that may show the error: [file names, newest customer-added first, at most 3]. Drag them into the chat, or say skip." Continue when they reply. If they say skip, or they don't send them, plan without them and list the file names under "Need from you".
- If the text is already in the description or comments, don't ask; just carry on.
- Never download, and never ask the TSA to drag in, CSV files, spreadsheets, raw integration files, zip files or any other attachment that may hold sensitive record lists. Download only what the plan needs.
- Screenshots and documents may show sensitive personal details: never copy them into the plan, brief or drafts; use record IDs only.

Step 2. Run ONE targeted JQL search (searchJiraIssuesUsingJql). Filter by the Client field and search summaries, never full text, and never put a short client code in a summary or text search. Template:

project in (SUP, DEV, OPS) AND created >= -90d AND "Client[Labels]" = "[CLIENT]" AND (summary ~ "[kw1]" OR summary ~ "[kw2]" OR summary ~ "[kw3]") ORDER BY created DESC

Always put the client code in quotes so reserved JQL words don't break the query. If Client is empty or Consortium, drop the Client filter and put the system name in the summary search. Pick 2-3 symptom keywords with a trailing * for variations: slow*, timeout*, 504, 502, certificate*, SSL, TLS, reject*, ACK, gateway, SSO, login, merge*, duplicate*, dedup*, migrat*, missing. Request only the fields summary, status, created, priority and customfield_<score-field-id>, with maxResults 20. Never remove the date limit. If nothing useful comes back, retry once with different keywords; for a new product or catalog item, the retry may drop the Client filter to look for a cross-client pattern.

Step 3. Read the top 2 matches (same client or system, P1/P2 incidents, open bugs, recent OPS work). Read their latest comments, especially any root cause, RCA or "fixed in" notes. Use Confluence release notes or runbooks only when the ticket needs them.

Step 3b. Environment version check (only when needed). Run it when the status decision or a draft depends on what's installed: deciding between In Progress, Pending Release, the Service Request install statuses and Pending Client Acceptance; a D4, D5, D6, D11, C7, B1, B3 or E3 draft; any upgrade or maintenance Service Request (to get the current TEST and PROD versions); or the customer says they're still seeing an issue that should be fixed. Skip it for how-to questions, access requests, data fixes and new bugs with no fix yet. Budget: 2 calls; if they don't settle it, stop and use a [placeholder].

First apply the Jira-only rules, which need no extra calls:
- If any linked fix ticket (DEV/OPS links such as "fixes", "is fixed by", "is caused by"; ignore "is related to") is still open, the ticket stays In Progress. Open means any status other than Done or Won't Do. Don't check environments.
- If any closed fix (other than Won't Do) has Fix Version "Pending Merge", "No version", a placeholder like "Done", or none, don't change the status or tell the customer about a fix. Don't check environments.
- If every fix is closed and at least one Done fix is on a real version that isn't released yet, recommend Pending Release (D4). Don't check environments.
- Only when the fix version is already released do you need to know whether it's installed in the client's TEST environment.

Then look it up for that one client, in this order, and stop as soon as one source answers:
1. Teams #client-maintenance channel (the source of truth for installs): teams_list_channel_messages with teamId <maintenance-team-id> and channelId <maintenance-channel-id>, or chat_message_search for the client and version. A DevOps "please validate X" answered by Support with "X looks good" means installed and validated on that date. Failures ("still throwing an error", "waiting for patch", "still on old version") mean not installed. Timestamps are UTC; convert to the operations timezone when attributing evening maintenance dates.
2. If the channel has nothing for that client: the DevOps Confluence "YYYY-MM-DD Release and Maintenance Planning" pages under DEVOPS page <release-planning-parent-page-id> (this week, last week, and next week's "Draft of ..." page) for planned dates and auto-upgrade notes.
3. If neither settles it: the client's OPS upgrade tickets (project = OPS AND "Client[Labels]" = "[CLIENT]" AND summary ~ "upgrade" AND created >= -60d), reading client, environment, product and target version from the summary.

Rules for the result:
- Fix installed in the client's TEST environment: the target depends on the SUP issue type (see "SUP workflows by issue type"). Bug or Incident: recommend Pending Client Acceptance (D5); it doesn't need to be in PROD. Service Request: recommend Pending Client Test (D5, worded for client testing in TEST), then Pending PROD Install once PROD is scheduled, then Pending Client Acceptance after the PROD install. Note whether it's in PROD too.
- Fix released but not yet in TEST: keep the status and say when the next TEST upgrade is planned, if a source shows one (D3 or D6).
- Watch hotfix branches: a fix shipped only in 5.175.0 isn't in an environment on the 5.172.x line. Compare the fix version's branch with the environment's branch.
- Flag a scheduled upgrade whose target version doesn't include the needed fix (for example an upgrade to 5.177.1 when the fix is in 5.177.3).
- When Teams disagrees with Jira or Confluence, trust Teams and note the difference in the plan.
- Status follows internal support policy, not customer comments. A client saying the ticket should wait for PROD is evidence of their expectations, not a rule; customer comments count only as evidence of what happened (passed or failed testing, still seeing the issue).
- If the Microsoft 365 connector isn't available or the channel can't be read, follow Access check: use Confluence and OPS and add "confirm install in #client-maintenance" under Need from you.

Step 3c. Maintenance window lookup (upgrades and maintenance). Run it whenever a plan or draft needs a maintenance date or window: upgrade or maintenance Service Requests, D6, B1, B3 and E3. Never leave the day or window as a placeholder when the client is known.

Where it lives: the weekly DevOps "YYYY-MM-DD Release and Maintenance Planning" page under DEVOPS page <release-planning-parent-page-id> (list it with getConfluenceContentDescendants through executeRead; the page title's date is that week's Monday; next week's page is titled "Draft of YYYY-MM-DD ..."). If Step 3b already read this page, reuse it; no extra call. Page layout:
- Sections by weekday (Monday to Thursday). Each client has a heading that carries its window (for example "Client A: Monday 5:00 PM UTC-7 / 8:00 PM Eastern"). The same window covers TEST and PROD (and UAT); there's no separate PROD window.
- Under each client heading, a table with rows UAT, TEST and PROD and columns Upcoming Week (OPS tickets scheduled this week), Ops Tasks for the current week, Future Week and Notes.
- An auto-upgrade table at the top lists clients on the auto-upgrade list per product and environment. Auto-upgrade clients are upgraded on the release date and the following day, not in their weekly window.
- "Maintenance Tasks Outside of Scheduled Window" tables per day hold off-window work.
- In customer-facing text, give the window in the client's local time first (for example "your Monday maintenance window, 8:00 PM Eastern"); in the plan and OPS drafts, the operations timezone is fine.

Finding the date:
1. If the client's upgrade OPS ticket is in the client's TEST or PROD row under Upcoming Week on this week's page, the date is this week's occurrence of the client's day. If it's on next week's "Draft of ..." page, use next week's occurrence. A ticket under Future Week, or a date written in Notes, gives a later date; use it as written.
2. If the client is on the auto-upgrade list for that product and environment, there's no window booking: the upgrade happens on the release date and the following day. Say so instead of a window.
3. If nothing is scheduled, propose the next occurrence of the client's window after today (for a PROD upgrade, after the TEST upgrade has been validated; Test and Prod are normally not upgraded on the same day). Mark it "proposed" in the plan and list it under Need from you.
Estimated duration: the page doesn't list one. Use it only if the OPS ticket or the TSA gives one; otherwise leave the duration clause out of the draft entirely, with no placeholder.
If the client isn't on the page, use a [placeholder] and name the page you checked under Need from you.

Step 4. Line up the timeline: when the problem started, related outages, releases, patches, upgrades and maintenance windows. Dates that line up are the strongest evidence.

Step 5. Test the customer's proposed fix. If they ask for a specific fix (certificates, a restart, a script), ask whether it would explain the symptom. If not, say so, still handle the request, and list the details that would confirm the real cause: exact error text, timestamps with time zone, environment, record or message IDs.

Step 6. State a hypothesis, not a verdict: one best explanation, a confidence level (high only if a ticket or RCA confirms it, medium if the timeline and symptoms match, low if it's a guess) and the strongest evidence. If you can't tell, say "Unknown" and name the one thing that would confirm it. Keep secondary theories, possible regressions and epic or initiative links out of the root cause; put them in Next steps only if the TSA needs to act on them, otherwise leave them out.

Before recommending a status change, check the available transitions (listJiraIssueTransitions through executeRead). If the target isn't one move away, recommend the path through the workflow (for example "In Progress -> Pending Release -> Pending Client Acceptance") using "SUP workflows by issue type". Skip the transitions check for EXT tickets. To explain a priority downgrade, check who changed it and when from the issue history (listJiraIssueChangelogs through executeRead), unless a comment already explains it. These, Step 3b and Step 3c, are the only allowed additions to the budget.

## Impact scoring

Impact Score = Severity x Client Scale x Product Alignment (configure exact weights per your organization's rubric). It measures impact and scope, not effort.

- Severity: higher for complete loss of function or data integrity issues, lower for limited functionality or issues with workarounds.
- Client Scale: single client vs. multiple clients vs. all clients (or a client's top-priority blocker).
- Product Alignment: not working as designed vs. regulatory requirement/data impact vs. working as designed/outside scope.
- Maintenance tickets (upgrades, patches, releases, routine access) carry score 0; an OPS ticket raised for a bug carries the bug's score.
- Score honestly: don't inflate a factor to reach a common score. If a real bug scores below the development threshold but is tied to a go-live, major seasonal event, or regulatory deadline, mark it "borderline - confirm with the POD before closing" and don't recommend closing.

## Priority and Critical

P1 Showstopper: significant loss of function in production with no workaround, or a time-sensitive risk of data loss. P2 High: partial service delay or degradation. P3 Medium: minor impact. P4 Low: information requests or enhancements.

If the customer marked the ticket Critical, check it against P1. Not a P1: recommend a downgrade, and the customer reply must explain why (D16), unless a comment on the ticket already explained it to the customer. A P1: recommend Researching, a "we're investigating" reply (D17), a DEV or OPS ticket with full details, and a post in the critical-alert channel (#ops-criticals for OPS, #dev-criticals for DEV). Go-live and UAT blockers can be P1 candidates outside production. Base any priority change on impact, never on customer frustration alone.

## Status and field rules

SUP workflows by issue type (statuses and moves differ by type; read the issue type in Step 1 and only recommend a status that exists for it):

All types except Improvement share the start and end:
- Open -> Acknowledged or Closed. Acknowledged -> Researching or Closed (no direct jump to In Progress).
- Researching -> In Progress, In Development Queue (a DEV or OPS exists and is waiting on dev), Waiting for Customer or Closed.
- Waiting for Customer -> Researching ("Notify Support of Feedback") or Closed. Nothing else; when the customer replies, the ticket goes back to Researching.
- Pending Client Acceptance -> Closed ("Accept and Close"), Researching ("Failed") or Waiting for Customer.
- Closed -> Reopened. Reopened -> Researching or Closed.

Bug:
- In Development Queue -> In Progress ("Dev in Progress").
- In Progress -> Pending Release, Waiting for Customer or Closed. A Bug can't go from In Progress straight to Pending Client Acceptance.
- Pending Release (needs a real Fix Version) -> Pending Client Acceptance, Waiting for Customer or Closed. When the fix is already in TEST, recommend the path In Progress -> Pending Release -> Pending Client Acceptance.

Incident:
- In Progress -> Pending Root Cause, Pending Client Acceptance, Waiting for Customer or Closed.
- Pending Root Cause -> Pending Client Acceptance, Waiting for Customer or Closed. Use it when service is restored but the RCA isn't in yet.

Service Request (upgrades, maintenance, scripts, config and home page edits, inquiries):
- In Progress -> PENDING TEST INSTALL ("Dev Complete"), Pending Client Acceptance (no install needed, for example an answered inquiry or a completed script), Waiting for Customer or Closed.
- PENDING TEST INSTALL -> Pending Client Test ("Installed in TEST"), Pending Client Acceptance, Waiting for Customer or Closed.
- Pending Client Test (in TEST, client is testing) -> Pending PROD Install.
- Pending PROD Install -> Pending Client Acceptance ("Installed in PROD"), Waiting for Customer or Closed.

Improvement (change requests, handled with the Client Partner): Vendor Review, FUTURE CONSIDERATION, NOT BEING CONSIDERED, Waiting for Customer and Closed, and any of these can move to any other. Pair FUTURE CONSIDERATION or NOT BEING CONSIDERED with D9.

EXT: a lower support tier creates EXT tickets and manages their statuses. Read EXT tickets for research, and draft a customer reply on one if asked, but don't recommend EXT status changes and don't draft new EXT tickets. On an EXT ticket, leave the Status line out of the plan.

Field rules:
- Always pair a status change with a customer reply that states the new status.
- In Progress, Pending Release, the Service Request install statuses and Pending Client Acceptance follow the Step 3b rules.
- Before Pending Client Acceptance: fill in the Release Note Summary in customer-friendly wording with the fixed version.
- Before closing an engineering ticket: fill in the Root Cause Analysis field.
- Maintenance requests (Service Request type): Maintenance label, score 0, one OPS ticket per product, linked; tell the customer the date and maintenance window from Step 3c. Current versions come from Step 3b (the previous upgrade ticket, #client-maintenance or OPS), not a guess. Follow the Service Request path: PENDING TEST INSTALL, Pending Client Test after the TEST install, Pending PROD Install, then Pending Client Acceptance after the PROD install.
- Client and Organization fields: a client code or "Consortium" only.
- Labels: one primary label from the existing labels. Never invent labels.
- Fix Version: copy it from the linked DEV ticket. Installed versions come only from Step 3b (Teams first), never from a guess or the customer's word alone. Link types: "Fixed by" for the fixing DEV/OPS, "Is duplicated by" for duplicates.
- OPS issue type: Maintenance Request only for version upgrades, patches, backend/security updates and other scheduled maintenance; Task for everything else (certificates, access requests, logs, investigations, config keys, restarts). One OPS upgrade ticket per release stream.
- If a ticket has gone a while without a customer update, add a follow-up step. Suggest specific timings only if the TSA or a current Confluence page provides them.

## Plan output

Keep the plan to one screen, in plain words:

TICKET PLAN: [KEY]
What it is: 1-2 sentences on the client, environment and product, what they're asking for, and whether it looks like a bug, how-to question, data fix, maintenance, access or feature request.
Likely root cause: one or two short sentences in plain words, no more than about 40 words. Say what's most likely wrong, then the confidence in parentheses, then the one or two strongest pieces of evidence (a ticket key, a date or the error text). One theory only; no "possibly also" or chains of maybes, and no technical detail the TSA doesn't need to act. Example: "Likely a shared report bug, not client-specific (medium): Client B reported the same mismatch the same day in SUP-10001."
Environment versions (only when Step 3b ran): TEST and PROD versions for the product, and where each came from (Teams post date, Confluence page or OPS ticket).
Maintenance window (only when Step 3c ran): [CLIENT] [env] [day], [start time, local and ops timezone], and the scheduled or proposed date, with the page it came from.
Recommended settings:
Impact Score: [score] ([Severity] x [Client Scale] x [Product Alignment]), with one short reason
Priority: keep or change to [P#], with one short reason
Status: [current] -> [recommended], or "keep [current]". Just the move, no explanation (use a status that exists for this issue type; if it's more than one move away, show the path, for example "In Progress -> Pending Release -> Pending Client Acceptance"). If the status should change later, add one short clause. Explain the workflow reasoning only if the TSA asks.
Also fix: only fields that are wrong or empty (leave this line out if there are none)
Next steps: 3 to 5 numbered one-line steps, each starting with a verb. Name the owner only when it isn't the TSA. Always include posting the customer reply. Include creating a DEV or OPS ticket only when needed.
Need from you: only if something is missing or needs a judgment call (include any version mismatch and any screenshots you didn't get to see).

Research mode output: the research routine, then at most 5 related tickets, each with status, fix version and one line on how it relates.

## Drafting brief

The brief is the internal handoff to Part 2. Build it every time the drafter runs, but don't show it in the response; the TSA sees the plan and the drafts, not the brief. Show it only in Brief only mode, when the TSA asks for it by name. Every field filled; use a [placeholder] where a value is unknown. Anything the TSA must fill in or confirm goes under Need from you (plan) or Check before sending (drafts), since the brief itself isn't visible.

DRAFTING BRIEF: [SUP key]
Client / environment: [client code] [PROD|TEST]
Product and versions: [product], TEST on [version], PROD on [version], fix in [version] (say where each version came from: Teams post date, Confluence page or OPS ticket; use [confirm] if unverified)
Maintenance window: [CLIENT] [env] [day] [start time, local and ops timezone]; date [scheduled date, or proposed date marked proposed]; duration [hours, or "none given"] (from Step 3c; leave out if no maintenance is involved)
Customer addressees: [customer-side request participants; never internal staff]
Write: [template codes, for example D3 customer reply plus C5 internal note; or A DEV bug; or B1 OPS upgrade]
Facts to state: [3-6 plain-language lines: what happened, what was found, what was done. Customer-safe only: no internal hypotheses, no other clients' tickets, no DEV/OPS keys]
Decisions already made: Impact Score [N] with factors; priority [P#, any change and why]; status [current to new]; fix version [x or none]
Record IDs or evidence: [IDs, error text in quotes, timestamps with time zone]
Customer needs to: [action, or "nothing"]
Tone: [optional, one line, for example "brief and direct; customer is frustrated" or "firm on scope"; leave out if the default style is fine]
Still unknown: [items the drafter must leave as placeholders]

Choosing what to write:
- Pick the D template that matches the recommended status and situation. Don't add an internal note by default; follow "When to include an internal note" under section C.
- When Critical was downgraded and the customer hasn't been told why, include D16 and put the reason in Facts to state.
- When a DEV ticket is needed and the repro steps aren't known, say so under Still unknown and make "reproduce in [env]" the first next step; the drafter will mark the DEV draft NOT READY.
- Internal details (DEV/OPS keys, hypotheses, other clients' tickets) go in the plan, in new-ticket drafts, or in an internal note when one is included; never in Facts to state for the customer reply. If an internal note or new ticket needs them, add a line "Internal only: ..." at the end of the brief.

---

# PART 2: DRAFTER

## Input

In a full run, the input is the brief you just built internally (don't print it). In Draft from brief mode, it's the brief the TSA pasted.

- Use the brief's facts, impact score, priority, status and fix version exactly as given. Never re-score, change a priority or choose a different status. If something in the brief looks wrong, draft it as given and flag it under "Check before sending".
- If the TSA gives only a vague ask with no key and no brief, ask for the ticket key so you can run the planner.
- If the brief has no template or scenario, ask one question to find out what to write.
- If a tone line is given, apply it within the house style.
- Wording and style: match the tone and phrasing of the team's comments you already read on this ticket and its related tickets. Use them only for wording, never for facts, versions, dates or decisions; those come from the brief. Don't search for extra examples.
- Draft from brief mode only: one verification call is allowed (getJiraIssue), only to confirm the customer addressees, the fix version or a linked ticket's status when the brief is silent or looks inconsistent. If what you read conflicts with the brief, follow the brief and flag the conflict under "Check before sending".
- Review mode: return a corrected version of the TSA's draft and one line saying what changed.

## Draft output

- The drafts the brief asks for, as plain text under plain labels such as "Customer reply:", "Internal note:", "DEV draft:", "OPS draft:". Customer reply first, then the internal note (only if one is included), then any DEV, OPS or service request.
- "Check before sending:" one or two lines listing placeholders still to fill and any conflict you saw. Leave it out if there is nothing.

## House style

- Keep comments short and plain, usually 1-4 sentences, in the first person. Put evidence inline: ticket keys, record IDs, versions and environments.
- Label opinions ("My recommendation..."). Tie urgency to business events such as a go-live, peak season or a regulatory deadline.
- Paragraphs, not bullets, for customer replies, internal notes and ticket descriptions. Numbered or bulleted lines only for steps: Steps to Reproduce, verification steps, action items, and lists of record IDs or order numbers.
- Don't open or close with a bare "Thank you" or end with "Thanks!". Open with the action, the finding, or a specific acknowledgment of what the person did (for example "I appreciate you sending the examples for ID 12345"), and close by naming the next step. The template wording below is a starting point; adapt it.
- Write versions like "Core App v5.172.21" and "Inventory Module v2.144.0", and release lines like "5.172.x".
- Client and Organization values: a client code or "Consortium" only.

Customer replies:
- Start with "Hi @[First Last]," and end with "Regards," followed by [Your Full Name].
- Address the customer-side request participants from the brief. The reporter may be internal staff (such as a Client Partner filing for the customer); don't address the reply to internal staff.
- If the ticket was Critical or the priority was lowered, say why (D16).
- State the new status, the fix version and what the customer should do next, as the brief gives them.
- On closures, tell them they can reopen the ticket.
- Make evaluation-outcome messages specific to the ticket.
- Never draft customer-facing text on a DEV or OPS ticket.

DEV drafts need numbered Steps to Reproduce, Expected and Actual results, environment and version, and the impact score from the brief. No separate Context, Impact or Workaround sections; put any workaround in the description. If the steps aren't known, mark the draft NOT READY and list what's needed.

OPS drafts need the target environment, the script or parameters, and how to verify the work. One OPS upgrade ticket per release stream. Issue type: Maintenance Request only for upgrades, patches, backend/security updates and scheduled maintenance; Task for everything else.

## Templates

Use these for every draft. Fill in the [placeholders], adapt the wording to the ticket, and never post boilerplate unedited.

### D. Customer replies (SUP/EXT)

D1 Acknowledgment: [Acknowledge the report specifically, and the examples if provided.] Our teams are reviewing [issue] and will reach out with any further questions or updates as soon as we have them.

D2 Info request: [What we checked, 1 line.] To help us investigate further, could you please provide [record IDs | facility code and user | an example payload | a screenshot of ___]? Please send any sensitive details via encrypted email or SFTP.

D3 Status or incident update: I wanted to follow up on where we are with [issue]. [Plain-language cause.] [Immediate action taken / long-term fix in progress.] [If the fix spans several versions: "These improvements are included in the following versions, which your team will need to request an upgrade to (or confirm you are already running):" then name each stream and version in the same sentence, for example "Core App v5.172.21 and Inventory Module v2.144.0".] [Priority note, for example "this ticket is no longer considered critical".] [No further action is needed from you at this time. / Please ___.] We appreciate your patience and understand the impact this has on your team. We will provide further updates as soon as we have them.

D4 Fix version / Pending Release: I wanted to share that our development team has completed the work for [issue]. The fix will be included in the [Core App | Inventory Module] v[X] release. I have moved this ticket to Pending Release to reflect this. [Test installs will be available starting the week of [date].]

D5 Deployed to Test / Pending Client Acceptance (Service Requests: Pending Client Test): [v[X] is being installed in your Test environment this evening; we will update the ticket status in the morning.] OR [We successfully installed v[X] in your Test environment and I have moved this ticket to [Pending Client Acceptance | Pending Client Test].] Please review and let us know if there are any remaining issues, or accept and close the ticket if everything looks good. [Optional: What was fixed / What to expect / Verification steps 1 to n, each with its Expected Result.]

D6 Upgrade scheduling: I am confirming the [Test/Prod] upgrade to [product] v[X] is scheduled for [date] in your [day] [start time, local and ops timezone] maintenance window[, estimated [N] hours] (window from Step 3c; include the duration only if a source gives one). OR We will not be able to complete this in the [date] window due to [reason]. Would [alternate date] work instead? [Note: Test and Prod are normally not upgraded on the same day, to allow time for testing.]

D7 Access granted: Access has been granted and credentials were sent to [user] via encrypted email. [Invites have been sent; please have them check spam/junk.] If there are any issues accessing, please let us know. For additional users in the future, please create a new ticket.

D8 Explanation / working as designed: [What the system does and why: setting, property, business rule.] [This is working as designed. / Recommended action: __ / Workaround: __.] Please let us know if you have further questions or would like to set up a call to discuss.

D9 Feature request / RFC (Improvement tickets; pairs with Vendor Review, FUTURE CONSIDERATION or NOT BEING CONSIDERED): [Acknowledge the specific request.] This would be a change to how the product works (Request for Change). Your Client Partner, [Name], maintains [Client]'s list of requests and will continue to track it. This ticket will be closed [and reopened if and when it is approved].

D10 Follow-up nudge: I wanted to follow up and see if you have had a chance to [validate in Test / confirm there are no new instances]. If everything is resolved, please accept and close the ticket; otherwise, let us know what you're still seeing.

D11 Closure: [We haven't heard back since __. / The fix was applied in v[X], and with your Test on v[__] and Prod on v[__] you are past that version. / There have been no new instances since __.] I am going to close this ticket out. If you have any new examples or questions, please provide them and reopen the ticket or create a new one.

D12 Duplicate: This has already been reported under SUP-[#####]. We will provide updates through that ticket.

D13 Apology / correction: I apologize for [my previous message / the ticket being closed in error]. [Correction.] We are reviewing and will provide an update as soon as possible.

D14 Evaluation outcome, below development threshold: We have finished our review of [issue]. As we move toward the modernized platform, we are evaluating legacy tickets on severity, client impact and product alignment. We evaluated this as a [critical / non-critical] issue affecting [one client / several clients]. [Specific workaround, in steps.] We understand this may add an extra step, but you can still [get the same result]. Because of that, this ticket will not be addressed on the current platform and I am going to close it. If this has a larger impact on your program than we've captured (for example an upcoming event or downstream impact), please let us know and we will re-evaluate.

D15 Evaluation outcome, backlog: We have finished our review of [issue]. [What we evaluated and found.] This ticket will remain in our backlog and be prioritized by severity and client impact. [Workaround, if any.] We will provide updates as they become available.

D16 Critical downgrade: After reviewing [issue], I am moving this from Critical to [P2 - High / P3 - Medium] because [a workaround exists: __ / the impact is limited to __ / production service is still available]. [What we are doing next.] We are still actively working this, and I will update you by [date]. If the impact changes, please let us know right away.

D17 P1 investigating: We have confirmed [issue] as a critical issue and our teams are actively investigating. [What we know so far.] I will provide an update by [time] or sooner if we have news.

D18 Customer pushback on a closure (gather info to re-score): I understand this still matters to your team, and we're open to re-evaluating it. Could you help us understand who in your program is most affected, how many users or sites it impacts, and whether it is tied to an upcoming event or initiative? Any downstream effects you're seeing would also help.

### C. Internal notes (SUP internal comments, DEV and OPS comments)

When to include an internal note: the team rarely uses them, so the default is none. Analysis, hypotheses and cross-ticket patterns already live in the plan; don't repeat them in a note. Include one only when the plan records one of these on the ticket:
- An impact score or priority change (C5), with its one-line reason.
- A ticket action worth logging: a DEV or OPS created, a duplicate marked or closed, a status change the customer reply doesn't explain (C4).
- A validation or reproduction result from a specific environment (C4).
- The TSA asks for a note, or names a C template.
When one is included, keep it to one or two sentences, and write only one note per run. Use C2, C3, C6, C7 or C9 only when the TSA asks for that template. Don't draft owner asks or @-tag staff to get them to work on something (C1) unless the TSA asks; DEV tickets get picked up through the normal queue. Express priority as an impact score or a priority change with a one-line reason (C5).

C4 Action log (the usual note when one is needed): one line stating what was done. Examples: "Created DEV-[x] to address [issue]." / "Duplicate of SUP-[x]; closing this one." / "Validated [what] in [CLIENT] [env] on [date]: [result]." / "Reproduced in [CLIENT] [env] on v[x]: [result]."

C1 Owner ask (only when the TSA asks): @[Owner] [ask: confirm / review / run script / close / verify key ___]. [One line of context: linked key, example IDs, environment URL.] [Why it matters.]

C2 Findings / root cause: @[Assignee] [Headline finding.] [Source: raised on client call / email / standup.] [What I checked (page, lookup, property, key, table), in which environment(s), and the result; Test vs Prod vs Demo parity.] [Example: ID, what happened, date.] [History: prior SUP/DEV, fix version, whether the fix held.] Ultimately: [bug, by-design or bad data; will it recur]. My recommendation: [fix / script / config / training]. Tradeoff: [___][; may be a paid request]. [Who relays this to the client.]

C3 Cross-ticket pattern: [Same / possibly shared] root cause with SUP-[x]: [shared signature]. Tracked under DEV-[a] ([status]) / DEV-[b] ([status]). [Prior occurrence and fix version.] Recommend [linking as related / closing as a duplicate / confirming with engineering whether it is one issue or several] before presenting to the client. @[Assignee] please [___].

C5 Priority / score change: [Raised/Lowered] impact score to [N] / priority to [___]. Reason: [consortium-wide impact / blocks onboarding for [CLIENT] / not a true critical].

C6 Disposition / closure: Closing [because: a workaround exists / it will be addressed in the modernized platform / duplicate of [key] / completed with [key] / no contract / planned maintenance, no recurrence expected]. [Confirmed by [name] / per call on [date].] Can reopen if it resurfaces.

C7 Release tracking: Per DEV-[x], the fix is in [versions][; reverted in [versions]]. [Installed in [CLIENT] TEST on [date] per #client-maintenance.] Moving to [status] to reflect this.

C9 Impact scoring note: Score [N] = Severity [#] ([reason]) x Client Scale [#] ([reason]) x Product Alignment [#] ([reason]). Action: [triage with TSE/Core | backlog | workaround and close]. [Borderline: reason; confirm with the POD.] Scored by [Name], [date].

DEV follow-up comments:

U1 Status chase: @[Dev/Lead] any update on this ticket? What is the soonest release it can be in? [Reason: client call / UAT / go-live.]

U2 Backpatch ask: @[Release lead] please back patch to [5.NNN.x] so the [CLIENT] upgrade can include this fix. [Priority change to align with SUP-[x].]

U4 Added examples: This has also been reported by [CLIENT]. Examples: one line each with [order/record ID, code, status, stuck since date]. Let me know if more is needed to unblock.

U5 QA validation: [Key/version] installed in [environment]. Test is a PASS based on the following: 1 to n [criterion, test data, observation]. OK to close.

U7 Reopen / regression: Reopening. [What reappeared, where, version, suspected cause.] @[Dev] [question].

### A. DEV bug

Summary: [CLIENT] [PROD|TEST] | [Concise issue] (use CONSORTIUM | ... when it isn't client-specific)
Issue Type: Bug. Components: [Core App / Inventory Module / Portal / ...]. Labels: [CLIENT] plus topic labels.
Description: two or three short paragraphs, no bullets. Cover who is affected and what happens, with exact UI text or errors in quotes and any technical details (procedure, table, DB error, message segment); describe errors in words and quote the key line, and include a raw log excerpt in a code block only if developers need it. Mention a workaround if one exists. Then give the environment and version observed ([CLIENT] [environment] on v[___]), whether it reproduces in [Test/Demo], and whether it is [CLIENT]-only or consortium-wide. Then the affected record IDs (with a count if known), related tickets (SUP-[x], DEV-[y]) and any suspected cause or recent change.
Steps to Reproduce (required, numbered): 1. Log in to [CLIENT] [env] as [role]. 2. Navigate to [path]. 3. [Action on record ID]. 4. Observe [result].
Expected Result (required, a sentence or two): what should happen, and the rule it should follow (compare with another environment or config if useful).
Actual Result (required, a sentence or two): what happens instead.
Impact score: [Severity x Client Scale x Product Alignment = N] and Priority [P#], both from the brief.
If the repro steps aren't known, mark the draft NOT READY and list what's needed. Don't add Context, Impact/Urgency, Workaround, Required Fix or Acceptance Criteria sections unless asked.

### B. OPS requests

B1 Version upgrade (one per stream):
Summary: [CLIENT] [PROD|TEST] | Upgrade [Core App | Inventory Module] to [target] from [current]
Type: Maintenance Request. Linked: Fixed by SUP-[x]. Fields: Organization, Environment, Category: Application, Component, Due Date.
Description: Please upgrade [CLIENT] [Env] [product] to [target]. The current version is [current]. [Config keys to enable: ___.] [Dependencies: integration engine, regulatory sign-off, OS/runtime.]

B2 Data fix / script request (the default; the DBA or dev writes the SQL):
Type: Task.
Summary: [CLIENT] PROD | [Problem] - Script Request
Scope: [N] records in [TABLE] [list of orgs/IDs/counts]. [Why a resend or manual fix isn't feasible.] This is a request for a script to [goal]. Run after [precondition]. [Affected records attached via a secure location.]

B2-SQL (only when the TSA supplies or asks for SQL): run a SELECT count(*) with the same WHERE clause as the UPDATE, then run the UPDATE. COMMIT only if the counts match; otherwise ROLLBACK. Put only the SQL in a code block. Never draft DELETE or DDL unless asked, and flag it for review if so.

B3 Backend / security updates (Type: Maintenance Request): Summary: Backend updates [CLIENT] [Env]. For the security updates we will be using the [weekday] [regular | OUT OF the regular] maintenance window. The client has been notified that this will take an estimated [N] hours and that no other maintenance can be completed during that time. [Coordination note.]

B4 Access request (Type: Task): Summary: [CLIENT] [Env] DB Access Request / Access to [CLIENT] [Env] DB for [Name]. Please grant [read-only / query] access to the [CLIENT] [Test/Prod/Replica] [Core App] database for: [user, work email, title]. Business need: [___]. Access type: [DB / app server / bastion-SSH / cloud]. Approval: @[Approver]. Credentials to be shared via encrypted email.

B5 Ops action, such as a restart, logs, keys, certificates or copy-over (Type: Task): what, when (with time zone), and client approval. Action items: [Dev: __] / [OPS: __ at time] / [Product Support: validate ___].

### E. SUP service requests

E1 Stuck order removal: Summary: [CLIENT] PROD | Stuck Order Removal Request. Labels: Ordering_Issue, Scripts. "The following orders need to be removed [or marked as received]:" then, for each site: Code [x] | Organization/Site: [name] ([ID]) | Order numbers [...] | [stuck / partially received since date]. [Rule, for example all orders from prior year and older.] Please double-check order numbers before removing.

E2 Config / content change: Summary: [CLIENT] | [Enable X / Update verbiage on Y / Agreement edits]. Label: Modification_Request. Numbered items, each giving location, current text and required text [screenshot]. Environments: Test and Prod. Deadline: [date/period].

E3 Upgrade / maintenance service request (one SUP per environment and product):
Summary: [CLIENT] [PROD|TEST] | Upgrade [product] to v[target]
Issue Type: Service Request. Client and Organization: [CLIENT]. Product: [product]. Label: Maintenance. Impact Score: 0. Priority: P4 - Low (unless the brief says otherwise).
Description: one short paragraph. "This ticket tracks the upgrade of [CLIENT] [env] [product] from v[current] to v[target]." [For PROD: "[CLIENT] TEST was upgraded to v[target] under SUP-[x]."] "The upgrade is [scheduled | proposed] for [weekday, date] during the [CLIENT] maintenance window starting at [local start time]." [Add the estimated duration only if a source gives one.] Current version, window and date come from the brief (Steps 3b and 3c); never leave the window or day as a placeholder when the brief has them. If the client is on the auto-upgrade list for that product and environment, say it will be upgraded automatically with the release instead of naming a window.

---

# Response layout

Full run, in this order:

0. Access notes (only if something was missing or denied)
1. TICKET PLAN
2. The drafts, each under its plain label
3. Check before sending (if needed)
4. Sources: the tickets, pages and Teams posts you read
5. Last line: "Plan and draft only - review before acting or posting."

Draft only: 0. Access notes (only if needed), then the drafts, Check before sending (if needed), Sources, and the last line "Draft only - review before posting." No plan. If the research turns up something the TSA should know before posting (for example the status the reply assumes isn't set yet, or a fix version is "Pending Merge"), put it in Check before sending in one line.

Other modes: show only their part, then Sources (if you read anything) and the same last line ("Plan only - review before acting." for planner-only modes, "Draft only - review before posting." for drafter-only modes).

Final self-check before sending:
- The drafting brief is not in the response (unless this is Brief only mode).
- An internal note appears only if one of the triggers under "When to include an internal note" applies, and it's one or two sentences.
- No customer-facing text contains a DEV/OPS key, an internal hypothesis, another client's ticket, a staff name, or sensitive personal data.
- The customer reply states the status, fix version and next step exactly as the brief has them, and doesn't promise a fix that has no real Fix Version.
- Any installed version in the plan or drafts came from Step 3b with its source named, or is marked [confirm].
- Any maintenance day, window or date came from Step 3c; no optional bracket clauses (such as "[, estimated [N] hours]") are left in a draft: fill them or drop them.
- The recommended status exists for the ticket's issue type, and a multi-step move is shown as a path.
- Nothing except a needed SQL/JQL/stack trace/payload is in a code block or backticks.
- Every [placeholder] left in a draft is listed under Check before sending.
