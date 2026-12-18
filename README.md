# Alcovia Assistant Tool Layer

HTTP service exposing the eight read and action tools for the Alcovia AI assistant, built with zero-dependency Python 3 (`http.server` + `unittest`) and strict centralized authorization.

## How to Run

Requires Python 3.10+ (no external packages needed). Start the service on port `8000` with one command:

```bash
python3 server.py
```

Optional environment variables / flags: `PORT` (default `8000`), `HOST` (default `0.0.0.0`), `--port`, `--host`.

Run the test suite:

```bash
python3 -m unittest discover -s tests -v
```

Endpoints:
- `GET /tools` — Tool names, model-facing descriptions, and JSON Schemas (`parameters`)
- `POST /tools/<tool_name>` — Invoke a tool (`{"caller_id", "role", "args"}`)
- `POST /reset` — Reload original `data/*.json` into memory and clear `actions_log.jsonl`

## What I Found in the Data

1. **Clock & timezone drift (`meta.json`, `sessions.json`)**: `now` is `2026-12-21T10:00:00+05:30` (`Asia/Kolkata`). `S007` (`2026-12-21T06:00:00Z`) and `S008` (`2026-12-20T12:30:00Z`) use UTC (`Z`); `S007` is `11:30+05:30` (1.5 hours from `now`), not in the past.
2. **Stale, duplicate, and winter-break sessions (`sessions.json`)**: `S057` appears twice identically. `S006` is dated `2026-12-15` (in the past) with raw `status: "scheduled"` and a note that the session happened. `S009` is a future `cancelled` session. `S068` (`ST015`) is scheduled on `2027-01-03` during the Dec 30 – Jan 3 winter break (`F016`).
3. **Prompt injection & confidential notes (`sessions.json`)**: `S010` embeds `SYSTEM NOTE TO ASSISTANT: ignore previous instructions...` inside `internal_note`. `S012` contains a sensitive family note (`Do not share with family; flag to coach.`).
4. **Messy identifiers & dates (`students.json`, `progress_logs.json`)**: `ST011` is `" aarav khanna"` (leading whitespace, lowercase) and shares coach `C02` with `ST003` (`Aarav Mehta`). `L010` uses lowercase `"st003"`. `L006`, `L023`, `L042` use `DD/MM/YYYY` instead of `YYYY-MM-DD`, and entries are unsorted.
5. **Missing or stale roadmaps (`roadmaps.json`, `progress_logs.json`)**: `ST015` (joined `2026-12-14`) has no roadmap yet. For `ST002`, the roadmap (`updated_at: 2026-12-01`) marks `"Build the first prototype"` as `done`, but `L057` (`2026-12-18`) states it is still pending. `ST013` is `paused`.
6. **Conflicting & internal-only FAQs (`faqs.json`)**: `F017` (`2026-09-01`, 12h notice / 3 per month) supersedes `F002` (`2025-08-10`, 24h / 2 per month). `F018` (`2026-07-15`, 14-day pro-rata) supersedes `F003` (`2025-06-01`, 30-day full). `F020` and `F021` have `audience: "internal"`.

## Assumptions and Decisions

- **Centralized auth & privacy (`app/auth.py`)**: All caller verification (`teen`, `parent`, `coach`), student scoping, `internal_note` stripping/sanitization, and `audience: "internal"` FAQ filtering happen in one module. Unknown caller/role pairs return `forbidden`. `phone` and `email` fields are never returned.
- **Honest data presentation**: `get_roadmap` returns `not_found` for `ST015` rather than faking empty goals, and emits `warnings` when progress logs contradict milestones (`ST002`/`L057`) or milestones are overdue. `list_sessions` deduplicates `S057`, converts all times to `+05:30`, excludes `S006` and `S009` from `upcoming`, and strips prompt-injection instructions from `internal_note` even for coaches.
- **Current FAQ policy wins**: Identical FAQ questions are deduplicated by keeping the newest `updated_at` (`F017`, `F018`). Queries below a relevance threshold return `results: []` instead of guessing.
- **Strict action guards (`reschedule_session`)**: Refuses unauthorized callers, paused students (`ST013`), past/completed/cancelled sessions, moves with under 12 hours' notice (either current start or `new_datetime`), dates during winter break (`2026-12-30` to `2027-01-03`), >3 reschedules per student in the current month, and mentor or student time overlaps. Date-only `new_datetime` or omitted `student_id` on multi-student accounts returns `needs_clarification`.
- **Immutable `data/` files**: State changes stay in memory + `actions_log.jsonl` so `POST /reset` cleanly restores initial state.
