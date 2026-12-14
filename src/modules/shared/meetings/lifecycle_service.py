"""
Lifecycle Service xử lý chỉnh sửa/dời lịch, hủy cuộc họp, RSVP và xuất ICS.
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status

from src.core.utils.date_utils import to_vn_iso
from src.modules.shared.auth.service import AuthService
from src.modules.shared.meetings.ics_builder import build_meeting_ics
from src.modules.shared.meetings.repository import (
    MeetingMongoRepository,
    ensure_utc_dt,
    normalize_location_key,
)
from src.modules.shared.meetings.repository_participants import MeetingParticipantRepository
from src.modules.shared.meetings.schemas import (
    MeetingItemResponse,
    MeetingRsvpRequest,
    MeetingUpdateRequest,
    normalize_to_utc,
    validate_time_window,
)
from src.modules.shared.meetings.security import (
    encrypt_passcode,
    generate_room_code,
    hash_passcode,
)
from src.modules.shared.meetings.serializer import (
    build_participant_doc,
    serialize_meeting_item,
)
from src.modules.shared.notifications.service import NotificationService


class MeetingLifecycleService:
    """Xử lý cập nhật, dời lịch, hủy cuộc họp và RSVP."""

    def __init__(
        self,
        repo: Optional[MeetingMongoRepository] = None,
        part_repo: Optional[MeetingParticipantRepository] = None,
        auth_service: Optional[AuthService] = None,
        notification_service: Optional[NotificationService] = None,
    ) -> None:
        self.repo = repo or MeetingMongoRepository()
        self.part_repo = part_repo or MeetingParticipantRepository()
        self.auth_service = auth_service or AuthService()
        self.notification_service = notification_service or NotificationService()

    async def require_access(self, meeting_id: str, user_id: str) -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
        doc = await self.repo.get_meeting_by_id(meeting_id)
        if not doc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cuộc họp.")
        parts = (await self.part_repo.get_participants_by_meeting_ids([meeting_id])).get(meeting_id, [])
        if doc["host_id"] != user_id and not any(p["user_id"] == user_id for p in parts):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Bạn không có quyền truy cập cuộc họp này.")
        return doc, parts

    async def update_meeting(
        self, meeting_id: str, req: MeetingUpdateRequest, current_user: Dict[str, Any]
    ) -> MeetingItemResponse:
        doc, _ = await self.require_access(meeting_id, current_user["id"])
        if doc["host_id"] != current_user["id"]:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Chỉ người tạo cuộc họp mới được chỉnh sửa.")
        if doc["status"] in ("CANCELLED", "ENDED"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Không thể sửa cuộc họp đã kết thúc hoặc đã hủy.")

        new_mode = req.meeting_mode or doc["meeting_mode"]
        new_loc = req.location if req.location is not None else doc.get("location")
        if new_mode in ("OFFLINE", "HYBRID") and not new_loc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Cuộc họp Offline/Hybrid cần nhập phòng.")

        old_start = ensure_utc_dt(doc["start_time"])
        old_end = ensure_utc_dt(doc["end_time"])
        new_start = normalize_to_utc(req.start_time) if req.start_time else old_start
        new_end = normalize_to_utc(req.end_time) if req.end_time else old_end
        validate_time_window(new_start, new_end)

        if new_mode in ("OFFLINE", "HYBRID") and new_loc:
            room_hits = await self.repo.find_room_conflicts(new_loc, new_start, new_end, exclude_meeting_id=meeting_id)
            if room_hits:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Phòng '{new_loc}' bị trùng lịch với '{room_hits[0]['title']}'.")

        time_changed = new_start != old_start or new_end != old_end
        updates: Dict[str, Any] = {
            "title": req.title or doc["title"],
            "description": req.description if req.description is not None else doc.get("description", ""),
            "meeting_mode": new_mode,
            "start_time": new_start,
            "end_time": new_end,
            "location": new_loc,
            "location_normalized": normalize_location_key(new_loc),
            "updated_at": datetime.datetime.now(datetime.timezone.utc),
        }
        if new_mode in ("ONLINE", "HYBRID") and not doc.get("room_code"):
            updates["room_code"] = generate_room_code()
        if req.passcode:
            p_hash, p_salt = hash_passcode(req.passcode)
            updates["passcode_hash"], updates["passcode_salt"] = p_hash, p_salt
            updates["passcode_cipher"] = encrypt_passcode(req.passcode)
        if req.allow_screen_share is not None:
            updates["allow_screen_share"] = bool(req.allow_screen_share) if new_mode != "OFFLINE" else False
        if req.screen_share_policy is not None:
            updates["screen_share_policy"] = req.screen_share_policy
        if req.is_locked is not None:
            updates["is_locked"] = bool(req.is_locked)
        if time_changed:
            updates["reminder_sent_at"] = None

        updated_doc = await self.repo.update_meeting(meeting_id, updates) or doc
        if req.participant_ids is not None:
            invitee_ids = [uid for uid in dict.fromkeys(req.participant_ids) if uid != doc["host_id"]]
            users = await self.auth_service.get_directory_users_by_ids(invitee_ids)
            default_share = bool(updated_doc.get("allow_screen_share") and updated_doc.get("screen_share_policy") == "ALL")
            desired = [build_participant_doc(meeting_id, u, "PARTICIPANT", "PENDING", default_share) for u in users]
            added_ids = await self.part_repo.sync_invitees(meeting_id, doc["host_id"], desired)
            start_vn = to_vn_iso(ensure_utc_dt(updated_doc["start_time"]))[:16].replace("T", " ")
            for u in [x for x in users if x["id"] in set(added_ids)]:
                await self.notification_service.create_and_push(
                    user_id=u["id"],
                    type="MEETING_INVITED",
                    title=f"Lời mời họp: {updated_doc['title']}",
                    message=f"{updated_doc['host_name']} mời bạn tham gia cuộc họp lúc {start_vn}.",
                    level="INFO",
                    target_role=u.get("role", "CREATOR"),
                    metadata={"meeting_id": meeting_id, "room_code": updated_doc.get("room_code")},
                )

        if time_changed:
            reset_ids = await self.part_repo.reset_accepted_to_pending(meeting_id, doc["host_id"])
            new_vn = to_vn_iso(new_start)[:16].replace("T", " ")
            for uid in reset_ids:
                await self.notification_service.create_and_push(
                    user_id=uid,
                    type="MEETING_RESCHEDULED",
                    title=f"Dời lịch họp: {updated_doc['title']}",
                    message=f"Thời gian họp đổi sang {new_vn}. Vui lòng xác nhận lại tham gia.",
                    level="WARNING",
                    metadata={"meeting_id": meeting_id, "reason": req.reschedule_reason},
                )
        await self.repo.log_audit(meeting_id, current_user["id"], "UPDATED", {"time_changed": time_changed})
        parts = (await self.part_repo.get_participants_by_meeting_ids([meeting_id])).get(meeting_id, [])
        return serialize_meeting_item(updated_doc, parts, current_user["id"])

    async def cancel_meeting(
        self, meeting_id: str, reason: Optional[str], current_user: Dict[str, Any]
    ) -> MeetingItemResponse:
        doc, parts = await self.require_access(meeting_id, current_user["id"])
        if doc["host_id"] != current_user["id"]:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Chỉ người tạo cuộc họp mới có quyền hủy.")
        if doc["status"] == "CANCELLED":
            return serialize_meeting_item(doc, parts, current_user["id"])
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        updated = await self.repo.update_meeting(
            meeting_id,
            {
                "status": "CANCELLED",
                "room_state": "ENDED",
                "cancel_reason": reason,
                "ended_at": now_utc,
                "updated_at": now_utc,
            },
        ) or doc
        await self.repo.log_audit(meeting_id, current_user["id"], "CANCELLED", {"reason": reason})
        for p in parts:
            if p["user_id"] != doc["host_id"]:
                await self.notification_service.create_and_push(
                    user_id=p["user_id"],
                    type="MEETING_CANCELLED",
                    title=f"Cuộc họp đã hủy: {doc['title']}",
                    message=reason or "Người chủ trì đã hủy cuộc họp này.",
                    level="ERROR",
                    metadata={"meeting_id": meeting_id},
                )
        return serialize_meeting_item(updated, parts, current_user["id"])

    async def respond_rsvp(
        self, meeting_id: str, req: MeetingRsvpRequest, current_user: Dict[str, Any]
    ) -> MeetingItemResponse:
        doc, _ = await self.require_access(meeting_id, current_user["id"])
        if doc["status"] in ("CANCELLED", "ENDED"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cuộc họp đã kết thúc hoặc đã hủy.")
        part = await self.part_repo.get_participant(meeting_id, current_user["id"])
        if not part:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Bạn không có trong danh sách mời.")
        await self.part_repo.update_rsvp(
            meeting_id, current_user["id"], req.status, req.note, datetime.datetime.now(datetime.timezone.utc)
        )
        if doc["host_id"] != current_user["id"]:
            label_map = {"ACCEPTED": "đã đồng ý tham gia", "DECLINED": "đã từ chối", "TENTATIVE": "đang cân nhắc"}
            await self.notification_service.create_and_push(
                user_id=doc["host_id"],
                type="MEETING_RSVP_UPDATED",
                title=f"Phản hồi mời họp: {doc['title']}",
                message=f"{part.get('full_name', 'Thành viên')} {label_map[req.status]}.",
                level="INFO",
                metadata={"meeting_id": meeting_id, "rsvp_status": req.status},
            )
        parts = (await self.part_repo.get_participants_by_meeting_ids([meeting_id])).get(meeting_id, [])
        return serialize_meeting_item(doc, parts, current_user["id"])

    async def export_ics(self, meeting_id: str, current_user: Dict[str, Any]) -> tuple[str, str]:
        doc, parts = await self.require_access(meeting_id, current_user["id"])
        item = serialize_meeting_item(doc, parts, current_user["id"])
        ics_content = build_meeting_ics(doc, join_url=item.my_join_url)
        filename = f"meeting-{doc.get('room_code') or meeting_id[:8]}.ics"
        return filename, ics_content
