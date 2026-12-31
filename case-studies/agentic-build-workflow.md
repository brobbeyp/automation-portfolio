# How I Use Agentic Coding: Workspace & Sandboxed `/build`

*Peter Brobbey · December 2026*

## Summary

I use multiple AI coding agents side by side—primarily Claude Code and Google Antigravity—to design, build, review, and test software utilities. Rather than letting one agent write code and approve its own work directly on my machine, I treat AI coding like a structured engineering workflow: **I own the spec, boundaries, and merge decisions; one agent builds inside an isolated container; a different model reviews the diff read-only; and automated gates run with no network access before anything reaches `main`.**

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

For non-trivial features and fixes, I run `/build` through a local orchestrator (`sandbox.py`) backed by an isolated WSL2 distro (`automount=false`, `interop=false`) and hardened Docker containers.

![Diagram: Sandboxed /build Pipeline showing all 8 stages from Plan and Spec through Isolated Copy, Build Container, Cross-Model Read-Only Review, Fix and Recheck, Offline Test Gate, Diff and Export, and Human Merge](../docs/assets/build-pipeline.svg)

### Why each separation matters
- **Different models for building vs. reviewing:** By default, Antigravity builds and fixes while Claude Opus reviews read-only (and roles can swap when quotas are tight). A separate model catches assumptions the builder missed.
- **Read-only review (`:ro`):** The reviewer cannot silently edit code or weaken tests to make a check pass.
- **Offline test gate (`--network=none`):** Tests run with zero internet access and zero credentials, proving the suite works with offline stand-ins and doesn't leak data.
- **No unapproved execution on the host:** Agent-written code is never run on Windows or merged into `main` until the review and gate pass and I explicitly say yes.
- **Risk tiers:** Small edits don't go through heavy ceremony (`Tiny`); standard features get one review plus a targeted recheck on non-trivial fixes (`Normal`); security, concurrency, or multi-file work gets extra scrutiny (`Risky`).

---

## 3. What This Process Has Caught in Practice

- **Workspace Voice — agent switching & End call button:** Antigravity built the feature; Claude Opus's read-only review caught 3 real edge cases—including a stale control file after a crash that would have left a stuck **End call** button on every pane, and a status race when turning agent voice off while a call was already stopping. All three were fixed, rechecked with zero findings, and verified across 360 automated tests plus live manual testing.
- **Workspace Voice — API key check:** An early spec review caught that a proposed key test could report "key works" when it didn't—fixed before a single line of code was written.
- **Git Commit Timeline:** After an initial review, I requested one more check on a revert feature; the second reviewer found two ways a revert could overwrite unsaved work, so we chose to refuse unsafe reverts altogether.

---

## 4. What I Own vs. What Agents Do

| My part | Agents' part |
|---|---|
| Define the problem, scope, and safety limits | Explore the codebase and draft the technical plan |
| Resolve tradeoffs and approve the spec | Implement code and automated tests inside the sandbox |
| Review findings, test live behavior by hand | Run independent cross-model code reviews and offline gates |
| Approve every merge into `main` and every push | Log reviews and keep documentation synced |
