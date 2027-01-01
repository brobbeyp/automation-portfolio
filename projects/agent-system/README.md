# The Agent System: Rules, Skills, and Scripts

The working files behind the [How I Use Agentic Coding case study](../../case-studies/agentic-build-workflow.md): the rulebook, agent skills, and tools I use every day to direct several AI coding agents (Claude Code, Antigravity, Codex) over one Git-backed Obsidian workspace.

These are not demos. They are the actual rules and scripts my agents follow, published with personal details removed. Start with [`AGENTS.md`](AGENTS.md) — everything else defers to it.

## How the pieces fit

| Piece | What it does |
|---|---|
| [`AGENTS.md`](AGENTS.md) | The rulebook every agent reads first: be truthful, stay in scope, delete only what can be recovered, never change the rules without my permission, and end every session with a scoped commit. |
| [`skills/build/SKILL.md`](skills/build/SKILL.md) | The sandboxed `/build` loop: I approve the plan, one model builds in a hardened container, tests run offline with no network, a different model reviews read-only, and then I get exactly one question — merge? |
| [`Agents/Rules/Orchestrator.md`](Agents/Rules/Orchestrator.md) + [`skills/orchestrate/SKILL.md`](skills/orchestrate/SKILL.md) | How queued work gets collected, delegated with self-contained briefs, checked file by file, and turned into a short briefing. |
| [`skills/herdr/SKILL.md`](skills/herdr/SKILL.md) | How the lead agent starts, steers, and collects helper agents running in live terminals I can watch and take over. |
| [`Agents/Rules/Git workflow.md`](Agents/Rules/Git%20workflow.md) | Commit discipline: stage only what changed, record the session in the commit message, undo safely. |
| [`Agents/Scripts/`](Agents/Scripts/) | The tools the system runs on, listed below. |

## The scripts

- **[`sandbox.py`](Agents/Scripts/sandbox.py)** (~97 KB; its tests ~44 KB) — the `/build` engine. Hardened Docker containers in an isolated WSL2 distro; filtered network egress so a build can only reach the model it needs; container output wrapped and marked as untrusted data; an offline `--network=none` test gate that must pass before any review is spent; a throwaway export container. The tests include simulated bypasses of the test gate, export, and merge.
- **[`orchestrator-preflight.py`](Agents/Scripts/orchestrator-preflight.py)** (+ tests) — a zero-token Python pass that scans the vault and inbox for open agent work before any model is called, so an empty morning costs nothing and a busy morning skips the search.
- **[`run-orchestrator.ps1`](Agents/Scripts/run-orchestrator.ps1)** — the scheduled unattended run (currently paused — see Orchestrator.md): a fixed tool allowlist (nothing gets prompted), and it commits only the files the run itself changed.
- **[`vault-lint.py`](Agents/Scripts/vault-lint.py)** (+ tests) and **[`workspace-status.py`](Agents/Scripts/workspace-status.py)** (+ tests) — read-only, zero-token health checks: broken links, missing note metadata, leftover worktrees, and a compact status digest.
- **[`rules-alarm.py`](Agents/Scripts/rules-alarm.py)** — hashes the protected rules files and reports any change to me the next time an agent runs, whatever caused it. It cannot block a change; the point is that a silent rules edit never goes unnoticed.

All the Python scripts use only the standard library. The utility scripts and all four test suites run completely offline; `sandbox.py`'s model stages and `run-orchestrator.ps1` call agent CLIs over the network, and only when there is work to do.

## What I own vs. what agents did

Same split as the case study: I wrote the rules, the workflows, and the briefs; AI coding agents built and checked parts of the code under my direction; every change gets reviewed and I approve every merge. The case study's "What This Process Has Caught in Practice" section shows the pipeline finding real bugs.

## What is not here

- Personal notes, daily notes, logs, memory, and agent permission settings are excluded — they are not engineering evidence.
- Personal paths (home directory, Python and tool install locations) are generalized; one employer/client name was removed from the folder map and one personal-folder reference was generalized.
- A few test-fixture strings that mirrored real personal notes — a paycheck reminder, a trip, a medical appointment, a savings goal, an event note — were generalized; the dates and test mechanics are unchanged.
- Two references to an older review script (since archived) were updated to the current `sandbox.py` review pipeline.
- The herdr skill's generated command manual is omitted: it is third-party tool documentation, not my work.
- `run-orchestrator.ps1` also refreshes a personal dashboard helper that is not published here; the script skips it cleanly when it is missing.
- These files assume my workspace layout (the folders in `AGENTS.md`). They are evidence of a working system, not installable packages.

## Source map

Every file above is a copy of a file from my live workspace. SHA-256 hashes and treatments are recorded in the repo's [SOURCE_MANIFEST.json](../../SOURCE_MANIFEST.json).

| Published here | Source in my workspace | Treatment |
|---|---|---|
| `AGENTS.md` | `AGENTS.md` | scrubbed (client name, personal-folder reference, one stale reference) |
| `skills/build/SKILL.md` | `.agents/skills/build/SKILL.md` | scrubbed (personal paths) |
| `skills/orchestrate/SKILL.md` | `.claude/skills/orchestrate/SKILL.md` | unchanged |
| `skills/herdr/SKILL.md` | `.claude/skills/herdr/SKILL.md` | scrubbed (install paths, one stale reference, generated-manual mention) |
| `Agents/Rules/Orchestrator.md` | `Agents/Rules/Orchestrator.md` | unchanged |
| `Agents/Rules/Git workflow.md` | `Agents/Rules/Git workflow.md` | unchanged |
| `Agents/Scripts/sandbox.py`, `test_sandbox.py`, `orchestrator-preflight.py`, `vault-lint.py`, `test_vault_lint.py`, `workspace-status.py`, `test_workspace_status.py`, `rules-alarm.py` | same names under `Agents/Scripts/` | unchanged |
| `Agents/Scripts/test_orchestrator_preflight.py` | same name under `Agents/Scripts/` | scrubbed (personal fixture strings generalized) |
| `Agents/Scripts/run-orchestrator.ps1` | `Agents/Scripts/run-orchestrator.ps1` | scrubbed (workspace and install paths) |
