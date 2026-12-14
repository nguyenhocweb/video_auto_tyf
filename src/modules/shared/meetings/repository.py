"""
MongoDB Repository chính cho bảng `meetings` và `meeting_audit_logs`.
"""
from __future__ import annotations

import datetime
import re
from typing import Any, Dict, List, Optional, Tuple

from motor.motor_asyncio import AsyncIOMotorDatabase

from src.core.database_mongo import get_mongo_db


def ensure_utc_dt(dt: datetime.datetime) -> datetime.datetime:
    """Đảm bảo datetime đọc từ MongoDB luôn có tzinfo UTC để tính toán an toàn."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def normalize_location_key(location: Optional[str]) -> Optional[str]:
    """Chuẩn hóa tên phòng offline để phát hiện trùng lịch chính xác."""
    if not location:
        return None
    cleaned = re.sub(r"\s+", " ", location.strip().lower())
    return cleaned or None


class MeetingMongoRepository:
    """Quản lý truy vấn cuộc họp, kiểm tra trùng phòng và audit logs."""

    _indexes_ready: bool = False

    def __init__(self, db: Optional[AsyncIOMotorDatabase] = None) -> None:
        self.db = db or get_mongo_db()
        self.meetings = self.db["meetings"]
        self.participants = self.db["meeting_participants"]
        self.join_requests = self.db["meeting_join_requests"]
        self.audit_logs = self.db["meeting_audit_logs"]

    async def ensure_indexes(self) -> None:
        """Khởi tạo indexes cần thiết (idempotent)."""
        if MeetingMongoRepository._indexes_ready:
            return
        await self.meetings.create_index("id", unique=True)
        await self.meetings.create_index("room_code", unique=True, sparse=True)
        await self.meetings.create_index([("status", 1), ("start_time", 1), ("end_time", 1)])
        await self.meetings.create_index("host_id")
        await self.meetings.create_index([("location_normalized", 1), ("start_time", 1)])
        await self.participants.create_index([("meeting_id", 1), ("user_id", 1)], unique=True)
        await self.participants.create_index([("user_id", 1), ("rsvp_status", 1)])
        await self.participants.create_index("personal_invite_token_hash")
        await self.join_requests.create_index("id", unique=True)
        await self.join_requests.create_index([("meeting_id", 1), ("status", 1), ("created_at", 1)])
        await self.join_requests.create_index("knock_key")
        MeetingMongoRepository._indexes_ready = True

    async def create_meeting(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        await self.ensure_indexes()
        payload = dict(doc)
        await self.meetings.insert_one(payload)
        payload.pop("_id", None)
        return payload

    async def get_meeting_by_id(self, meeting_id: str) -> Optional[Dict[str, Any]]:
        await self.ensure_indexes()
        return await self.meetings.find_one({"id": meeting_id}, {"_id": 0})

    async def get_meeting_by_room_code(self, room_code: str) -> Optional[Dict[str, Any]]:
        await self.ensure_indexes()
        return await self.meetings.find_one({"room_code": room_code.strip().lower()}, {"_id": 0})

    async def update_meeting(
        self,
        meeting_id: str,
        updates: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        await self.ensure_indexes()
        await self.meetings.update_one({"id": meeting_id}, {"$set": updates})
        return await self.get_meeting_by_id(meeting_id)

    async def list_user_meetings(
        self,
        user_id: str,
        filter_tab: str = "all",
        search: Optional[str] = None,
        status_filter: Optional[str] = None,
        mode_filter: Optional[str] = None,
        page: int = 1,
        page_size: int = 10,
    ) -> Tuple[List[Dict[str, Any]], int]:
        await self.ensure_indexes()
        part_meeting_ids = await self.participants.distinct("meeting_id", {"user_id": user_id})
        pending_ids = await self.participants.distinct(
            "meeting_id",
            {"user_id": user_id, "rsvp_status": "PENDING"},
        )
        now_utc = datetime.datetime.now(datetime.timezone.utc)

        query: Dict[str, Any] = {}
        if filter_tab == "created":
            query["host_id"] = user_id
        elif filter_tab == "invited":
            query["$and"] = [
                {"id": {"$in": part_meeting_ids}},
                {"host_id": {"$ne": user_id}},
            ]
        elif filter_tab == "pending":
            query["id"] = {"$in": pending_ids}
            query["status"] = {"$in": ["SCHEDULED", "LIVE"]}
        elif filter_tab == "upcoming":
            query["$or"] = [{"host_id": user_id}, {"id": {"$in": part_meeting_ids}}]
            query["status"] = {"$in": ["SCHEDULED", "LIVE"]}
            query["end_time"] = {"$gte": now_utc}
        elif filter_tab == "history":
            query["$or"] = [{"host_id": user_id}, {"id": {"$in": part_meeting_ids}}]
            query["$and"] = [
                {
                    "$or": [
                        {"status": {"$in": ["ENDED", "CANCELLED"]}},
                        {"end_time": {"$lt": now_utc}},
                    ]
                }
            ]
        else:
            query["$or"] = [{"host_id": user_id}, {"id": {"$in": part_meeting_ids}}]

        extra_conditions: List[Dict[str, Any]] = []
        if status_filter:
            extra_conditions.append({"status": status_filter})
        if mode_filter:
            extra_conditions.append({"meeting_mode": mode_filter})
        if search:
            regex = {"$regex": re.escape(search.strip()), "$options": "i"}
            extra_conditions.append(
                {"$or": [{"title": regex}, {"location": regex}, {"room_code": regex}]}
            )

        if extra_conditions:
            existing_and = query.get("$and", [])
            query["$and"] = [*existing_and, *extra_conditions]

        total = await self.meetings.count_documents(query)
        sort_dir = -1 if filter_tab == "history" else 1
        cursor = (
            self.meetings.find(query, {"_id": 0})
            .sort([("start_time", sort_dir)])
            .skip(max(0, (page - 1) * page_size))
            .limit(page_size)
        )
        items = await cursor.to_list(length=page_size)
        return items, total

    async def find_room_conflicts(
        self,
        location: Optional[str],
        start_utc: datetime.datetime,
        end_utc: datetime.datetime,
        exclude_meeting_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        loc_key = normalize_location_key(location)
        if not loc_key:
            return []
        await self.ensure_indexes()
        query: Dict[str, Any] = {
            "location_normalized": loc_key,
            "meeting_mode": {"$in": ["OFFLINE", "HYBRID"]},
            "status": {"$in": ["SCHEDULED", "LIVE"]},
            "start_time": {"$lt": end_utc},
            "end_time": {"$gt": start_utc},
        }
        if exclude_meeting_id:
            query["id"] = {"$ne": exclude_meeting_id}
        return await self.meetings.find(query, {"_id": 0}).to_list(length=20)

    async def find_participant_conflicts(
        self,
        user_ids: List[str],
        start_utc: datetime.datetime,
        end_utc: datetime.datetime,
        exclude_meeting_id: Optional[str] = None,
    ) -> List[Tuple[str, Dict[str, Any]]]:
        """Trả danh sách (user_id, meeting_doc) bị trùng lịch ở trạng thái đã nhận hoặc chủ trì."""
        clean_ids = list(dict.fromkeys([uid for uid in user_ids if uid]))
        if not clean_ids:
            return []
        await self.ensure_indexes()

        part_rows = await self.participants.find(
            {
                "user_id": {"$in": clean_ids},
                "rsvp_status": {"$in": ["ACCEPTED", "TENTATIVE"]},
            },
            {"_id": 0, "meeting_id": 1, "user_id": 1},
        ).to_list(length=500)

        candidate_meeting_ids = list({row["meeting_id"] for row in part_rows})
        meeting_query: Dict[str, Any] = {
            "status": {"$in": ["SCHEDULED", "LIVE"]},
            "start_time": {"$lt": end_utc},
            "end_time": {"$gt": start_utc},
            "$or": [
                {"host_id": {"$in": clean_ids}},
                {"id": {"$in": candidate_meeting_ids}},
            ],
        }
        if exclude_meeting_id:
            meeting_query["id"] = {"$ne": exclude_meeting_id}

        overlapping = await self.meetings.find(meeting_query, {"_id": 0}).to_list(length=100)
        meeting_map = {m["id"]: m for m in overlapping}

        conflicts: List[Tuple[str, Dict[str, Any]]] = []
        seen_pairs: set[Tuple[str, str]] = set()
        clean_set = set(clean_ids)

        for m in overlapping:
            hid = m.get("host_id")
            if hid in clean_set:
                pair = (hid, m["id"])
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    conflicts.append((hid, m))

        for row in part_rows:
            mid = row["meeting_id"]
            uid = row["user_id"]
            if mid in meeting_map and (uid, mid) not in seen_pairs:
                seen_pairs.add((uid, mid))
                conflicts.append((uid, meeting_map[mid]))
        return conflicts

    async def find_due_reminder_meetings(
        self,
        now_utc: datetime.datetime,
        window_end_utc: datetime.datetime,
    ) -> List[Dict[str, Any]]:
        await self.ensure_indexes()
        return await self.meetings.find(
            {
                "status": "SCHEDULED",
                "reminder_sent_at": None,
                "start_time": {"$gt": now_utc, "$lte": window_end_utc},
            },
            {"_id": 0},
        ).to_list(length=50)

    async def mark_reminder_sent_atomic(
        self,
        meeting_id: str,
        sent_at_utc: datetime.datetime,
    ) -> bool:
        updated = await self.meetings.find_one_and_update(
            {"id": meeting_id, "reminder_sent_at": None, "status": "SCHEDULED"},
            {"$set": {"reminder_sent_at": sent_at_utc}},
            projection={"_id": 0, "id": 1},
        )
        return updated is not None

    async def find_zombie_live_meetings(self, cutoff_utc: datetime.datetime) -> List[Dict[str, Any]]:
        await self.ensure_indexes()
        return await self.meetings.find(
            {"status": "LIVE", "end_time": {"$lt": cutoff_utc}},
            {"_id": 0},
        ).to_list(length=50)

    async def log_audit(
        self,
        meeting_id: str,
        actor_id: Optional[str],
        action: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        await self.ensure_indexes()
        await self.audit_logs.insert_one(
            {
                "meeting_id": meeting_id,
                "actor_id": actor_id,
                "action": action,
                "details": details or {},
                "created_at": datetime.datetime.now(datetime.timezone.utc),
            }
        )
