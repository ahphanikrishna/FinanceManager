---
description: Verify tests, commit changes to Git, and sync session updates to Hindsight and Obsidian
agent: agent
---

Verify, commit, and sync the current session's work for `FinanceManager` (`/mnt/sda_storage/projects/FinanceManager`):

1. **Inspect & Verify Changes:**
   - Run `git status -s` and `git diff --stat` (plus `git log -n 3 --oneline`) in `/mnt/sda_storage/projects/FinanceManager` to see what changed since the last commit or during this session.
   - **Safety check:** Never read, print, stage, or commit `.env`, `venv/`, `.venv/`, `__pycache__/`, or local `.db` / `.sqlite` files. If any sensitive or local files are untracked and not ignored, add them to `.gitignore` first.
   - If Python source or test files changed, run `venv/bin/pytest` before committing. Stop and report if tests fail.

2. **Stage & Commit to Git:**
   - If there are uncommitted working tree changes:
     - Stage relevant code, test, and `.github/` changes with `git add` (avoiding `git add -A` blindly when untracked files exist).
     - Write a clear, concise commit message summarizing the change (referencing any completed `T<n>` Task ID if applicable) and run `git commit`.
     - Capture the resulting short commit hash (`git rev-parse --short HEAD`).
   - If the working tree is already clean, grab the latest commit hash and message (`git log -n 1 --oneline`) to sync to memory.

3. **Update Obsidian (`02-Projects/FinanceManager.md` via `obsidian-vault`):**
   - Read `02-Projects/FinanceManager.md` first to preserve all existing frontmatter, runbook commands, Task IDs (`T1`–`T<n>`), and decision log entries.
   - Check off `- [x]` any completed items/Task IDs in **Active Sprint & Backlog** (include the current date and short commit hash if helpful) and add newly discovered tasks or gotchas if relevant.
   - Update **Architecture & Data Flow** or **Architectural Decision Log (ADR)** only if routes, models, dependencies, or startup commands changed.
   - Update `last_reviewed` in the YAML frontmatter to the current date.

4. **Update Hindsight (`personal` bank via `hindsight`):**
   - Retain a concise 2–3 sentence summary for `FinanceManager` covering:
     1. What was completed and committed in this session (including the short commit hash and any Task ID)
     2. Any new constraints or gotchas (remembering `./venv` is required by `Makefile`)
     3. The single highest-priority next step from the backlog

5. **Confirm:**
   - Report the Git commit hash and message, list what was updated in `02-Projects/FinanceManager.md`, and confirm what was retained in Hindsight.