# How AI-assisted workflows support Tier 2 product support

Peter Brobbey · Dec 30, 2026

## Summary

I have built four AI-assisted workflows that turn recurring Tier 2 support work into repeatable procedures. The AI gathers and organizes the evidence; I review it, decide and act.

| Workflow | When I use it | What I get | Why it matters |
| --- | --- | --- | --- |
| [Tier 2 agent helper](../skills/tier2-agent-helper/README.md) | Working a ticket | A ticket plan and drafts in house style | Consistent triage and customer communication |
| [Release and maintenance checker](../skills/release-and-maintenance-checker/README.md) | Checking my open tickets, including daily | The tickets ready to change status, with evidence | Status reflects what is actually installed |
| [Monthly meeting prep](../skills/monthly-meeting-prep/README.md) | Before a client meeting | A prep document for that client | I arrive knowing what needs an answer |
| [Client support list update](../skills/client-support-list-updater/README.md) | Weekly | A refreshed, verified tracking workbook | A current view of the client's queue |

## The work these workflows address

A Tier 2 analyst has to piece together ticket history, engineering fixes, release versions and installation evidence before saying anything to a client. That information sits in different places, and a closed fix does not mean the client has it installed.

**AI prepares the work, and the analyst makes the decision**

```mermaid
%%{init: {'flowchart': {'nodeSpacing': 18, 'rankSpacing': 55, 'padding': 14, 'curve': 'basis'}}}%%
flowchart LR
    S["<b>Sources (Read-Only)</b><hr/>Jira tickets<br/>Confluence pages<br/>Teams maintenance posts"]

    subgraph Workflows["AI-Assisted Workflows"]
        direction TB
        H["<b>Tier 2 Agent Helper</b><hr/>Plan &amp; draft a ticket"]
        R["<b>Release &amp; Maintenance Checker</b><hr/>Find tickets ready to move"]
        M["<b>Monthly Meeting Prep</b><hr/>Prepare for the client call"]
        C["<b>Client Support List Update</b><hr/>Refresh weekly tracking"]
    end

    A["<b>Analyst (Human Control)</b><hr/>Reviews &amp; decides<br/>Posts &amp; updates"]

    S --> H --> A
    S --> R --> A
    S --> M --> A
    S --> C --> A

    classDef source fill:#1e293b,stroke:#64748b,stroke-width:1.5px,color:#f8fafc
    classDef workflow fill:#172554,stroke:#3b82f6,stroke-width:1.5px,color:#eff6ff
    classDef analyst fill:#064e3b,stroke:#10b981,stroke-width:1.5px,color:#ecfdf5

    class S source
    class H,R,M,C workflow
    class A analyst

    style Workflows fill:transparent,stroke:#3b82f6,stroke-width:1px,stroke-dasharray:4 4
```

## Tier 2 agent helper

**The job.** Working a ticket means reading it, finding related cases, judging the likely cause and priority, then writing to the client or to engineering.

**The workflow.** From a ticket number, it reads every field and comment, searches related tickets and checks install status when the decision depends on it. It returns a one-screen plan: likely cause with a confidence level, impact score, priority, status and next steps. It then drafts the customer reply and any engineering or DevOps ticket from standard templates.

**How it helps my role.**

- Triage follows the same impact scoring, priority and status rules on every ticket.
- Customer replies keep internal theories, engineering ticket numbers and other clients’ cases out.
- Gaps are listed for me to fill instead of being guessed.
- Research has a set limit, so an incomplete picture produces stated unknowns rather than an open-ended search.

**My control.** It is instructed to read and draft only: no posting comments, changing tickets or sending messages.

## Release and maintenance checker

**The job.** For each open ticket, I need to know whether its fix is built, released and installed in that client’s test or production environment.

**The workflow.** It compares my open tickets with the Teams maintenance channel, release planning pages and DevOps and engineering tickets. It then lists the tickets ready to move to In Progress, Pending Release or Pending Client Acceptance, plus install-status moves for service requests. Each release or install recommendation carries its evidence, and unclear cases are marked for a human check.

**How it helps my role.**

- I run it daily, so ready tickets surface without my checking each one.
- It guards against asking a client to test a fix that has not reached their environment.
- A ticket with several fixes is not treated as ready while one is still open.
- Patch releases are handled correctly: a higher version number does not always contain an earlier fix.
- Upcoming upgrades that would miss a needed fix are flagged in advance.

**My control.** It is strictly read-only. I make every status change. Other Tier 2 technicians can run it against their own queues.

## Monthly client meeting prep

**The job.** Before a client call, I need to know what is waiting on us, what is urgent and which fixes the client does not have yet.

**The workflow.** Given a client and its main contact, it builds a prep document in a fixed order:

1. Current product versions in production and test.
2. The contact’s tickets, leading with anything awaiting our reply.
3. Items to discuss first, including high-priority tickets and active problems.
4. Finished fixes not yet installed in production.
5. Tickets awaiting client acceptance.

**How it helps my role.** Every client meeting starts from the same checklist, built from current ticket and install records. That lowers the chance of missing an unanswered question or stating the wrong version.

**My control.** It reads Jira and Teams and writes only the prep document. An install it cannot confirm is reported as unconfirmed.

## Client support list update

**The job.** The client support list is a tracking workbook that has to match Jira each week, ticket by ticket.

**The workflow.** It updates status and days open, writes dated support notes where there has been new activity, records release versions on completed work, sorts tickets by who needs to act next and color-codes them. It then reads the sheet back to verify the result.

**How it helps my role.**

- The list shows at a glance what is waiting on the client, on us or on a future release.
- Tickets awaiting acceptance or closed show the release version, or why there is none.
- Replaced notes are kept as cell comments, so history is not lost.

**My control.** This workflow does edit the workbook. It asks me to approve values it proposes for blank fields and unknown versions, and to confirm any row removal.

## Results

These are my own estimates, not measured times.

| Task | Before | Now |
| --- | --- | --- |
| One ticket status update | About 20 minutes | About 5 minutes |
| Weekly client support list | At least 2 hours by hand | Two prompts |

I haven't measured accuracy or how many teammates use the workflows.

## Value to the team

The main value is that support knowledge is written down as a procedure that runs, not held in one analyst’s memory.

- **Consistency:** the same rules for scoring, status and client wording apply each time.
- **Accuracy:** install claims must be backed by a source or marked unconfirmed.
- **Onboarding:** new analysts can follow the team’s process from their first tickets. I have documented the ticket helper, release checker and meeting prep in Confluence.
- **Oversight:** people remain responsible for customer messages and ticket changes.
