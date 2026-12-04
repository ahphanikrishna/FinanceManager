---
description: Execute a FinanceManager task by ID or priority (load Hindsight/Obsidian context, plan, implement, verify with venv/bin/pytest, and sync second brain)
agent: agent
---

Execute the requested task for `FinanceManager` (`/mnt/sda_storage/projects/FinanceManager`) using the following structured workflow:

### Phase 1: Load Context & Select Task
1. Query `hindsight` (`personal` bank) for `FinanceManager` and read `02-Projects/FinanceManager.md` via `obsidian-vault` to load current architecture, constraints, and the **Active Sprint & Backlog**.
2. **Determine the target task:**
   - If I pass a Task ID (such as `10`, `T10`, or `t10`), match that exact item in **Active Sprint & Backlog** (accepting either `T<n>` or `<n>`). If it is already marked `[x]`, warn me and ask if I want to re-run or pick the next open task.
   - If I pass a text description, match the closest unchecked `- [ ]` item.
   - If I pass nothing (`/do-task`), select the first unchecked `- [ ]` item in **Active Sprint & Backlog** (or Hindsight's `next_step`) and state its Task ID clearly before starting.

### Phase 2: Plan Before Editing
1. Inspect only the relevant files in `/mnt/sda_storage/projects/FinanceManager` (ignore `venv/`, `.git/`, and `__pycache__/`).
2. Outline a concise 3–5 bullet implementation plan (files to touch, edge cases, and verification test) before modifying code.
3. Enforce project constraints:
   - Always use `./venv` (`venv/bin/python`, `venv/bin/pytest`)—never `.venv`.
   - Never read, print, or commit secret values from `.env`.

### Phase 3: Implement & Verify
1. Make minimal, clean, well-scoped code changes following existing repo patterns.
2. Add or update unit/smoke tests covering the change.
3. Run `venv/bin/pytest` (and any relevant checks) to verify everything passes. Fix any failures before proceeding.

### Phase 4: Sync Second Brain (Obsidian + Hindsight)
1. **Obsidian (`02-Projects/FinanceManager.md` via `obsidian-vault`):**
   - Check off `- [x]` the completed Task ID in **Active Sprint & Backlog** (keeping all existing Task IDs intact).
   - Update **Architecture & Data Flow** or **Architectural Decision Log (ADR)** only if routes, models, dependencies, or key design patterns changed.
   - Update `last_reviewed` in YAML frontmatter to today's date.
2. **Hindsight (`personal` bank via `hindsight`):**
   - Retain a concise 2–3 sentence update referencing the completed Task ID, verification status (`venv/bin/pytest`), and the next open Task ID and description.

### Phase 5: Summary Report
- Summarize the completed Task ID, files modified, test results, and the exact updates written to `02-Projects/FinanceManager.md` and Hindsight.
