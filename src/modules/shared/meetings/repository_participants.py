"""
MongoDB Repository cho người tham gia (`meeting_participants`)
và hàng đợi phê duyệt phòng chờ (`meeting_join_requests`).
"""
from __future__ import annotations

import datetime
import uuid
from typing import Any, Dict, List, Optional

from motor.motor_asyncio import AsyncIOMotorDatabase

from src.core.database_mongo import get_mongo_db
from src.modules.shared.meetings.repository import MeetingMongoRepository


class MeetingParticipantRepository:
    """Quản lý thành viên cuộc họp, trạng thái RSVP và yêu cầu xin vào phòng."""

    def __init__(self, db: Optional[AsyncIOMotorDatabase] = None) -> None:
        self.db = db or get_mongo_db()
        self.participants = self.db["meeting_participants"]
        self.join_requests = self.db["meeting_join_requests"]
        self._root_repo = MeetingMongoRepository(db=self.db)

    async def insert_participants(self, docs: List[Dict[str, Any]]) -> None:
        if not docs:
            return
        await self._root_repo.ensure_indexes()
        await self.participants.insert_many([dict(d) for d in docs])

    async def get_participants_by_meeting_ids(
        self,
        meeting_ids: List[str],
    ) -> Dict[str, List[Dict[str, Any]]]:
        if not meeting_ids:
            return {}
        await self._root_repo.ensure_indexes()
        rows = (
            await self.participants.find({"meeting_id": {"$in": meeting_ids}}, {"_id": 0})
            .sort([("created_at", 1)])
            .to_list(length=2000)
        )
        grouped: Dict[str, List[Dict[str, Any]]] = {mid: [] for mid in meeting_ids}
        for row in rows:
            grouped.setdefault(row["meeting_id"], []).append(row)
        return grouped

    async def get_participant(
        self,
        meeting_id: str,
        user_id: str,
    ) -> Optional[Dict[str, Any]]:
        await self._root_repo.ensure_indexes()
        return await self.participants.find_one(
            {"meeting_id": meeting_id, "user_id": user_id},
            {"_id": 0},
        )

    async def get_participant_by_token_hash(
        self,
        meeting_id: str,
        token_hash: str,
    ) -> Optional[Dict[str, Any]]:
        if not token_hash:
            return None
        await self._root_repo.ensure_indexes()
        return await self.participants.find_one(
            {"meeting_id": meeting_id, "personal_invite_token_hash": token_hash},
            {"_id": 0},
        )

    async def sync_invitees(
        self,
        meeting_id: str,
        host_id: str,
        desired_invitees: List[Dict[str, Any]],
    ) -> List[str]:
        """
        Đồng bộ danh sách người được mời (giữ lại trạng thái RSVP của người cũ),
        trả về danh sách user_id mới được thêm vào.
        """
        await self._root_repo.ensure_indexes()
        existing = await self.participants.find(
            {"meeting_id": meeting_id, "user_id": {"$ne": host_id}},
            {"_id": 0},
        ).to_list(length=500)
        existing_ids = {row["user_id"] for row in existing}
        desired_map = {row["user_id"]: row for row in desired_invitees if row["user_id"] != host_id}

        removed_ids = [uid for uid in existing_ids if uid not in desired_map]
        if removed_ids:
            await self.participants.delete_many(
                {"meeting_id": meeting_id, "user_id": {"$in": removed_ids}}
            )

        newly_added_ids: List[str] = []
        to_insert: List[Dict[str, Any]] = []
        for uid, doc in desired_map.items():
            if uid not in existing_ids:
                newly_added_ids.append(uid)
                to_insert.append(dict(doc))
        if to_insert:
            await self.participants.insert_many(to_insert)
        return newly_added_ids

    async def update_rsvp(
        self,
        meeting_id: str,
        user_id: str,
        rsvp_status: str,
        note: Optional[str],
        responded_at_utc: datetime.datetime,
    ) -> Optional[Dict[str, Any]]:
        await self._root_repo.ensure_indexes()
        await self.participants.update_one(
            {"meeting_id": meeting_id, "user_id": user_id},
            {
                "$set": {
                    "rsvp_status": rsvp_status,
                    "rsvp_note": note,
                    "responded_at": responded_at_utc,
                }
            },
        )
        return await self.get_participant(meeting_id, user_id)

    async def reset_accepted_to_pending(self, meeting_id: str, host_id: str) -> List[str]:
        """Khi Host dời lịch họp, reset trạng thái ACCEPTED về PENDING để mời xác nhận lại."""
        await self._root_repo.ensure_indexes()
        affected = await self.participants.find(
            {
                "meeting_id": meeting_id,
                "user_id": {"$ne": host_id},
                "rsvp_status": {"$in": ["ACCEPTED", "TENTATIVE"]},
            },
            {"_id": 0, "user_id": 1},
        ).to_list(length=500)
        affected_ids = [row["user_id"] for row in affected]
        if affected_ids:
            await self.participants.update_many(
                {"meeting_id": meeting_id, "user_id": {"$in": affected_ids}},
                {"$set": {"rsvp_status": "PENDING", "responded_at": None}},
            )
        return affected_ids

    async def update_screen_share_permission(
        self,
        meeting_id: str,
        user_id: str,
        can_share_screen: bool,
    ) -> Optional[Dict[str, Any]]:
        await self._root_repo.ensure_indexes()
        await self.participants.update_one(
            {"meeting_id": meeting_id, "user_id": user_id},
            {"$set": {"can_share_screen": bool(can_share_screen)}},
        )
        return await self.get_participant(meeting_id, user_id)

    async def upsert_knock_request(
        self,
        meeting_id: str,
        room_code: str,
        knock_key: str,
        user_id: Optional[str],
        guest_name: str,
        access_via: str,
    ) -> Dict[str, Any]:
        await self._root_repo.ensure_indexes()
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        existing = await self.join_requests.find_one(
            {
                "meeting_id": meeting_id,
                "knock_key": knock_key,
                "status": "WAITING_APPROVAL",
            },
            {"_id": 0},
        )
        if existing:
            await self.join_requests.update_one(
                {"id": existing["id"]},
                {"$set": {"guest_name": guest_name, "updated_at": now_utc}},
            )
            existing["guest_name"] = guest_name
            return existing

        doc = {
            "id": str(uuid.uuid4()),
            "meeting_id": meeting_id,
            "room_code": room_code,
            "knock_key": knock_key,
            "user_id": user_id,
            "guest_name": guest_name,
            "access_via": access_via,
            "status": "WAITING_APPROVAL",
            "can_share_screen": False,
            "room_join_ticket": None,
            "created_at": now_utc,
            "updated_at": now_utc,
            "decided_at": None,
            "decided_by": None,
        }
        await self.join_requests.insert_one(dict(doc))
        return doc

    async def get_knock_by_id(self, knock_id: str) -> Optional[Dict[str, Any]]:
        await self._root_repo.ensure_indexes()
        return await self.join_requests.find_one({"id": knock_id}, {"_id": 0})

    async def list_waiting_knocks(self, meeting_id: str) -> List[Dict[str, Any]]:
        await self._root_repo.ensure_indexes()
        return (
            await self.join_requests.find(
                {"meeting_id": meeting_id, "status": "WAITING_APPROVAL"},
                {"_id": 0},
            )
            .sort([("created_at", 1)])
            .to_list(length=100)
        )

    async def decide_knock(
        self,
        knock_id: str,
        status: str,
        decided_by: str,
        can_share_screen: bool,
        room_join_ticket: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        await self._root_repo.ensure_indexes()
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        await self.join_requests.update_one(
            {"id": knock_id},
            {
                "$set": {
                    "status": status,
                    "decided_by": decided_by,
                    "decided_at": now_utc,
                    "updated_at": now_utc,
                    "can_share_screen": bool(can_share_screen),
                    "room_join_ticket": room_join_ticket,
                }
            },
        )
        return await self.get_knock_by_id(knock_id)
