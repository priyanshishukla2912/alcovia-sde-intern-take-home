"""In-memory data store with normalization, reset, and actions_log.jsonl persistence."""

from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

IST = timezone(timedelta(hours=5, minutes=30))


def _load_tz(name: str) -> ZoneInfo | timezone:
    try:
        return ZoneInfo(name)
    except Exception:
        return IST


def parse_iso_datetime(value: str, default_tz: Any = IST) -> datetime:
    """Parse an ISO-8601 datetime string into the target timezone."""
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(default_tz)


def parse_flexible_date(value: str) -> date:
    """Parse YYYY-MM-DD or DD/MM/YYYY operational dates."""
    text = value.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized date format: {value!r}")


def _clean_name(raw: str) -> str:
    collapsed = " ".join(raw.split())
    if collapsed == collapsed.lower():
        return collapsed.title()
    return collapsed


class DataStore:
    """Thread-safe store backed by immutable JSON files in data_dir."""

    def __init__(self, data_dir: Path, actions_log_path: Path) -> None:
        self.data_dir = Path(data_dir)
        self.actions_log_path = Path(actions_log_path)
        self.lock = threading.RLock()
        self.tz: Any = IST
        self.now: datetime = datetime(2026, 12, 21, 10, 0, 0, tzinfo=IST)
        self.students: dict[str, dict[str, Any]] = {}
        self.parents: dict[str, dict[str, Any]] = {}
        self.coaches: dict[str, dict[str, Any]] = {}
        self.roadmaps: dict[str, dict[str, Any]] = {}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.progress_logs: list[dict[str, Any]] = []
        self.faqs: list[dict[str, Any]] = []
        self.actions: list[dict[str, Any]] = []
        self._task_seq = 0
        self._feedback_seq = 0
        self.reload(clear_actions=False)

    def _read_json(self, filename: str) -> Any:
        return json.loads((self.data_dir / filename).read_text(encoding="utf-8"))

    def reload(self, clear_actions: bool = False) -> None:
        """Load and normalize the dataset from disk without mutating source files."""
        with self.lock:
            meta = self._read_json("meta.json")
            self.tz = _load_tz(meta.get("timezone", "Asia/Kolkata"))
            self.now = parse_iso_datetime(meta["now"], self.tz)

            self.students = {}
            for row in self._read_json("students.json"):
                sid = row["student_id"].strip().upper()
                self.students[sid] = {
                    **row,
                    "student_id": sid,
                    "name": _clean_name(row["name"]),
                    "coach_id": row["coach_id"].strip().upper(),
                    "parent_ids": [p.strip().upper() for p in row.get("parent_ids", [])],
                    "status": row["status"].strip().lower(),
                }

            self.parents = {}
            for row in self._read_json("parents.json"):
                pid = row["parent_id"].strip().upper()
                self.parents[pid] = {
                    **row,
                    "parent_id": pid,
                    "name": _clean_name(row["name"]),
                    "student_ids": [s.strip().upper() for s in row.get("student_ids", [])],
                }

            self.coaches = {}
            for row in self._read_json("coaches.json"):
                cid = row["coach_id"].strip().upper()
                self.coaches[cid] = {
                    **row,
                    "coach_id": cid,
                    "name": _clean_name(row["name"]),
                    "student_ids": [s.strip().upper() for s in row.get("student_ids", [])],
                }

            self.roadmaps = {}
            for row in self._read_json("roadmaps.json"):
                sid = row["student_id"].strip().upper()
                self.roadmaps[sid] = {**row, "student_id": sid}

            # Deduplicate identical/repeated session rows by session_id (e.g., S057)
            self.sessions = {}
            for row in self._read_json("sessions.json"):
                sess_id = row["session_id"].strip().upper()
                if sess_id in self.sessions:
                    continue
                start_dt = parse_iso_datetime(row["start"], self.tz)
                self.sessions[sess_id] = {
                    **row,
                    "session_id": sess_id,
                    "student_id": row["student_id"].strip().upper(),
                    "mentor_id": row["mentor_id"].strip().upper(),
                    "start": start_dt.isoformat(),
                    "_start_dt": start_dt,
                }

            normalized_logs = []
            for row in self._read_json("progress_logs.json"):
                parsed_date = parse_flexible_date(row["date"])
                normalized_logs.append({
                    "log_id": row["log_id"].strip().upper(),
                    "student_id": row["student_id"].strip().upper(),
                    "date": parsed_date.isoformat(),
                    "text": row["text"].strip(),
                    "logged_by": row.get("logged_by", "").strip().upper(),
                })
            normalized_logs.sort(key=lambda item: (item["date"], item["log_id"]))
            self.progress_logs = normalized_logs

            # Deduplicate FAQs with identical questions by keeping the newest updated_at
            faqs_by_question: dict[str, dict[str, Any]] = {}
            for row in self._read_json("faqs.json"):
                key = " ".join(row["question"].lower().split())
                existing = faqs_by_question.get(key)
                if existing is None or row["updated_at"] > existing["updated_at"]:
                    faqs_by_question[key] = dict(row)
            self.faqs = sorted(faqs_by_question.values(), key=lambda f: f["faq_id"])

            if clear_actions:
                self.actions = []
                self._task_seq = 0
                self._feedback_seq = 0
                self.actions_log_path.write_text("", encoding="utf-8")

    def reset(self) -> None:
        """Restore original dataset and clear action log."""
        self.reload(clear_actions=True)

    def next_task_id(self) -> str:
        with self.lock:
            self._task_seq += 1
            return f"T-{self._task_seq:04d}"

    def next_feedback_id(self) -> str:
        with self.lock:
            self._feedback_seq += 1
            return f"FB-{self._feedback_seq:04d}"

    def append_action(self, record: dict[str, Any]) -> None:
        with self.lock:
            entry = {"timestamp": self.now.isoformat(), **record}
            self.actions.append(entry)
            self.actions_log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.actions_log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def monthly_reschedule_count(self, student_id: str, year: int, month: int) -> int:
        with self.lock:
            return sum(
                1
                for action in self.actions
                if action.get("tool") == "reschedule_session"
                and action.get("student_id") == student_id
                and action.get("month_key") == f"{year:04d}-{month:02d}"
            )
