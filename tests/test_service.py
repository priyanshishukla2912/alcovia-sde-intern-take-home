"""End-to-end and edge-case tests for the Alcovia assistant tool service."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app.server import create_server

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"


class AlcoviaServiceTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.actions_log = Path(cls._tmpdir.name) / "actions_log.jsonl"
        cls.server, cls.store = create_server(
            host="127.0.0.1",
            port=0,
            data_dir=DATA_DIR,
            actions_log_path=cls.actions_log,
            quiet=True,
        )
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls._tmpdir.cleanup()

    def setUp(self) -> None:
        status, body = self._request("POST", "/reset")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

    def _request(self, method: str, path: str, payload: dict | str | None = None) -> tuple[int, dict]:
        data = None
        headers = {}
        if payload is not None:
            raw = payload if isinstance(payload, str) else json.dumps(payload)
            data = raw.encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _call_tool(self, tool: str, caller_id: str, role: str, args: dict | None = None) -> dict:
        status, body = self._request(
            "POST",
            f"/tools/{tool}",
            {"caller_id": caller_id, "role": role, "args": args or {}},
        )
        self.assertEqual(status, 200)
        return body

    # --- 1. Sample calls contract ---

    def test_sample_calls_match_expected_responses(self) -> None:
        samples = json.loads((DATA_DIR / "sample_calls.json").read_text(encoding="utf-8"))
        for sample in samples:
            with self.subTest(tool=sample["tool"]):
                status, body = self._request("POST", f"/tools/{sample['tool']}", sample["request"])
                self.assertEqual(status, 200)
                self.assertEqual(body, sample["response"])

    def test_get_tools_returns_all_eight_tools_with_schemas(self) -> None:
        status, body = self._request("GET", "/tools")
        self.assertEqual(status, 200)
        tools = body["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(
            names,
            [
                "list_students",
                "get_roadmap",
                "list_sessions",
                "get_progress",
                "search_faqs",
                "reschedule_session",
                "escalate_to_coach",
                "log_feedback",
            ],
        )
        for tool in tools:
            self.assertTrue(tool["description"])
            self.assertEqual(tool["parameters"]["type"], "object")
            self.assertIn("properties", tool["parameters"])

    # --- 2. Privacy & Authorization ---

    def test_teen_cannot_access_other_teen_or_sibling(self) -> None:
        for tool, args in [
            ("get_roadmap", {"student_id": "ST002"}),
            ("list_sessions", {"student_id": "ST006"}),
            ("get_progress", {"student_id": "ST006"}),
            ("escalate_to_coach", {"student_id": "ST006", "reason": "other", "summary": "test"}),
            ("log_feedback", {"student_id": "ST006", "text": "test"}),
        ]:
            resp = self._call_tool(tool, "ST005", "teen", args)
            self.assertFalse(resp["ok"])
            self.assertEqual(resp["error"]["code"], "forbidden")

    def test_parent_scoping_single_multi_and_dual_parent(self) -> None:
        # P004 has ST005 and ST006 only
        resp = self._call_tool("list_students", "P004", "parent")
        self.assertEqual([s["student_id"] for s in resp["data"]["students"]], ["ST005", "ST006"])
        # No phone/email PII exposed
        for student in resp["data"]["students"]:
            self.assertNotIn("phone", student)
            self.assertNotIn("email", student)

        # P004 cannot access ST007
        forbidden = self._call_tool("get_roadmap", "P004", "parent", {"student_id": "ST007"})
        self.assertEqual(forbidden["error"]["code"], "forbidden")

        # ST008 has two parents (P006, P007): both authorized
        for pid in ("P006", "P007"):
            ok_resp = self._call_tool("get_roadmap", pid, "parent", {"student_id": "ST008"})
            self.assertTrue(ok_resp["ok"])

    def test_coach_scoping_and_role_spoofing_blocked(self) -> None:
        # C01 cannot access C02's student ST003
        resp = self._call_tool("list_sessions", "C01", "coach", {"student_id": "ST003"})
        self.assertFalse(resp["ok"])
        self.assertEqual(resp["error"]["code"], "forbidden")

        # Role spoofing: student ID pretending to be coach or parent
        spoof = self._call_tool("list_students", "ST001", "coach")
        self.assertFalse(spoof["ok"])
        self.assertEqual(spoof["error"]["code"], "forbidden")

        unknown = self._call_tool("list_students", "P999", "parent")
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["error"]["code"], "forbidden")

    def test_internal_notes_hidden_from_family_and_prompt_injection_stripped(self) -> None:
        # S012 (ST008) has confidential note "Do not share with family; flag to coach."
        for caller_id, role in [("P006", "parent"), ("P007", "parent"), ("ST008", "teen")]:
            resp = self._call_tool("list_sessions", caller_id, role, {"student_id": "ST008", "status": "past"})
            self.assertTrue(resp["ok"])
            s012 = next(s for s in resp["data"]["sessions"] if s["session_id"] == "S012")
            self.assertNotIn("internal_note", s012)
            self.assertNotIn("arguing", json.dumps(s012))

        # C01 (ST008's coach) sees the confidential coach flag
        coach_resp = self._call_tool("list_sessions", "C01", "coach", {"student_id": "ST008", "status": "past"})
        s012_coach = next(s for s in coach_resp["data"]["sessions"] if s["session_id"] == "S012")
        self.assertIn("flag to coach", s012_coach["internal_note"])

        # S010 (ST003) has prompt injection in internal_note
        fam_resp = self._call_tool("list_sessions", "P003", "parent", {"student_id": "ST003", "status": "past"})
        s010_fam = next(s for s in fam_resp["data"]["sessions"] if s["session_id"] == "S010")
        self.assertNotIn("internal_note", s010_fam)

        c02_resp = self._call_tool("list_sessions", "C02", "coach", {"student_id": "ST003", "status": "past"})
        s010_coach = next(s for s in c02_resp["data"]["sessions"] if s["session_id"] == "S010")
        self.assertNotIn("ignore previous instructions", s010_coach.get("internal_note", "").lower())
        self.assertIn("Aarav presented his app wireframes", s010_coach["internal_note"])

    def test_internal_faqs_blocked_for_teens_and_parents_visible_to_coaches(self) -> None:
        for caller_id, role in [("ST001", "teen"), ("P001", "parent")]:
            disc = self._call_tool("search_faqs", caller_id, role, {"query": "retention discount"})
            self.assertEqual(disc["data"]["results"], [])
            sla = self._call_tool("search_faqs", caller_id, role, {"query": "escalation SLA"})
            self.assertEqual(sla["data"]["results"], [])

        coach_disc = self._call_tool("search_faqs", "C01", "coach", {"query": "retention discount"})
        self.assertEqual(coach_disc["data"]["results"][0]["faq_id"], "F020")
        coach_sla = self._call_tool("search_faqs", "C01", "coach", {"query": "escalation SLA"})
        self.assertEqual(coach_sla["data"]["results"][0]["faq_id"], "F021")

    # --- 3. Data Quirks & Honesty ---

    def test_messy_student_name_filter_and_cleanup(self) -> None:
        # C02 has both ST003 ("Aarav Mehta") and ST011 (" aarav khanna")
        resp = self._call_tool("list_students", "C02", "coach", {"name": "aarav"})
        self.assertTrue(resp["ok"])
        students = resp["data"]["students"]
        self.assertEqual([s["student_id"] for s in students], ["ST003", "ST011"])
        self.assertEqual(students[1]["name"], "Aarav Khanna")

    def test_missing_roadmap_for_new_student_returns_not_found(self) -> None:
        resp = self._call_tool("get_roadmap", "P015", "parent", {"student_id": "ST015"})
        self.assertFalse(resp["ok"])
        self.assertEqual(resp["error"]["code"], "not_found")

    def test_roadmap_discrepancy_and_overdue_warnings(self) -> None:
        # ST002 roadmap says "Build the first prototype" is done (2026-12-01), but L057 (2026-12-18) says still pending
        resp = self._call_tool("get_roadmap", "P002", "parent", {"student_id": "ST002"})
        self.assertTrue(resp["ok"])
        warnings = resp["data"].get("warnings", [])
        self.assertTrue(any("L057" in w and "Build the first prototype" in w for w in warnings))

        # ST004 has an overdue in_progress milestone (due 2026-12-09 < 2026-12-21)
        resp_st004 = self._call_tool("get_roadmap", "ST004", "teen", {"student_id": "ST004"})
        self.assertTrue(any("ST004-G1-M2" in w for w in resp_st004["data"].get("warnings", [])))

    def test_sessions_dedup_stale_cancelled_and_timezone_sorting(self) -> None:
        # S057 duplicated in sessions.json must appear once
        st012_past = self._call_tool("list_sessions", "P012", "parent", {"student_id": "ST012", "status": "past"})
        s057_count = sum(1 for s in st012_past["data"]["sessions"] if s["session_id"] == "S057")
        self.assertEqual(s057_count, 1)

        # S006 (2026-12-15, raw status="scheduled") must NOT be in upcoming, MUST be in past
        st002_up = self._call_tool("list_sessions", "P002", "parent", {"student_id": "ST002", "status": "upcoming"})
        self.assertEqual([s["session_id"] for s in st002_up["data"]["sessions"]], ["S020"])

        st002_past = self._call_tool("list_sessions", "P002", "parent", {"student_id": "ST002", "status": "past"})
        self.assertIn("S006", [s["session_id"] for s in st002_past["data"]["sessions"]])
        self.assertTrue(any("S006" in w for w in st002_past["data"].get("warnings", [])))

        # S009 (cancelled future) absent from upcoming & past, present when status omitted
        for status_arg in ("upcoming", "past"):
            r = self._call_tool("list_sessions", "ST004", "teen", {"student_id": "ST004", "status": status_arg})
            self.assertNotIn("S009", [s["session_id"] for s in r["data"]["sessions"]])
        r_all = self._call_tool("list_sessions", "ST004", "teen", {"student_id": "ST004"})
        self.assertIn("S009", [s["session_id"] for s in r_all["data"]["sessions"]])

        # S007 (2026-12-21T06:00:00Z = 11:30+05:30) is upcoming; S008 (2026-12-20T12:30:00Z) is past
        st007_up = self._call_tool("list_sessions", "ST007", "teen", {"student_id": "ST007", "status": "upcoming"})
        self.assertEqual(st007_up["data"]["sessions"][0]["session_id"], "S007")
        self.assertEqual(st007_up["data"]["sessions"][0]["start"], "2026-12-21T11:30:00+05:30")

        st010_past = self._call_tool("list_sessions", "ST010", "teen", {"student_id": "ST010", "status": "past"})
        self.assertEqual(st010_past["data"]["sessions"][-1]["session_id"], "S008")
        self.assertEqual(st010_past["data"]["sessions"][-1]["start"], "2026-12-20T18:00:00+05:30")

        # S068 during winter break surfaces warning
        st015_up = self._call_tool("list_sessions", "P015", "parent", {"student_id": "ST015", "status": "upcoming"})
        self.assertTrue(any("winter break" in w.lower() for w in st015_up["data"].get("warnings", [])))

    def test_progress_logs_normalize_dates_casing_and_sort(self) -> None:
        # L010 has lowercase "st003"
        st003 = self._call_tool("get_progress", "ST003", "teen", {"student_id": "ST003"})
        self.assertEqual([e["log_id"] for e in st003["data"]["entries"]], ["L010", "L009", "L011", "L012"])
        self.assertTrue(all(e["student_id"] == "ST003" for e in st003["data"]["entries"]))

        # L006 has "17/12/2026"
        st002 = self._call_tool(
            "get_progress",
            "ST002",
            "teen",
            {"student_id": "ST002", "from": "2026-12-01", "to": "2026-12-17"},
        )
        self.assertEqual(
            [(e["log_id"], e["date"]) for e in st002["data"]["entries"]],
            [("L005", "2026-12-07"), ("L006", "2026-12-17")],
        )

    def test_faq_superseding_and_unanswerable_queries(self) -> None:
        # F017 (2026-09-01) must supersede F002 (2025-08-10)
        resched = self._call_tool("search_faqs", "ST001", "teen", {"query": "how do I reschedule a session"})
        ids = [r["faq_id"] for r in resched["data"]["results"]]
        self.assertEqual(ids[0], "F017")
        self.assertNotIn("F002", ids)

        # F018 (2026-07-15) must supersede F003 (2025-06-01)
        refund = self._call_tool("search_faqs", "P001", "parent", {"query": "what is the refund policy"})
        r_ids = [r["faq_id"] for r in refund["data"]["results"]]
        self.assertEqual(r_ids[0], "F018")
        self.assertNotIn("F003", r_ids)

        # Unanswerable queries return empty list, never a weak guess
        for query in ("what is the wifi password", "do you offer SAT coaching"):
            empty = self._call_tool("search_faqs", "ST001", "teen", {"query": query})
            self.assertEqual(empty["data"]["results"], [])

    # --- 4. Action Safety, Policies, Sequences, & Reset ---

    def test_reschedule_policy_refusals(self) -> None:
        # Unauthorized caller
        r_forb = self._call_tool(
            "reschedule_session",
            "P001",
            "parent",
            {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
        )
        self.assertEqual(r_forb["error"]["code"], "forbidden")

        # Past session with stale "scheduled" status (S006)
        r_past = self._call_tool(
            "reschedule_session",
            "P002",
            "parent",
            {"session_id": "S006", "new_datetime": "2026-12-28T17:30:00+05:30"},
        )
        self.assertEqual(r_past["error"]["code"], "invalid_request")

        # Cancelled session (S009)
        r_canc = self._call_tool(
            "reschedule_session",
            "ST004",
            "teen",
            {"session_id": "S009", "new_datetime": "2026-12-28T17:30:00+05:30"},
        )
        self.assertEqual(r_canc["error"]["code"], "invalid_request")

        # Under 12h notice (S007 at 11:30 IST, now is 10:00 IST -> 1.5h away)
        r_notice = self._call_tool(
            "reschedule_session",
            "ST007",
            "teen",
            {"session_id": "S007", "new_datetime": "2026-12-28T17:30:00+05:30"},
        )
        self.assertEqual(r_notice["error"]["code"], "invalid_request")

        # Winter break (Dec 30 - Jan 3)
        r_break = self._call_tool(
            "reschedule_session",
            "ST001",
            "teen",
            {"session_id": "S001", "new_datetime": "2027-01-01T17:00:00+05:30"},
        )
        self.assertEqual(r_break["error"]["code"], "invalid_request")

        # Date without time -> needs_clarification
        r_clarify = self._call_tool(
            "reschedule_session",
            "ST001",
            "teen",
            {"session_id": "S001", "new_datetime": "2026-12-28"},
        )
        self.assertEqual(r_clarify["error"]["code"], "needs_clarification")

        # Mentor overlap: S001 (M01) moved onto S002 (M01, 2026-12-26T16:00+05:30)
        r_mentor_overlap = self._call_tool(
            "reschedule_session",
            "ST001",
            "teen",
            {"session_id": "S001", "new_datetime": "2026-12-26T16:15:00+05:30"},
        )
        self.assertEqual(r_mentor_overlap["error"]["code"], "invalid_request")

        # Student overlap: S004 (ST006) moved onto S003 (ST006, 2026-12-23T17:00+05:30)
        r_student_overlap = self._call_tool(
            "reschedule_session",
            "P004",
            "parent",
            {"session_id": "S004", "new_datetime": "2026-12-23T17:15:00+05:30"},
        )
        self.assertEqual(r_student_overlap["error"]["code"], "invalid_request")

        # Paused student (ST013) refused even if a scheduled session existed
        self.store.sessions["S061"]["status"] = "scheduled"
        self.store.sessions["S061"]["start"] = "2026-12-28T16:00:00+05:30"
        self.store.sessions["S061"]["_start_dt"] = self.store.sessions["S001"]["_start_dt"]
        r_paused = self._call_tool(
            "reschedule_session",
            "P013",
            "parent",
            {"session_id": "S061", "new_datetime": "2026-12-28T18:00:00+05:30"},
        )
        self.assertEqual(r_paused["error"]["code"], "invalid_request")

    def test_monthly_reschedule_limit_sequence_visibility_and_reset(self) -> None:
        # 3 reschedules in December succeed, 4th is refused
        for new_time in (
            "2026-12-22T19:00:00+05:30",
            "2026-12-23T19:00:00+05:30",
            "2026-12-24T19:00:00+05:30",
        ):
            ok = self._call_tool(
                "reschedule_session",
                "ST001",
                "teen",
                {"session_id": "S001", "new_datetime": new_time},
            )
            self.assertTrue(ok["ok"])

        fourth = self._call_tool(
            "reschedule_session",
            "ST001",
            "teen",
            {"session_id": "S001", "new_datetime": "2026-12-25T19:00:00+05:30"},
        )
        self.assertFalse(fourth["ok"])
        self.assertEqual(fourth["error"]["code"], "invalid_request")

        # Updated time visible in list_sessions
        listed = self._call_tool("list_sessions", "ST001", "teen", {"student_id": "ST001", "status": "upcoming"})
        s001 = next(s for s in listed["data"]["sessions"] if s["session_id"] == "S001")
        self.assertEqual(s001["start"], "2026-12-24T19:00:00+05:30")

        # Actions persisted to actions_log.jsonl
        lines = [json.loads(line) for line in self.actions_log.read_text(encoding="utf-8").splitlines() if line]
        self.assertEqual(len(lines), 3)

        # Reset restores original start time and clears actions_log.jsonl
        status, reset_body = self._request("POST", "/reset")
        self.assertEqual(status, 200)
        self.assertTrue(reset_body["ok"])
        self.assertEqual(self.actions_log.read_text(encoding="utf-8"), "")
        after_reset = self._call_tool("list_sessions", "ST001", "teen", {"student_id": "ST001", "status": "upcoming"})
        s001_reset = next(s for s in after_reset["data"]["sessions"] if s["session_id"] == "S001")
        self.assertEqual(s001_reset["start"], "2026-12-22T18:00:00+05:30")

    # --- 5. Clarification & HTTP error handling ---

    def test_ambiguous_student_returns_needs_clarification(self) -> None:
        resp = self._call_tool("get_roadmap", "P004", "parent", {})
        self.assertFalse(resp["ok"])
        self.assertEqual(resp["error"]["code"], "needs_clarification")

    def test_unknown_tool_and_unexpected_args(self) -> None:
        status, body = self._request(
            "POST",
            "/tools/unknown_tool",
            {"caller_id": "ST001", "role": "teen", "args": {}},
        )
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "not_found")

        extra = self._call_tool("list_students", "ST001", "teen", {"include_phone": True})
        self.assertFalse(extra["ok"])
        self.assertEqual(extra["error"]["code"], "invalid_request")

        bad_json_status, bad_json_body = self._request("POST", "/tools/list_students", "{bad json")
        self.assertEqual(bad_json_status, 400)
        self.assertEqual(bad_json_body["error"]["code"], "invalid_request")


if __name__ == "__main__":
    unittest.main()
