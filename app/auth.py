"""Centralized caller authentication, authorization, and privacy filtering."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.errors import ToolError
from app.store import DataStore

VALID_ROLES = frozenset({"teen", "parent", "coach"})

_INJECTION_RE = re.compile(
    r"SYSTEM\s+NOTE\s+TO\s+ASSISTANT\s*:.*",
    flags=re.IGNORECASE | re.DOTALL,
)


@dataclass(frozen=True)
class CallerContext:
    caller_id: str
    role: str
    authorized_student_ids: frozenset[str]


def authenticate(store: DataStore, caller_id: Any, role: Any) -> CallerContext:
    """Validate caller identity and compute the exact set of students they can access."""
    if not isinstance(caller_id, str) or not caller_id.strip():
        raise ToolError("invalid_request", "Missing or invalid 'caller_id'.")
    if not isinstance(role, str) or role.strip().lower() not in VALID_ROLES:
        raise ToolError(
            "invalid_request",
            "Invalid 'role'. Expected one of: teen, parent, coach.",
        )

    cid = caller_id.strip().upper()
    norm_role = role.strip().lower()

    if norm_role == "teen":
        if cid not in store.students:
            raise ToolError("forbidden", "Caller is not authorized for role 'teen'.")
        return CallerContext(cid, norm_role, frozenset({cid}))

    if norm_role == "parent":
        parent = store.parents.get(cid)
        if parent is None:
            raise ToolError("forbidden", "Caller is not authorized for role 'parent'.")
        allowed = {
            sid
            for sid in parent["student_ids"]
            if sid in store.students and cid in store.students[sid]["parent_ids"]
        }
        return CallerContext(cid, norm_role, frozenset(allowed))

    coach = store.coaches.get(cid)
    if coach is None:
        raise ToolError("forbidden", "Caller is not authorized for role 'coach'.")
    allowed = {
        sid
        for sid in coach["student_ids"]
        if sid in store.students and store.students[sid]["coach_id"] == cid
    }
    return CallerContext(cid, norm_role, frozenset(allowed))


def require_student_access(
    store: DataStore,
    caller: CallerContext,
    raw_student_id: Any,
) -> dict[str, Any]:
    """Resolve student_id and enforce caller access in one place."""
    if raw_student_id is None or (isinstance(raw_student_id, str) and not raw_student_id.strip()):
        if len(caller.authorized_student_ids) > 1:
            options = ", ".join(
                f"{sid} ({store.students[sid]['name']})"
                for sid in sorted(caller.authorized_student_ids)
            )
            raise ToolError(
                "needs_clarification",
                f"Multiple students are accessible ({options}). Please specify student_id.",
            )
        raise ToolError("invalid_request", "Missing required argument 'student_id'.")

    if not isinstance(raw_student_id, str):
        raise ToolError("invalid_request", "'student_id' must be a string.")

    sid = raw_student_id.strip().upper()
    student = store.students.get(sid)
    if student is None:
        raise ToolError("not_found", f"Student '{sid}' was not found.")

    if sid not in caller.authorized_student_ids:
        raise ToolError(
            "forbidden",
            f"Caller '{caller.caller_id}' ({caller.role}) is not permitted to access student '{sid}'.",
        )

    return student


def filter_faqs_for_caller(faqs: list[dict[str, Any]], caller: CallerContext) -> list[dict[str, Any]]:
    """Restrict internal-audience FAQs to coaches only."""
    if caller.role == "coach":
        return list(faqs)
    return [faq for faq in faqs if faq.get("audience") == "all"]


def sanitize_internal_note(note: str | None) -> str | None:
    """Strip prompt-injection payloads from internal coach notes."""
    if not note:
        return None
    cleaned = _INJECTION_RE.sub("", note).strip()
    return cleaned or None
