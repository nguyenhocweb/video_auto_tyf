"""
Integration tests cho cổng Passcode/Token Invite, Waiting Room phê duyệt
và ép quyền chia sẻ màn hình (Screen Share Enforcement) qua WebSocket.
"""
from __future__ import annotations

import datetime
import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

TEST_CUR_DIR = Path(__file__).resolve().parent
if str(TEST_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(TEST_CUR_DIR))

from fake_mongo import FakeMongoDatabase  # noqa: E402
from src.core.utils.date_utils import VN_TZ  # noqa: E402
from src.modules.shared.meetings import security  # noqa: E402
from test_meetings import auth_header, make_test_client  # noqa: E402


class MeetingRoomGateAndWebSocketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake_db = FakeMongoDatabase()
        self.client = make_test_client(self.fake_db)

    def test_passcode_token_waiting_room_and_screen_share_ws(self) -> None:
        start = datetime.datetime.now(VN_TZ) + datetime.timedelta(hours=1)
        end = start + datetime.timedelta(hours=1)

        res = self.client.post(
            "/api/v1/shared/meetings",
            headers=auth_header("user-host"),
            json={
                "title": "Họp Sprint Review",
                "meeting_mode": "ONLINE",
                "start_time": start.isoformat(),
                "end_time": end.isoformat(),
                "passcode": "889900",
                "allow_screen_share": False,
                "screen_share_policy": "REQUIRE_APPROVAL",
                "participant_ids": ["user-a", "user-b"],
            },
        )
        self.assertEqual(res.status_code, 201, res.text)
        meeting = res.json()
        meeting_id = meeting["id"]
        room_code = meeting["room_code"]

        a_detail = self.client.get(f"/api/v1/shared/meetings/{meeting_id}", headers=auth_header("user-a")).json()
        self.assertIsNone(a_detail["passcode"])
        self.assertIsNone(a_detail["share_join_url"])
        a_invite = parse_qs(urlparse(a_detail["my_join_url"]).query)["invite"][0]

        # Pending user A cannot bypass passcode yet
        gate1 = self.client.post(
            f"/api/v1/shared/meetings/rooms/{room_code}/access",
            headers=auth_header("user-a"),
            json={"invite_token": a_invite},
        )
        self.assertEqual(gate1.json()["access_state"], "PASSCODE_REQUIRED")

        # User A ACCEPTS -> bypasses passcode & waits for Host to open
        self.client.post(
            f"/api/v1/shared/meetings/{meeting_id}/rsvp",
            headers=auth_header("user-a"),
            json={"status": "ACCEPTED"},
        )
        gate2 = self.client.post(
            f"/api/v1/shared/meetings/rooms/{room_code}/access",
            headers=auth_header("user-a"),
            json={"invite_token": a_invite},
        )
        self.assertEqual(gate2.json()["access_state"], "WAIT_HOST_START")
        self.assertTrue(gate2.json()["can_bypass_passcode"])

        # User B trying User A's invite link still hits PASSCODE_REQUIRED
        stolen = self.client.post(
            f"/api/v1/shared/meetings/rooms/{room_code}/access",
            headers=auth_header("user-b"),
            json={"invite_token": a_invite},
        )
        self.assertEqual(stolen.json()["access_state"], "PASSCODE_REQUIRED")

        # Brute-force rate limiter -> 5 fails -> 429 on 6th
        for _ in range(5):
            bad = self.client.post(
                f"/api/v1/shared/meetings/rooms/{room_code}/access",
                json={"passcode": "wrong1", "guest_name": "Khach Brute"},
            )
            self.assertEqual(bad.status_code, 401)
        blocked = self.client.post(
            f"/api/v1/shared/meetings/rooms/{room_code}/access",
            json={"passcode": "889900", "guest_name": "Khach Brute"},
        )
        self.assertEqual(blocked.status_code, 429)

        # Guest with valid passcode enters Waiting Room, Host opens room & approves knock
        security.passcode_rate_limiter._attempts.clear()
        knock_res = self.client.post(
            f"/api/v1/shared/meetings/rooms/{room_code}/access",
            json={"passcode": "889900", "guest_name": "Khach Ngoai"},
        )
        knock = knock_res.json()
        self.assertEqual(knock["access_state"], "WAITING_APPROVAL")

        self.client.post(f"/api/v1/shared/meetings/{meeting_id}/room/open", headers=auth_header("user-host"))
        admit = self.client.post(
            f"/api/v1/shared/meetings/{meeting_id}/room/knocks/{knock['knock_id']}/decision",
            headers=auth_header("user-host"),
            json={"decision": "APPROVE", "allow_screen_share": False},
        )
        self.assertEqual(admit.status_code, 200)
        poll = self.client.get(
            f"/api/v1/shared/meetings/rooms/{room_code}/knock-status/{knock['knock_id']}?knock_token={knock['knock_token']}"
        )
        self.assertEqual(poll.json()["status"], "APPROVED")
        self.assertTrue(poll.json()["room_join_ticket"])

        # User A enters LIVE WebSocket & tests server-side screen-share block + host force stop
        a_live = self.client.post(
            f"/api/v1/shared/meetings/rooms/{room_code}/access",
            headers=auth_header("user-a"),
            json={"invite_token": a_invite},
        ).json()
        self.assertEqual(a_live["access_state"], "ENTER_LIVE")

        with self.client.websocket_connect(
            f"/api/v1/ws/meetings/room/{room_code}?ticket={a_live['room_join_ticket']}"
        ) as ws_a:
            self.assertEqual(ws_a.receive_json()["event"], "ROOM_WELCOME")

            ws_a.send_json({"event": "SCREEN_SHARE_START"})
            self.assertEqual(ws_a.receive_json()["event"], "FORCE_STOP_SCREEN_SHARE")

            self.client.patch(
                f"/api/v1/shared/meetings/{meeting_id}/room/settings",
                headers=auth_header("user-host"),
                json={"allow_screen_share": True},
            )
            self.assertEqual(ws_a.receive_json()["event"], "ROOM_SETTINGS_UPDATED")

            self.client.patch(
                f"/api/v1/shared/meetings/{meeting_id}/participants/user-a/permissions",
                headers=auth_header("user-host"),
                json={"can_share_screen": True},
            )
            perm_evt = ws_a.receive_json()
            self.assertTrue(perm_evt["peer"]["can_share_screen"])

            ws_a.send_json({"event": "SCREEN_SHARE_START"})
            self.assertTrue(ws_a.receive_json()["peer"]["screen_sharing"])

            self.client.patch(
                f"/api/v1/shared/meetings/{meeting_id}/room/settings",
                headers=auth_header("user-host"),
                json={"allow_screen_share": False},
            )
            evts = {ws_a.receive_json()["event"], ws_a.receive_json()["event"]}
            self.assertIn("FORCE_STOP_SCREEN_SHARE", evts)
