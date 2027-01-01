---
name: orchestrate
description: Run Peter's workspace orchestrator. Finds open agent work (#agent task lines and Agent Task notes in 00 Inbox with status todo), delegates it, checks it, commits it, and gives a briefing. Use when Peter says "orchestrate", "run the orchestrator", "do the agent tasks", "check my inbox", or "/orchestrate".
---

Follow `Agents/Rules/Orchestrator.md` in the Workspace, with `AGENTS.md` taking precedence.

Notes for each tool:
- For built-in helpers, use the `Agent` tool in Claude Code or `invoke_subagent` in Antigravity. Run independent ones in parallel, and use a cheaper model for simple reading and summarising.
- Commit with the first line `<agent>: orchestrator YYYY-MM-DD`, using your own name (`claude`, `antigravity`, `codex`).
