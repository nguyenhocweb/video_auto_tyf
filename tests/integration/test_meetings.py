"""
Integration tests cho Đặt lịch họp, Conflict Check, RSVP, Reschedule, ICS và Reminder Worker.
"""
from __future__ import annotations

import asyncio
import datetime
import sys
import unittest
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI
from fastapi.testclient import TestClient

BE_DIR = Path(__file__).resolve().parents[2]
TEST_CUR_DIR = Path(__file__).resolve().parent
for _p in (str(BE_DIR), str(TEST_CUR_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fake_mongo import FakeMongoDatabase  # noqa: E402
from src.core import database_mongo  # noqa: E402
from src.core.utils.date_utils import VN_TZ  # noqa: E402
from src.modules.shared.auth import repository as auth_repo_mod  # noqa: E402
from src.modules.shared.auth.security import create_access_token  # noqa: E402
from src.modules.shared.meetings import (  # noqa: E402
    meet_ws,
    reminder_worker,
    repository,
    repository_participants,
    security,
)
from src.modules.shared.meetings.room_router import meeting_rooms_router, meeting_ws_router  # noqa: E402
from src.modules.shared.meetings.router import meetings_router  # noqa: E402
from src.modules.shared.notifications import repository as notify_repo_mod  # noqa: E402

USERS: Dict[str, Dict[str, Any]] = {
    "user-host": {"id": "user-host", "email": "host@example.com", "full_name": "Chu Phong", "role": "CREATOR", "status": "ACTIVE", "is_active": True},
    "user-a": {"id": "user-a", "email": "a@example.com", "full_name": "Nguyen Van A", "role": "CREATOR", "status": "ACTIVE", "is_active": True},
    "user-b": {"id": "user-b", "email": "b@example.com", "full_name": "Tran Thi B", "role": "CREATOR", "status": "ACTIVE", "is_active": True},
    "user-stranger": {"id": "user-stranger", "email": "stranger@example.com", "full_name": "Nguoi La", "role": "CREATOR", "status": "ACTIVE", "is_active": True},
}


def make_test_client(fake_db: FakeMongoDatabase) -> TestClient:
    for uid, u in USERS.items():
        fake_db["users"].rows.append(dict(u, _id=uid))
    repository.MeetingMongoRepository._indexes_ready = False
    database_mongo.MongoDBManager.get_database = classmethod(lambda cls: fake_db)
    database_mongo.get_mongo_db = lambda: fake_db
    repository.get_mongo_db = lambda: fake_db
    repository_participants.get_mongo_db = lambda: fake_db
    notify_repo_mod.get_mongo_db = lambda: fake_db
    auth_repo_mod.get_mongo_db = lambda: fake_db
    meet_ws.MeetRoomWSManager._instance = None
    security.passcode_rate_limiter._attempts.clear()

    app = FastAPI()
    app.include_router(meetings_router, prefix="/api/v1")
    app.include_router(meeting_rooms_router, prefix="/api/v1")
    app.include_router(meeting_ws_router, prefix="/api/v1")
    return TestClient(app)


def auth_header(user_id: str) -> Dict[str, str]:
    u = USERS[user_id]
    token = create_access_token({"sub": u["id"], "email": u["email"], "role": u["role"], "full_name": u["full_name"]})
    return {"Authorization": f"Bearer {token}"}


class MeetingSchedulerIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake_db = FakeMongoDatabase()
        self.client = make_test_client(self.fake_db)

    def test_create_list_rsvp_reschedule_cancel_and_ics(self) -> None:
        start = datetime.datetime.now(VN_TZ) + datetime.timedelta(hours=2)
        end = start + datetime.timedelta(hours=1)

        res = self.client.post(
            "/api/v1/shared/meetings",
            headers=auth_header("user-host"),
            json={
                "title": "Họp Kế hoạch Tuần",
                "description": "Chốt KPI Q4",
                "meeting_mode": "ONLINE",
                "start_time": start.isoformat(),
                "end_time": end.isoformat(),
                "passcode": "654321",
                "participant_ids": ["user-a", "user-b"],
            },
        )
        self.assertEqual(res.status_code, 201, res.text)
        meeting = res.json()
        meeting_id = meeting["id"]
        self.assertEqual(meeting["passcode"], "654321")
        self.assertTrue(meeting["share_join_url"])
        self.assertTrue(meeting["start_time"].endswith("+07:00"))

        notifs = [n for n in self.fake_db["notifications"].rows if n["type"] == "MEETING_INVITED"]
        self.assertEqual(len(notifs), 2)

        # IDOR check for stranger
        stranger_res = self.client.get(f"/api/v1/shared/meetings/{meeting_id}", headers=auth_header("user-stranger"))
        self.assertEqual(stranger_res.status_code, 403)

        # User A accepts RSVP, checks conflict endpoint for overlapping slot
        rsvp_res = self.client.post(
            f"/api/v1/shared/meetings/{meeting_id}/rsvp",
            headers=auth_header("user-a"),
            json={"status": "ACCEPTED"},
        )
        self.assertEqual(rsvp_res.status_code, 200)

        conflict_res = self.client.post(
            "/api/v1/shared/meetings/conflicts/check",
            headers=auth_header("user-host"),
            json={
                "start_time": (start + datetime.timedelta(minutes=15)).isoformat(),
                "end_time": (end + datetime.timedelta(minutes=15)).isoformat(),
                "participant_ids": ["user-a"],
                "meeting_mode": "ONLINE",
            },
        )
        self.assertEqual(conflict_res.status_code, 200)
        self.assertTrue(conflict_res.json()["has_participant_conflict"])

        # Reschedule resets ACCEPTED -> PENDING
        resched = self.client.patch(
            f"/api/v1/shared/meetings/{meeting_id}",
            headers=auth_header("user-host"),
            json={
                "start_time": (start + datetime.timedelta(hours=3)).isoformat(),
                "end_time": (end + datetime.timedelta(hours=3)).isoformat(),
            },
        )
        self.assertEqual(resched.status_code, 200)
        a_part = [p for p in resched.json()["participants"] if p["user_id"] == "user-a"][0]
        self.assertEqual(a_part["rsvp_status"], "PENDING")

        ics_res = self.client.get(f"/api/v1/shared/meetings/{meeting_id}/ics", headers=auth_header("user-a"))
        self.assertEqual(ics_res.status_code, 200)
        self.assertIn("TZID:Asia/Ho_Chi_Minh", ics_res.text)

        cancel_res = self.client.post(
            f"/api/v1/shared/meetings/{meeting_id}/cancel",
            headers=auth_header("user-host"),
            json={"reason": "Dời sang tuần sau"},
        )
        self.assertEqual(cancel_res.status_code, 200)
        self.assertEqual(cancel_res.json()["status"], "CANCELLED")

    def test_offline_room_conflict_and_reject_online_open(self) -> None:
        start = datetime.datetime.now(VN_TZ) + datetime.timedelta(hours=3)
        end = start + datetime.timedelta(hours=1)
        r1 = self.client.post(
            "/api/v1/shared/meetings",
            headers=auth_header("user-host"),
            json={
                "title": "Họp Offline 1",
                "meeting_mode": "OFFLINE",
                "location": "Phòng Họp Alpha",
                "start_time": start.isoformat(),
                "end_time": end.isoformat(),
            },
        )
        self.assertEqual(r1.status_code, 201)
        m1 = r1.json()
        self.assertIsNone(m1["room_code"])

        open_off = self.client.post(f"/api/v1/shared/meetings/{m1['id']}/room/open", headers=auth_header("user-host"))
        self.assertEqual(open_off.status_code, 400)

        r2 = self.client.post(
            "/api/v1/shared/meetings",
            headers=auth_header("user-a"),
            json={
                "title": "Họp Trùng Phòng",
                "meeting_mode": "OFFLINE",
                "location": "  phòng   họp alpha ",
                "start_time": (start + datetime.timedelta(minutes=15)).isoformat(),
                "end_time": (end + datetime.timedelta(minutes=15)).isoformat(),
            },
        )
        self.assertEqual(r2.status_code, 409)

    def test_reminder_worker_idempotency(self) -> None:
        soon = datetime.datetime.now(VN_TZ) + datetime.timedelta(minutes=10)
        end = soon + datetime.timedelta(hours=1)
        res = self.client.post(
            "/api/v1/shared/meetings",
            headers=auth_header("user-host"),
            json={
                "title": "Họp Sắp Diễn Ra",
                "meeting_mode": "ONLINE",
                "start_time": soon.isoformat(),
                "end_time": end.isoformat(),
                "participant_ids": ["user-a"],
            },
        )
        self.assertEqual(res.status_code, 201)
        sched = reminder_worker.MeetingReminderScheduler()
        asyncio.run(sched.run_once())
        asyncio.run(sched.run_once())
        reminders = [n for n in self.fake_db["notifications"].rows if n["type"] == "MEETING_REMINDER"]
        self.assertEqual(len(reminders), 2)
