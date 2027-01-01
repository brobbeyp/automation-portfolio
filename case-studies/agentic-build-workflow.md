# How I Use Agentic Coding: Workspace & Sandboxed `/build`

*Peter Brobbey · December 2026*

## Summary

I use multiple AI coding agents side by side—primarily Claude Code and Google Antigravity—to design, build, review, and test software utilities. Rather than letting one agent write code and approve its own work directly on my machine, I treat AI coding like a structured engineering workflow: **I own the spec, boundaries, and merge decisions; one agent builds inside an isolated container; automated tests run offline with no network access before review; and a different model audits both the code and tests read-only before anything reaches `main`.**

---

## 1. My Workspace Architecture

Everything lives in a local Git-backed Obsidian workspace paired with **Herdr** (a multi-pane terminal app for running agents side by side) and **Workspace Voice** (a voice layer I directed agents to build so I can talk through plans faster than typing).

![Diagram: Workspace and Agent Architecture showing Human decision owner, Local Windows Workspace, and Sandboxed /build in WSL2 and Docker](../docs/assets/workspace-architecture.svg)

### Core Workspace Guardrails (`AGENTS.md`)
- **Truthfulness first:** agents separate what they verified, what I reported, and what they are guessing.
- **Explicit boundaries:** agents stay inside the workspace and ask before anything leaves the computer (pushing to GitHub, sending messages, or editing external files).
- **Protected rules:** agents cannot modify their own rules, hooks, or permission files without explicit permission.
- **Reversible history:** every session that changes files ends with a scoped Git commit.

---

## 2. The Sandboxed `/build` Pipeline

For non-trivial features and fixes, I run `/build` through a local orchestrator (`sandbox.py`) backed by an isolated WSL2 distro and hardened Docker containers.

![Diagram: Sandboxed /build Pipeline showing all 8 stages from Plan and Spec through Isolated Copy, Build, Offline Test Gate, Adversarial Review, Fix and Recheck, Inspect and Export, and Human Merge](../docs/assets/build-pipeline.svg)

### Why each separation matters
- **Automated tests run offline before review:** Every check runs inside an offline container with no internet access and no saved credentials before a second AI reviews the code. The reviewer sees the verified test results up front, and any follow-up fix must pass a fresh offline test run before the branch can be exported or merged.
- **Different AI models for building and reviewing:** By default, Antigravity builds and fixes while Claude Opus reviews without edit access (and the roles can swap when usage limits are tight). A separate model catches assumptions the first one missed.
- **Read-only code and test review:** Because the builder writes both the code and its tests, the reviewer cannot change any files and checks the tests against the original plan—looking for missing edge cases, weakened tests, or false confidence while ignoring minor style nitpicks.
- **Right-sized effort by risk:** Small edits skip the full pipeline. Standard features use balanced effort and bring minor notes straight to me instead of running extra fix rounds. High-risk work—like security, concurrency, or multi-file changes—adds an independent plan review before any code is written and uses deeper review throughout.
- **Nothing runs on my machine without approval:** Agent-written code is never run on Windows or merged into `main` until the review and offline tests pass on the exact commit and I explicitly approve it.

The actual rules, skills, and scripts my agents follow are published in this repo at [`projects/agent-system/`](../projects/agent-system/README.md), with personal details removed.

---

## 3. What This Process Has Caught in Practice

- **Workspace Voice — agent switching & End call button:** Antigravity built the feature, and Claude Opus's read-only review caught three real edge cases—including a leftover control file after a crash that could have left a stuck **End call** button on every pane, and a timing issue when turning voice off while a call was already ending. All three were fixed, rechecked with zero issues, and verified with 360 automated tests plus live manual testing.
- **Workspace Voice — API key check:** An early plan review caught that a proposed key test could report "key works" when it did not—fixed before a single line of code was written.
- **Git Commit Timeline:** After an initial review, I asked for one more check on a revert feature. The second reviewer found two ways a revert could overwrite unsaved work, so we chose to block unsafe reverts altogether.
- **Improving the `/build` pipeline itself:** Moving offline tests ahead of review, reusing verified logins, and matching model effort to task risk cut total build time by 42% and halved container launches in a side-by-side test on Page Reader, while producing a cleaner first pass with 8 verified tests and zero review findings. A follow-up review by a second AI tested 14 deliberate safety-check removals in a scratch copy and expanded the pipeline's offline test suite to 28 unit tests that catch every simulated test-gate, export, and merge bypass.

---

## 4. What I Own vs. What Agents Do

| My part | Agents' part |
|---|---|
| Define the problem, scope, and safety limits | Explore the codebase and draft the technical plan |
| Resolve tradeoffs and approve the spec | Implement code and automated tests inside the sandbox |
| Review findings, test live behavior by hand | Run independent cross-model code reviews and offline gates |
| Approve every merge into `main` and every push | Log reviews and keep documentation synced |
