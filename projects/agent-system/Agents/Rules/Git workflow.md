---
tags:
  - workspace
  - agents
---
# Git workflow

The Workspace is a local git repository. Git records every change so Peter can see exactly what an agent did and undo it. It tracks notes and small config only; see `.gitignore`. There is no remote: never push.

## Every session that changes files

1. **Before editing:** run `git status` and note what is already changed. Those changes belong to Peter (Obsidian edits) or another agent still working. Don't commit or edit them unless Peter says to. If you're a helper started by a lead agent, skip git entirely: report your changed files to the lead.
2. **Edit** within what Peter asked.
3. **Review:** run `git diff` (and `git status` for new files). Check that only intended files changed. Tell Peter what changed.
4. **Commit:** stage only the files you and your helpers changed (`git add "path/one.md" "path/two.md"`, never `git add -A`), then commit with a message in this form:

   ```
   <agent>: <short task>

   Asked: what Peter asked for.
   Changed: what changed and where.
   Left: anything undone or needing Peter.
   ```

   Example first line: `claude: weekly review 2026-12-07`. The commit message is the session record. Write a note in `Agents/Logs/` only for long or unusual sessions.

## Undoing a change

- Uncommitted edit to one file: `git restore "path/to/note.md"`.
- A whole committed session: `git revert <commit>`. This adds a new commit that reverses it; history is kept.
- Never use `git reset --hard`, `git push --force`, or anything that deletes history.

## Protection

Rules files are protected by rule 4 in `AGENTS.md`. Each agent tool also has its own permission settings: Claude Code in `.claude/settings.json`, Codex in `.codex/rules/workspace.rules`, and Antigravity in `~/.gemini/antigravity-cli/settings.json`. A new agent tool needs its own equivalent before it works here.
