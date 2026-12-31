# How I Use Agentic Coding: Workspace & Sandboxed `/build`

*Peter Brobbey · December 2026*

## Summary

I use multiple AI coding agents side by side—primarily Claude Code and Google Antigravity—to design, build, review, and test software utilities. Rather than letting one agent write code and approve its own work directly on my machine, I treat AI coding like a structured engineering workflow: **I own the spec, boundaries, and merge decisions; one agent builds inside an isolated container; a different model reviews the diff read-only; and automated gates run with no network access before anything reaches `main`.**

---

## 1. My Workspace Architecture

Everything lives in a local Git-backed Obsidian workspace paired with **Herdr** (a multi-pane terminal app for running agents side by side) and **Workspace Voice** (a voice layer I directed agents to build so I can talk through plans faster than typing).

```mermaid
%%{init: {'flowchart': {'nodeSpacing': 18, 'rankSpacing': 50, 'padding': 14, 'curve': 'basis'}}}%%
flowchart LR
    U["<b>Human (Decision Owner)</b><hr/>Sets goals &amp; limits<br/>Approves specs, merges &amp; pushes"]

    subgraph Hub["Local Workspace (Windows)"]
        direction TB
        W["<b>Obsidian Vault + AGENTS.md</b><hr/>Plain Markdown notes, rules &amp; logs<br/>Every session committed to Git"]
        H["<b>Herdr + Workspace Voice</b><hr/>Multiple agents side by side<br/>Voice planning; manual approvals only"]
        L["<b>Lead Agent</b><hr/>Plans with me &amp; drives sandbox.py<br/>Never merges or pushes unasked"]
    end

    S["<b>Sandboxed /build (WSL2 + Docker)</b><hr/>Isolated build, cross-model review,<br/>offline test gate &amp; export"]

    U --> H --> L
    W -.->|"Shared rules &amp; context"| L
    L -->|"Approved spec"| S
    S -->|"Diff, gate &amp; review report"| U

    classDef human fill:#064e3b,stroke:#10b981,stroke-width:1.5px,color:#ecfdf5
    classDef hub fill:#1e293b,stroke:#64748b,stroke-width:1.5px,color:#f8fafc
    classDef sandbox fill:#172554,stroke:#3b82f6,stroke-width:1.5px,color:#eff6ff

    class U human
    class W,H,L hub
    class S sandbox

    style Hub fill:transparent,stroke:#64748b,stroke-width:1px,stroke-dasharray:4 4
```

### Core Workspace Guardrails (`AGENTS.md`)
- **Truthfulness first:** agents separate what they verified, what I reported, and what they are guessing.
- **Explicit boundaries:** agents stay inside the workspace and ask before anything leaves the computer (pushing to GitHub, sending messages, or editing external files).
- **Protected rules:** agents cannot modify their own rules, hooks, or permission files without explicit permission.
- **Reversible history:** every session that changes files ends with a scoped Git commit.

---

## 2. The Sandboxed `/build` Pipeline

For non-trivial features and fixes, I run `/build` through a local orchestrator (`sandbox.py`) backed by an isolated WSL2 distro (`automount=false`, `interop=false`) and hardened Docker containers.

```mermaid
%%{init: {'flowchart': {'nodeSpacing': 16, 'rankSpacing': 42, 'padding': 12, 'curve': 'basis'}}}%%
flowchart TD
    P["<b>1. Plan &amp; Spec (Windows)</b><hr/>Clarify edge cases, risk tier &amp; file scope<br/>Human approves spec"]
    I["<b>2. Initialize Isolated Copy</b><hr/>Bundle committed base branch into WSL2 Docker<br/>Checkout build/&lt;task&gt;"]
    B["<b>3. Build Container</b><hr/>Builder agent implements spec &amp; tests<br/>Filtered HTTPS egress · subscription auth only"]
    R["<b>4. Cross-Model Read-Only Review</b><hr/>Separate model audits diff on :ro mount<br/>High effort · cannot edit files"]
    F["<b>5. Fix &amp; Targeted Recheck</b><hr/>Builder fixes valid findings<br/>Second review checks the fix diff"]
    G["<b>6. Offline Test Gate</b><hr/>--network=none · zero credentials<br/>Tests &amp; syntax checks must pass"]
    E["<b>7. Diff &amp; Throwaway Export</b><hr/>Surface any protected-file edits<br/>Export exact gated commit to build/&lt;task&gt;"]
    M["<b>8. Human Review &amp; Merge</b><hr/>Manual test on Windows if needed<br/>Explicit yes to merge · separate yes to push"]

    P --> I --> B --> R
    R -->|"Findings"| F --> G
    R -->|"No findings"| G
    G --> E --> M

    classDef human fill:#064e3b,stroke:#10b981,stroke-width:1.5px,color:#ecfdf5
    classDef build fill:#172554,stroke:#3b82f6,stroke-width:1.5px,color:#eff6ff
    classDef check fill:#3b0764,stroke:#a855f7,stroke-width:1.5px,color:#faf5ff
    classDef gate fill:#1e293b,stroke:#64748b,stroke-width:1.5px,color:#f8fafc

    class P,M human
    class I,B,F build
    class R check
    class G,E gate
```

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
