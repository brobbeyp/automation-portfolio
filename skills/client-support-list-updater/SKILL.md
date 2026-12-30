---
name: "client-support-list-updater"
description: "Weekly update of a client's SUP support list sheet from Jira: status, days open, support notes (old note kept as a comment), release versions on PCA/Closed notes, work bucket, row colour, missing fields, then sort and verify."
---

## When to use
Use this when the user asks to update, refresh or re-run the weekly client support list, or invokes `/client-support-list-updater`. The workbook has a sheet named like `"Updated list MM_DD_support"`.

## Sheet layout
Columns: A Priority, B Ticket (`SUP-xxxxx`, hyperlinked), C Status, D Ticket Type, E Creation Date, F Days_Open, G Category, H Ticket_Class, I Work Bucket, J Support note. Header row 1 is navy (`#002060`) with white bold text. The colour legend sits near column L/M. Leave the "Prioritized Tickets" helper in column AA alone. Jira site: `<your-site>.atlassian.net`.

## Steps

### 1. Confirm scope
- Ask the user for the sheet name and the date of the last run if they're unclear. Use the active sheet if it matches the pattern.
- Read `A1:J(last row)`. Note keys with non-breaking hyphens (`U+2011`) and normalise them when matching.
- Scope = every row whose Status (`C`) is not `"Closed"`.
- Done when: you have a `row -> key` list for every open ticket.

### 2. Pull Jira
- Use `searchJiraIssuesUsingJql` with `key in (...)` in batches of about 8-10 and fields `["status","created","updated","priority","issuetype","summary"]`.
- For tickets updated since the last run, fetch fields `["comment"]` in batches of about 7, and summarise the newest comments. Comment payloads are large, so keep batches small.
- Done when: every open key has a status and created date, and changed tickets have their latest comments read.

### 3. Decide each row
- **Status (C):** the exact Jira status. If Jira says Closed, set `C` to `Closed`, `I` to `"Z Closed"` and fill `#DAF2D0`.
- **Days_Open (F):** today minus the Jira created date, entered as a fixed number (not a formula). Fill a blank Creation Date (`E`) from Jira.
- **Support note (J):** only if there's Jira activity since the last run. Write a short, dated summary of the current state and next step (e.g. `"12/16: Client contact passed in Test. Awaiting Prod upgrade."`). Use actual dates, not relative ones. Internal refs (`DEV-xxxxx`) and missed releases are acceptable.
- **Work Bucket (I) and fill across A:J:**
  - `Change Control`: contract or leadership items, `#FFFF00`.
  - `Dev Roadmap`: In Development Queue or In Progress dev with no release, `#8ED973`.
  - `Dev Roadmap - Upcoming Release`: Pending Release, or a target release not yet shipped, `#8ED973`. If that release already reached Client Test without the fix, move the ticket to `Dev Roadmap`.
  - `Other - Vendor`: internal research, data work, config or Prod installs. Use `#8ED973` if support/ops is actively working it, `#F2CEEF` if it's waiting on internal input or a third party.
  - `Requires Client input`: PCA or Waiting for Customer where the client must test, validate or respond, `#CAEDFB`.
  - `Z Closed`: `#DAF2D0`.
- **Blank A/D/G/H on any row:** Priority P1/P2/P3 -> 1/2/3. Ticket Type and Category use existing column values; use `"Integration"`, never `"INT"`. Ticket_Class: Bug -> `"Bug Fix"`; otherwise the Jira type (Service Request, Incident, Improvement). For blanks, propose the values in a table and wait for the user's approval before writing.

### 4. Release versions on Pending Client Acceptance and Closed notes
Every row whose Status is Pending Client Acceptance or Closed must have a support note that starts with the release version (if there was a code fix) or says why there's no version.
- Fetch `fixVersions` and `resolutiondate` for these keys with `searchJiraIssuesUsingJql`, view `"evidence"`, fields `["fixVersions","resolutiondate"]`, no comments (about 40 keys per call).
- Note format:
  - Code fix: `"<Product> <version> – <current state>."` List several versions with `" / "` (e.g. `"Core App 5.174.0 / 5.179.0 – Closed 12/10."`). Normalize product stream labels consistently (e.g. `Core App`, `Inventory Module`, `Forecasting Module`).
  - Closed with a blank or out-of-date note: `"<version> – Closed M/D."` using the resolution date.
  - No code fix: start with `"No code fix (<reason>)"` or `"No release (<reason>)"`, e.g. a configuration change, data correction or backfill, database key change, service request or incident, a duplicate of another `SUP` ticket (name it), or a product decision not to change anything. Then add `"Closed M/D."`
  - Version not on `SUP`: if the `SUP` ticket has no `fixVersions`, check linked issues (`issue in linkedIssues(SUP-xxxxx)`) and any `DEV` or `SUP` ticket named in comments, and use that ticket's `fixVersions` (e.g. `"Core App 5.172.5 / 5.173.0 – Fixed by DEV-20001 …"`). A version taken from comments is also acceptable.
  - Still unknown: don't write a placeholder. List those rows for the user (row, ticket, type, category, closed date), read their comments, and propose notes in a table. Write them only after the user approves.
- Bolding only part of a cell isn't possible here, so the version goes at the start of the note instead of being bolded.
- Keep the old note: if the cell had text, put `"Updated MM/DD/YYYY (release version added). Previous note: <old>"` at the top of the cell's comment.
- Done when: no PCA or Closed row lacks a version or a no-code-fix reason, and every replaced note has its comment.

### 5. Write
- Write values and fills first, in their own `execute_office_js` call. Do NOT combine them with note edits: a combined write throws `GeneralException`.
- Then handle the comments. Use `worksheet.notes`: load items/content and `getLocation()` addresses. If the `J` cell already has a note, put `"Updated MM/DD/YYYY from Jira. Previous note: <old text>"` plus a blank line at the top of its content. Otherwise call `notes.add("J<row>", text)`. Call `sync` after each note, catch errors, and retry any failed cell by deleting the note and re-adding the combined text.
- Before each write, check that column `B` on the target row matches the expected key.
- Done when: every changed `J` cell has a note that begins with the new `"Updated ..."` line.

### 6. Clean-up and formatting
- Remove duplicate tickets and out-of-scope client tickets, after confirming with the user.
- Any row missing formatting gets: Aptos Narrow 11, vertical Top, A-I centred, J left-aligned, wrap on C:J, E `"d-mmm"`, F `"0"`, and B hyperlinked to `https://<your-site>.atlassian.net/servicedesk/customer/portal/<portal-id>/SUP-xxxxx` with font `#0563C1` and single underline.
- Sorting: if a filter is active, save its criteria first. Then call `autoFilter.remove()`, sort `A1:J(last)` by column `I` ascending (key index 8, header row true), re-apply the filter on `I1:J(last+85)` with any saved criteria, and autofit rows `A1:J(last)`. Deleting rows also fails while a filter is applied, so remove the filter first.
- Done when: column `I` is sorted ascending and the filter is back.

### 7. Verify, then report
- Read back: `C` and `I` match the plan, each row has one fill colour across `A:J`, every changed note has a comment, PCA and Closed notes start with a version or a no-code-fix reason, alignment is consistent, there are no duplicate keys, and the ticket count is as expected.
- Report briefly as short release notes: status changes, newly closed tickets, bucket moves, new notes, release versions added, items needing the user's decision (unclear bucket, Jira status vs comment conflicts, unknown versions), and anything you didn't verify.
