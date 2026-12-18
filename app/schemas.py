"""Model-facing tool definitions and JSON schemas returned by GET /tools."""

ERROR_GUIDANCE = (
    "Errors return {ok: false, error: {code, message}}. "
    "forbidden = caller lacks permission (do not retry with another ID or reveal hidden data); "
    "not_found = record does not exist (do not guess or invent data); "
    "invalid_request = invalid arguments or policy rule violation (explain the rule to the user); "
    "needs_clarification = missing disambiguating detail such as which student or time of day (ask the user)."
)

TOOLS_SCHEMA = [
    {
        "name": "list_students",
        "description": (
            "List the students that the authenticated caller is permitted to view or act for, "
            "optionally filtered by a case-insensitive substring of the student's name. "
            "Call this first when a parent with multiple children or a coach refers to a student by name "
            "or when you need a valid student_id before calling student-specific tools. "
            "Never returns contact phone numbers. " + ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Optional full or partial student name filter (case-insensitive, whitespace-trimmed).",
                }
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": (
            "Retrieve a student's personal roadmap of goals, milestones, statuses (done, in_progress, not_started), "
            "and due dates. Use this to answer questions about what goals a student has or what milestones remain. "
            "If the student joined recently and has no roadmap yet, returns not_found—state that clearly instead of guessing. "
            "Check any returned 'warnings' field for overdue milestones or discrepancies against newer progress logs. "
            + ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Target student ID (e.g., 'ST001'). Required; if omitted by a caller with multiple students, returns needs_clarification.",
                }
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": (
            "List mentor sessions for a student, sorted earliest first in Asia/Kolkata (+05:30). "
            "Use status='upcoming' for future scheduled sessions, status='past' for sessions before the current time or completed, "
            "or omit status to include cancelled and all sessions. "
            "Use session_id from this output when calling reschedule_session. "
            "Family-facing responses omit internal mentor notes; coach callers receive sanitized internal notes when present. "
            "Check any returned 'warnings' field for stale statuses or sessions scheduled during winter break. "
            + ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Target student ID (e.g., 'ST001').",
                },
                "status": {
                    "type": "string",
                    "enum": ["upcoming", "past"],
                    "description": "Optional filter: 'upcoming' (scheduled at or after now), 'past' (before now or completed), or omit for all.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": (
            "Retrieve dated coach progress log entries for a student, sorted chronologically (earliest first). "
            "Optionally filter by inclusive 'from' and 'to' dates in YYYY-MM-DD format. "
            "Use this to check recent progress updates, missed tasks, or notes that may be newer than the roadmap's updated_at date. "
            + ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Target student ID (e.g., 'ST012').",
                },
                "from": {
                    "type": "string",
                    "format": "date",
                    "description": "Optional inclusive start date in YYYY-MM-DD format.",
                },
                "to": {
                    "type": "string",
                    "format": "date",
                    "description": "Optional inclusive end date in YYYY-MM-DD format.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": (
            "Search Alcovia programme FAQs (policies, session durations, rescheduling rules, refunds, workshops, breaks, support hours). "
            "Returns the most current matching entries first and filters out internal-only coach FAQs for teens and parents. "
            "If results is empty, the FAQ dataset does not answer the question—say so honestly rather than guessing. "
            + ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Natural-language question or keywords to search for (non-empty string).",
                }
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": (
            "Move an upcoming scheduled session to a new date and time. Call list_sessions first to obtain the exact session_id. "
            "Enforces Alcovia policy: (1) caller must be authorized for the student; (2) student must be active (not paused); "
            "(3) session must be scheduled and in the future; (4) at least 12 hours' notice from now is required both before the "
            "current session start and for new_datetime; (5) no sessions during winter break (Dec 30 to Jan 3 inclusive); "
            "(6) maximum 3 reschedules per student per calendar month; (7) no time overlap with another scheduled session for the same "
            "mentor or student. Returns needs_clarification if a date is given without a time. " + ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "ID of the scheduled session to move (e.g., 'S005').",
                },
                "new_datetime": {
                    "type": "string",
                    "format": "date-time",
                    "description": "New session start in ISO-8601 format with timezone (e.g., '2026-12-28T17:30:00+05:30').",
                },
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": (
            "Create an action task for the student's assigned guidance coach. "
            "Use this when a request requires coach intervention—such as changing a mentor, pausing the programme, "
            "resolving recurring schedule conflicts, or handling a concern you cannot resolve with self-service tools. "
            "Do not use log_feedback for actionable coach requests. " + ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Target student ID (e.g., 'ST009').",
                },
                "reason": {
                    "type": "string",
                    "description": "Short category/reason code (e.g., 'mentor_change', 'pause_request', 'schedule_conflict', 'billing_issue', 'support_needed').",
                },
                "summary": {
                    "type": "string",
                    "description": "Clear, factual summary of the user's request and any relevant constraints (e.g., preferred days/times).",
                },
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": (
            "Record feedback, praise, or a complaint about a session, workshop, or programme experience for a student. "
            "Use escalate_to_coach instead if the caller is asking for a concrete follow-up action like changing mentors or pausing. "
            + ERROR_GUIDANCE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Target student ID (e.g., 'ST010').",
                },
                "text": {
                    "type": "string",
                    "description": "Verbatim or faithfully summarized feedback/complaint text (non-empty string).",
                },
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]
