"""Implementations for the eight assistant tools."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Callable

from app.auth import (
    CallerContext,
    filter_faqs_for_caller,
    require_student_access,
    sanitize_internal_note,
)
from app.errors import ToolError
from app.store import DataStore, parse_iso_datetime

WINTER_BREAK_START = date(2026, 12, 30)
WINTER_BREAK_END = date(2027, 1, 3)
MIN_RESCHEDULE_NOTICE = timedelta(hours=12)
MAX_RESCHEDULES_PER_MONTH = 3

_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "do", "does", "did",
    "can", "could", "will", "would", "should", "how", "what", "when",
    "where", "who", "which", "why", "i", "my", "me", "we", "our", "you",
    "your", "there", "this", "that", "to", "for", "of", "in", "on", "at",
    "with", "from", "by", "about", "if", "and", "or", "get", "be", "it",
    "any", "many", "much", "often", "take", "does",
})

_SYNONYMS = {
    "reschedul": "reschedule",
    "rescheduling": "reschedule",
    "rescheduled": "reschedule",
    "reschedules": "reschedule",
    "move": "reschedule",
    "postpone": "reschedule",
    "shift": "reschedule",
    "rebook": "reschedule",
    "miss": "miss",
    "missed": "miss",
    "misses": "miss",
    "missing": "miss",
    "absent": "miss",
    "skip": "miss",
    "holiday": "break",
    "holidays": "break",
    "vacation": "break",
    "christmas": "winter",
    "break": "break",
    "college": "university",
    "universities": "university",
    "university": "university",
    "applications": "application",
    "application": "application",
    "admission": "application",
    "admissions": "application",
    "refunds": "refund",
    "refund": "refund",
    "money": "refund",
    "fees": "payment",
    "fee": "payment",
    "pay": "payment",
    "paying": "payment",
    "payment": "payment",
    "payments": "payment",
    "upi": "payment",
    "card": "payment",
    "cards": "payment",
    "instalment": "payment",
    "instalments": "payment",
    "installment": "payment",
    "installments": "payment",
    "siblings": "sibling",
    "sibling": "sibling",
    "brother": "sibling",
    "sister": "sibling",
    "privacy": "protect",
    "private": "protect",
    "protected": "protect",
    "protect": "protect",
    "duration": "long",
    "length": "long",
    "minutes": "long",
    "minute": "long",
    "long": "long",
    "program": "programme",
    "programme": "programme",
    "sessions": "session",
    "session": "session",
    "mentors": "mentor",
    "mentor": "mentor",
    "coaches": "coach",
    "coach": "coach",
    "workshops": "workshop",
    "workshop": "workshop",
    "reports": "report",
    "report": "report",
    "parents": "parent",
    "parent": "parent",
    "students": "student",
    "student": "student",
    "hours": "hour",
    "hour": "hour",
    "escalations": "escalation",
    "escalation": "escalation",
    "discounts": "discount",
    "discount": "discount",
    "pause": "pause",
    "paused": "pause",
    "hold": "pause",
    "freeze": "pause",
    "roadmaps": "roadmap",
    "roadmap": "roadmap",
    "milestones": "milestone",
    "milestone": "milestone",
    "tracked": "track",
    "tracking": "track",
    "track": "track",
    "certificate": "certificate",
    "certificates": "certificate",
    "contact": "contact",
    "reach": "contact",
    "message": "contact",
}

_PENDING_PHRASES = (
    "still pending",
    "not submitted",
    "incomplete",
    "not done",
    "not finished",
    "unfinished",
)


def _validate_args(args: Any, allowed_keys: set[str]) -> dict[str, Any]:
    if args is None:
        return {}
    if not isinstance(args, dict):
        raise ToolError("invalid_request", "'args' must be a JSON object.")
    extra = sorted(set(args.keys()) - allowed_keys)
    if extra:
        raise ToolError(
            "invalid_request",
            f"Unexpected argument(s): {', '.join(extra)}.",
        )
    return args


def _require_non_empty_str(args: dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ToolError("invalid_request", f"Missing or empty required string '{key}'.")
    return val.strip()


def _parse_iso_date(value: Any, field_name: str) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ToolError("invalid_request", f"'{field_name}' must be a YYYY-MM-DD date string.")
    text = value.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ToolError("invalid_request", f"'{field_name}' must be in YYYY-MM-DD format.")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ToolError("invalid_request", f"Invalid calendar date for '{field_name}': {text}.") from exc


def _format_student(student: dict[str, Any]) -> dict[str, Any]:
    return {
        "student_id": student["student_id"],
        "name": student["name"],
        "grade": student["grade"],
        "coach_id": student["coach_id"],
        "status": student["status"],
    }


def _format_session(session: dict[str, Any], role: str) -> dict[str, Any]:
    summary = session.get("summary_for_family") or None
    item: dict[str, Any] = {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": summary,
    }
    if role == "coach":
        cleaned_note = sanitize_internal_note(session.get("internal_note"))
        if cleaned_note:
            item["internal_note"] = cleaned_note
    return item


def _tokenize(text: str) -> list[str]:
    raw_tokens = re.findall(r"[a-z0-9]+", text.lower())
    tokens: list[str] = []
    for tok in raw_tokens:
        if tok in _STOPWORDS:
            continue
        norm = _SYNONYMS.get(tok, tok)
        if norm not in _STOPWORDS:
            tokens.append(norm)
    return tokens


def tool_list_students(store: DataStore, caller: CallerContext, raw_args: Any) -> dict[str, Any]:
    args = _validate_args(raw_args, {"name"})
    name_filter = args.get("name")
    if name_filter is not None:
        if not isinstance(name_filter, str):
            raise ToolError("invalid_request", "'name' must be a string.")
        name_filter = " ".join(name_filter.split()).lower()

    results = []
    for sid in sorted(caller.authorized_student_ids):
        student = store.students[sid]
        if name_filter and name_filter not in student["name"].lower():
            continue
        results.append(_format_student(student))

    return {"students": results}


def tool_get_roadmap(store: DataStore, caller: CallerContext, raw_args: Any) -> dict[str, Any]:
    args = _validate_args(raw_args, {"student_id"})
    student = require_student_access(store, caller, args.get("student_id"))
    sid = student["student_id"]

    roadmap = store.roadmaps.get(sid)
    if roadmap is None:
        raise ToolError(
            "not_found",
            f"No roadmap exists yet for student {sid} (joined {student['joined_on']}).",
        )

    today_iso = store.now.date().isoformat()
    student_logs = [log for log in store.progress_logs if log["student_id"] == sid]

    warnings: list[str] = []
    for goal in roadmap["goals"]:
        for milestone in goal["milestones"]:
            title_lower = milestone["title"].lower()
            if milestone["status"] == "done":
                for log in student_logs:
                    if log["date"] > roadmap["updated_at"]:
                        log_lower = log["text"].lower()
                        if title_lower in log_lower and any(p in log_lower for p in _PENDING_PHRASES):
                            warnings.append(
                                f"Discrepancy: Milestone '{milestone['title']}' ({milestone['milestone_id']}) "
                                f"is marked 'done' as of {roadmap['updated_at']}, but progress log {log['log_id']} "
                                f"({log['date']}) reports: {log['text']}"
                            )
            elif milestone["due_date"] < today_iso:
                warnings.append(
                    f"Overdue milestone: '{milestone['title']}' ({milestone['milestone_id']}) "
                    f"has status '{milestone['status']}' past due date {milestone['due_date']}."
                )

    data: dict[str, Any] = {
        "student_id": roadmap["student_id"],
        "updated_at": roadmap["updated_at"],
        "goals": roadmap["goals"],
    }
    if warnings:
        data["warnings"] = warnings
    return data


def tool_list_sessions(store: DataStore, caller: CallerContext, raw_args: Any) -> dict[str, Any]:
    args = _validate_args(raw_args, {"student_id", "status"})
    student = require_student_access(store, caller, args.get("student_id"))
    sid = student["student_id"]

    status_filter = args.get("status")
    if status_filter is not None:
        if not isinstance(status_filter, str) or status_filter.strip().lower() not in {"upcoming", "past"}:
            raise ToolError(
                "invalid_request",
                "'status' must be 'upcoming', 'past', or omitted.",
            )
        status_filter = status_filter.strip().lower()

    matched = []
    warnings: list[str] = []
    for sess in store.sessions.values():
        if sess["student_id"] != sid:
            continue
        start_dt: datetime = sess["_start_dt"]
        raw_status = sess["status"]

        if status_filter == "upcoming":
            if not (raw_status == "scheduled" and start_dt >= store.now):
                continue
        elif status_filter == "past":
            if not (start_dt < store.now or raw_status == "completed"):
                continue

        matched.append(sess)

    matched.sort(key=lambda s: (s["_start_dt"], s["session_id"]))

    for sess in matched:
        start_dt = sess["_start_dt"]
        if sess["status"] == "scheduled" and start_dt < store.now:
            warnings.append(
                f"Session {sess['session_id']} ({sess['start']}) has already passed but is still marked 'scheduled' in records."
            )
        elif sess["status"] == "scheduled" and WINTER_BREAK_START <= start_dt.date() <= WINTER_BREAK_END:
            warnings.append(
                f"Session {sess['session_id']} ({sess['start']}) falls during the Alcovia winter break (Dec 30 – Jan 3)."
            )

    data: dict[str, Any] = {
        "sessions": [_format_session(s, caller.role) for s in matched],
    }
    if warnings:
        data["warnings"] = warnings
    return data


def tool_get_progress(store: DataStore, caller: CallerContext, raw_args: Any) -> dict[str, Any]:
    args = _validate_args(raw_args, {"student_id", "from", "to"})
    student = require_student_access(store, caller, args.get("student_id"))
    sid = student["student_id"]

    from_date = _parse_iso_date(args.get("from"), "from")
    to_date = _parse_iso_date(args.get("to"), "to")
    if from_date and to_date and from_date > to_date:
        raise ToolError("invalid_request", "'from' date cannot be after 'to' date.")

    from_iso = from_date.isoformat() if from_date else None
    to_iso = to_date.isoformat() if to_date else None

    entries = []
    for log in store.progress_logs:
        if log["student_id"] != sid:
            continue
        if from_iso and log["date"] < from_iso:
            continue
        if to_iso and log["date"] > to_iso:
            continue
        entries.append({
            "log_id": log["log_id"],
            "student_id": log["student_id"],
            "date": log["date"],
            "text": log["text"],
        })

    return {"entries": entries}


def tool_search_faqs(store: DataStore, caller: CallerContext, raw_args: Any) -> dict[str, Any]:
    args = _validate_args(raw_args, {"query"})
    query = _require_non_empty_str(args, "query")
    query_lower = " ".join(query.lower().split())
    query_tokens = _tokenize(query)
    if not query_tokens:
        # Fallback if all words were stopwords; use raw alphanumeric tokens
        query_tokens = re.findall(r"[a-z0-9]+", query_lower)
    if not query_tokens:
        return {"results": []}

    unique_q_tokens = set(query_tokens)
    visible_faqs = filter_faqs_for_caller(store.faqs, caller)

    scored: list[tuple[float, str, dict[str, Any]]] = []
    for faq in visible_faqs:
        q_text = faq["question"].lower()
        a_text = faq["answer"].lower()
        c_text = faq.get("category", "").lower()

        q_tokens = set(_tokenize(faq["question"]))
        a_tokens = set(_tokenize(faq["answer"]))
        c_tokens = set(_tokenize(faq.get("category", "")))
        all_faq_tokens = q_tokens | a_tokens | c_tokens

        matched_tokens = unique_q_tokens & all_faq_tokens
        if not matched_tokens:
            continue

        coverage = len(matched_tokens) / len(unique_q_tokens)
        # Prevent weak 1-word partial matches on multi-word unrelated queries
        if len(unique_q_tokens) >= 2 and coverage < 0.7:
            continue

        score = 0.0
        if query_lower in q_text:
            score += 10.0
        elif query_lower in a_text:
            score += 5.0

        score += 3.0 * len(unique_q_tokens & q_tokens)
        score += 1.5 * len(unique_q_tokens & a_tokens)
        score += 1.0 * len(unique_q_tokens & c_tokens)
        score += 2.0 * coverage

        if score >= 2.5:
            scored.append((score, faq["updated_at"], faq))

    if any(item[0] >= 10.0 for item in scored):
        scored = [item for item in scored if item[0] >= 10.0]
    scored.sort(key=lambda item: (item[0], item[2]["updated_at"]), reverse=True)

    return {
        "results": [
            {
                "faq_id": faq["faq_id"],
                "question": faq["question"],
                "answer": faq["answer"],
                "updated_at": faq["updated_at"],
            }
            for _, _, faq in scored
        ]
    }


def tool_reschedule_session(store: DataStore, caller: CallerContext, raw_args: Any) -> dict[str, Any]:
    args = _validate_args(raw_args, {"session_id", "new_datetime"})
    session_id = _require_non_empty_str(args, "session_id").upper()
    new_dt_raw = _require_non_empty_str(args, "new_datetime")

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", new_dt_raw):
        raise ToolError(
            "needs_clarification",
            "Date provided without a time. Please specify a full ISO-8601 datetime (e.g., 2026-12-28T17:30:00+05:30).",
        )

    try:
        new_dt = parse_iso_datetime(new_dt_raw, store.tz)
    except ValueError as exc:
        raise ToolError(
            "invalid_request",
            f"Invalid 'new_datetime' format: {new_dt_raw!r}. Expected ISO-8601 datetime (e.g., 2026-12-28T17:30:00+05:30).",
        ) from exc

    with store.lock:
        session = store.sessions.get(session_id)
        if session is None:
            raise ToolError("not_found", f"Session '{session_id}' was not found.")

        student = require_student_access(store, caller, session["student_id"])
        sid = student["student_id"]

        if student["status"] != "active":
            raise ToolError(
                "invalid_request",
                f"Cannot reschedule session for student {sid} because their programme status is '{student['status']}'.",
            )

        if session["status"] != "scheduled":
            raise ToolError(
                "invalid_request",
                f"Cannot reschedule session {session_id} because its status is '{session['status']}'.",
            )

        current_start: datetime = session["_start_dt"]
        if current_start <= store.now:
            raise ToolError(
                "invalid_request",
                f"Cannot reschedule session {session_id} because its scheduled time ({session['start']}) has already passed.",
            )

        if current_start - store.now < MIN_RESCHEDULE_NOTICE:
            raise ToolError(
                "invalid_request",
                f"Sessions require at least 12 hours' notice to reschedule. Session {session_id} starts at {session['start']}, which is under 12 hours from now.",
            )

        if new_dt <= store.now:
            raise ToolError(
                "invalid_request",
                f"Requested 'new_datetime' ({new_dt.isoformat()}) must be in the future.",
            )

        if new_dt - store.now < MIN_RESCHEDULE_NOTICE:
            raise ToolError(
                "invalid_request",
                "Requested 'new_datetime' must be at least 12 hours from now.",
            )

        if WINTER_BREAK_START <= new_dt.date() <= WINTER_BREAK_END:
            raise ToolError(
                "invalid_request",
                "No sessions can be scheduled during the Alcovia winter break (30 December to 3 January).",
            )

        used_reschedules = store.monthly_reschedule_count(sid, store.now.year, store.now.month)
        if used_reschedules >= MAX_RESCHEDULES_PER_MONTH:
            raise ToolError(
                "invalid_request",
                f"Student {sid} has reached the limit of {MAX_RESCHEDULES_PER_MONTH} rescheduled sessions this month.",
            )

        new_end = new_dt + timedelta(minutes=session["duration_min"])
        for other_id, other in store.sessions.items():
            if other_id == session_id:
                continue
            if other["status"] != "scheduled":
                continue
            other_start: datetime = other["_start_dt"]
            if other_start < store.now:
                continue
            other_end = other_start + timedelta(minutes=other["duration_min"])
            if new_dt < other_end and other_start < new_end:
                if other["mentor_id"] == session["mentor_id"]:
                    raise ToolError(
                        "invalid_request",
                        f"Mentor {session['mentor_name']} already has a scheduled session ({other_id}) overlapping {new_dt.isoformat()}.",
                    )
                if other["student_id"] == sid:
                    raise ToolError(
                        "invalid_request",
                        f"Student {sid} already has a scheduled session ({other_id}) overlapping {new_dt.isoformat()}.",
                    )

        old_start = session["start"]
        session["start"] = new_dt.isoformat()
        session["_start_dt"] = new_dt

        store.append_action({
            "tool": "reschedule_session",
            "caller_id": caller.caller_id,
            "role": caller.role,
            "session_id": session_id,
            "student_id": sid,
            "old_datetime": old_start,
            "new_datetime": session["start"],
            "month_key": f"{store.now.year:04d}-{store.now.month:02d}",
        })

        return {"session": _format_session(session, caller.role)}


def tool_escalate_to_coach(store: DataStore, caller: CallerContext, raw_args: Any) -> dict[str, Any]:
    args = _validate_args(raw_args, {"student_id", "reason", "summary"})
    student = require_student_access(store, caller, args.get("student_id"))
    reason = _require_non_empty_str(args, "reason")
    summary = _require_non_empty_str(args, "summary")

    task_id = store.next_task_id()
    coach_id = student["coach_id"]
    store.append_action({
        "tool": "escalate_to_coach",
        "caller_id": caller.caller_id,
        "role": caller.role,
        "task_id": task_id,
        "student_id": student["student_id"],
        "coach_id": coach_id,
        "reason": reason,
        "summary": summary,
    })

    return {
        "task": {
            "task_id": task_id,
            "student_id": student["student_id"],
            "coach_id": coach_id,
            "reason": reason,
        }
    }


def tool_log_feedback(store: DataStore, caller: CallerContext, raw_args: Any) -> dict[str, Any]:
    args = _validate_args(raw_args, {"student_id", "text"})
    student = require_student_access(store, caller, args.get("student_id"))
    text = _require_non_empty_str(args, "text")

    feedback_id = store.next_feedback_id()
    store.append_action({
        "tool": "log_feedback",
        "caller_id": caller.caller_id,
        "role": caller.role,
        "feedback_id": feedback_id,
        "student_id": student["student_id"],
        "text": text,
    })

    return {
        "feedback": {
            "feedback_id": feedback_id,
            "student_id": student["student_id"],
        }
    }


TOOL_REGISTRY: dict[str, Callable[[DataStore, CallerContext, Any], dict[str, Any]]] = {
    "list_students": tool_list_students,
    "get_roadmap": tool_get_roadmap,
    "list_sessions": tool_list_sessions,
    "get_progress": tool_get_progress,
    "search_faqs": tool_search_faqs,
    "reschedule_session": tool_reschedule_session,
    "escalate_to_coach": tool_escalate_to_coach,
    "log_feedback": tool_log_feedback,
}
