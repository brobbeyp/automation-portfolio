---
tags:
  - workspace
  - agents
---
# Orchestrator

How an agent works through Peter's queued agent tasks and gives a short briefing. Peter starts it by asking (for example `/orchestrate` in Claude Code). `AGENTS.md` wins over this note; if they conflict, follow `AGENTS.md` and say so.

## Scheduled runs: off

Peter turned off the daily 9am run on December 31, 2026 and uses `/assistant` for reminders and for keeping his notes current. Nothing runs unattended, and no briefing note is written. The Windows task "Workspace Orchestrator" is disabled, not deleted. Turn it back on only if Peter asks, and first restore this section's rules for unattended runs from git (`git show b18cc4b:Agents/Rules/Orchestrator.md`).

## 1. Orient

Read `Current Focus.md`, `03 Areas/Personal/Life Dashboard.md`, and today's daily note (America/New_York) if it exists. Check recent daily notes only to settle dates, progress, or conflicts.

Run `git status` and follow `Agents/Rules/Git workflow.md`.

## 2. Collect the queue

- **Tagged requests:** actionable `#agent` requests in unchecked task lines or prose. Skip empty placeholders, quotations, examples, finished or cancelled requests, `Templates/`, `Agents/`, rules files, and archived notes. Check the surrounding text for an earlier resolution before treating prose as pending. A request to remind Peter goes in the briefing; it does not authorize sending anything. A reminder whose date has passed has expired: skip it and don't report it, unless Peter asked to be reminded until it's done and its box is still unchecked.
- **Agent Task notes:** files in `00 Inbox/` with `type: agent-task` and `status: todo`.

If the queue is empty, skip to the briefing.

## 3. Plan

Show Peter a short table: each task, its source (note and line), what you'll do, and who does it.

- **Me:** quick tasks (one note, a few files).
- **Helper:** tasks needing wide reading or research, or independent of the others.
- **Peter:** anything outside the computer (sending, posting, buying, pushing, booking) or a decision only he can make. Write down what he needs to do.

Ask when scope is unclear. Set each Agent Task note you start to `status: doing`.

## 4. Delegate

In an interactive run inside Herdr, start helpers in their own terminals with `hc` (see the `herdr` skill), so Peter can watch them. Otherwise, use your tool's built-in helpers (Claude Code's Agent tool).

A helper sees nothing of your session, so its brief must stand alone:

1. The task in Peter's words, and what "done" looks like.
2. Only the context it needs: relevant lines of Current Focus and links to specific notes. Never "read the whole vault". Give each helper its own files; no two helpers change the same file.
3. Where output goes: normally a new note in `00 Inbox/`, with plain-word file name and YAML properties.
4. The rules: don't invent facts; change nothing outside Workspace; follow the delete rule in `AGENTS.md` (rule 3); never overwrite a file it didn't create; don't edit daily notes or Peter's writing; nothing outside the computer; in `Code/`, use a branch and don't push; don't start other agents; don't commit.
5. What to return: paths created or changed, a two-line summary, and anything it couldn't do or verify.

## 5. Check every result

Don't trust a helper's summary. Open each file, confirm it exists and does the job, and check that claims come from vault notes or are marked as guesses. Use `git diff` to confirm only intended files changed. If a result fails, send it back once with the problem stated; if it fails again, leave the task open and say why.

## 6. Close out

- **Task line:** change `- [ ]` to `- [x]` and add ` → [[Output Note]]` at the end. Change nothing else on the line.
- **Agent Task note:** set `status: done` and fill in `## Result` with what was done, links, and anything left open.
- **Prose requests:** leave Peter's text as it is; report the outcome in the briefing.
- Tasks for Peter stay unchecked.

Commit as described in `Agents/Rules/Git workflow.md`, with the first line `<agent>: orchestrator YYYY-MM-DD`.

## 7. Briefing

Run `python Agents/Scripts/orchestrator-preflight.py --print` for dated reminders and a staleness check. Then give Peter two short sections in chat, even when the queue was empty:

1. **Week at a glance.** Important active priorities, dated progress, upcoming milestones or decisions, and agent-task outcomes.
2. **Needs attention.** Urgent, due-today, or overdue items that may have slipped, with timing and the next action. Say so when nothing qualifies.

When a note asks for a reminder, list it under "Week at a glance" from seven days before its date, then under "Needs attention" from that date. If Peter asked to be reminded until it's done, repeat it until its box is checked.

Use dated evidence to tell apart completed, in-progress, pending, paused, and unconfirmed items. An unchecked box, a missing note, or an old review alone doesn't show missed work. Respect explicit pauses and later decisions. Suggest Current Focus changes only when something you saw makes it out of date; don't make them.
