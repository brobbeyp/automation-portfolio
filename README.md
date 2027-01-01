# Automation & AI Workflow Portfolio
### Peter Brobbey

**[View the live portfolio site →](https://brobbeyp.github.io/automation-portfolio/)**

This portfolio collects projects from my work with Python, API integration, and practical AI workflows—including a voice-driven software planning app, Tier 2 technical support utilities, and tested command-line tools.

The common thread is reliability: checking the information going in, keeping a human in the loop before actions are taken, and verifying the result.

## Featured Work

### Workspace Voice
**Python · Speech APIs · AI Coding Agents · Security · Testing**

A Windows app for planning software by talking to AI coding agents. I click one button, describe what I want, and hear the agent's reply in a voice I designed.

What I say shapes a written plan, and I review that plan before anything is built. Approvals are never given by voice.

I directed AI coding agents to build and check it, and it's still a work in progress.

[Watch the demo and explore the project →](projects/workspace-voice/README.md)

### Support Operations Skills
**Technical Support · Workflow Automation · Release Tracking · Spreadsheet Reporting**

Four AI assistant skills I designed to speed up recurring Tier 2 technical support work while keeping human review and safety checks in place. Names, ticket numbers, and versions have been removed or replaced with made-up ones.

**Results:** a ticket status update went from about 20 minutes to about 5, and a weekly tracking sheet that took at least two hours by hand now takes two prompts.

- **[Tier 2 Agent Helper](skills/tier2-agent-helper/README.md)** — Researches a support ticket across Jira, Confluence, and Teams, summarizes the likely cause and next steps, and drafts customer updates or internal escalations for review without making any live changes.
- **[Release and Maintenance Checker](skills/release-and-maintenance-checker/README.md)** — Compares open support tickets against actual software deployments in client Test and Production environments, flagging which tickets are ready to advance and catching fixes that haven't been installed yet.
- **[Monthly Client Meeting Prep](skills/monthly-meeting-prep/README.md)** — Builds a ready-to-use client call brief covering installed software versions, priority issues, fixes waiting for production rollout, and open questions from the main client contact.
- **[Client Support List Updater](skills/client-support-list-updater/README.md)** — Refreshes a weekly Excel support tracker directly from Jira, keeping previous notes as cell comments, checking that closed tickets include release versions, and verifying the sheet after updates.

For how I use these workflows day to day, see the **[Support Workflow Case Study →](case-studies/support-workflow.md)**.

### How I Use Agentic Coding (`/build` Workflow)
**Multi-Agent Orchestration · Docker Sandboxing · Cross-Model Review · Offline Test Gates**

How I run AI coding agents safely. I approve the plan first, one model builds in an isolated container, automated tests run offline with no network access before review, and a different model audits both the code and tests read-only before I approve a merge.

[Read the overview and see the diagrams →](case-studies/agentic-build-workflow.md) · [Explore the Agent System →](projects/agent-system/README.md)

## Python Tools

### Job Finder
**Python · Public APIs · Data Validation · Testing**

A command-line tool that reads employers' own job feeds and sorts openings against a personal profile.

It covers four hiring systems and explains each decision with a quote from the posting. When pay, location, or experience is unclear, it asks for a human review instead of guessing.

I directed AI coding agents to build and check it.

[Explore the project →](projects/job-finder/README.md)

### Page Reader
**Python · MCP · Web Safety · Testing**

A read-only tool that gives AI agents the text of a public web page while guarding against common web security risks.

It follows sites' rules for automated tools, blocks access to private/internal network addresses, strips hidden text, and marks page content as data rather than instructions to help guard against prompt injection. The guide also explains what those safeguards do not cover.

I directed AI coding agents to build and check it.

[Explore the project →](projects/page-reader/README.md)

### Ticket Review Workflow
**Python · APIs · JSON · Testing · OpenAI**

A learning project that explores how to turn a support incident into a useful recommendation.

The Python code handles two related tasks: converting API data into validated tickets for simple classification, and requesting an AI review of an incident. The review includes a recommendation, a quote from the original message as evidence, and a follow-up question when more information is needed.

The project includes input validation, error handling, response parsing, and tests. It uses fictional incidents and a simplified review policy.

[Explore the code and setup guide →](projects/ticket-review-workflow/README.md)

### Daily Briefing
**Python · JSON · Validation · Testing**

A small tool that reads a list of tasks from a JSON file, checks it for missing or broken data, and prints a short daily briefing sorted into deadlines, focus, and other tasks.

I wrote this one by hand while learning Python, with AI as a tutor and for small fixes.

[Explore the project →](projects/workflow_daily_briefing/README.md)

## Personal & Reusable Skills

### Authenticated Web Workflow
**Reusable Workflow Design · Privacy · Verification**

A reusable foundation for assistant tasks on websites where the user is signed in.

It defines the steps around the actual task: checking access, gathering preferences, reading current information, presenting a proposal, obtaining approval, and verifying what changed. Site-specific rules and personal preferences are kept separate so the approach can be adapted to new sites.

[Explore the workflow overview →](skills/authenticated-web-workflow/README.md)

### CookUnity Meal Planner
**Personalization · Browser Workflows · Feedback**

A custom assistant skill built on the authenticated web workflow to make weekly meal selection more deliberate.

It inspects a changing menu, combines confirmed likes and dislikes with recent order history, handles practical edge cases like premium charges and existing cart items, and checks that the final cart matches the approved selection before checkout.

[Explore the skill overview →](skills/cookunity-meal-planner/README.md)

### Game Screen Observer
**Computer Use · Visual Context · Conversational Design**

A skill designed to let an assistant discuss what's happening in a game from individual screenshots while the player keeps control.

It checks that captures show the right window, limits retries, avoids unwanted spoilers, and stops cleanly when capture fails. Observations stay brief and bounded rather than using continuous video or audio.

[Explore the skill overview →](skills/game-screen-observer/README.md)

## About the work

This is a growing portfolio of projects and workflow designs developed with AI assistance. I use AI for guided development, review, troubleshooting, and documentation.

Workspace Voice, Job Finder, Page Reader, the Ticket Review Workflow, and Daily Briefing contain executable Python with automated checks. AI coding agents wrote the code for Workspace Voice, Job Finder, and Page Reader under my direction. The custom skills are written instructions that guide an assistant with compatible tools; they are not standalone applications. Each project documents its own limits, and inclusion here does not imply production readiness.

Each project folder includes its own README with setup and usage details.
