"""
Business Service cho Đặt lịch Họp, kiểm tra trùng lịch và ủy quyền lifecycle actions.
Tuân thủ quy tắc Service-to-Service: gọi AuthService & NotificationService.
"""
from __future__ import annotations

import datetime
import uuid
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status

from src.core.utils.date_utils import to_vn_iso
from src.modules.shared.auth.service import AuthService
from src.modules.shared.meetings.lifecycle_service import MeetingLifecycleService
from src.modules.shared.meetings.repository import (
    MeetingMongoRepository,
    ensure_utc_dt,
    normalize_location_key,
)
from src.modules.shared.meetings.repository_participants import MeetingParticipantRepository
from src.modules.shared.meetings.schemas import (
    ConflictCheckRequest,
    ConflictCheckResponse,
    ConflictWarning,
    DirectoryUserResponse,
    MeetingCreateRequest,
    MeetingItemResponse,
    MeetingListResponse,
    MeetingRsvpRequest,
    MeetingUpdateRequest,
    normalize_to_utc,
)
from src.modules.shared.meetings.security import (
    encrypt_passcode,
    generate_passcode,
    generate_raw_token,
    generate_room_code,
    hash_passcode,
    hash_token,
)
from src.modules.shared.meetings.serializer import (
    build_participant_doc,
    serialize_meeting_item,
)
from src.modules.shared.notifications.service import NotificationService


class MeetingService:
    """Service nghiệp vụ trung tâm cho đặt lịch họp."""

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
        self.lifecycle = MeetingLifecycleService(
            repo=self.repo,
            part_repo=self.part_repo,
            auth_service=self.auth_service,
            notification_service=self.notification_service,
        )

    async def list_directory_users(
        self, search: Optional[str] = None, limit: int = 30
    ) -> List[DirectoryUserResponse]:
        users = await self.auth_service.list_directory_users(search=search, limit=limit)
        return [DirectoryUserResponse(**u) for u in users]

    async def check_conflicts(self, req: ConflictCheckRequest) -> ConflictCheckResponse:
        start_utc = normalize_to_utc(req.start_time)
        end_utc = normalize_to_utc(req.end_time)
        warnings: List[ConflictWarning] = []

        has_room_conflict = False
        if req.meeting_mode in ("OFFLINE", "HYBRID") and req.location:
            room_hits = await self.repo.find_room_conflicts(
                req.location, start_utc, end_utc, exclude_meeting_id=req.exclude_meeting_id
            )
            has_room_conflict = len(room_hits) > 0
            for m in room_hits:
                warnings.append(
                    ConflictWarning(
                        kind="ROOM_CONFLICT",
                        message=f"Phòng '{req.location}' đã có cuộc họp '{m['title']}'.",
                        meeting_id=m["id"],
                        meeting_title=m["title"],
                        start_time=to_vn_iso(ensure_utc_dt(m["start_time"])),
                        end_time=to_vn_iso(ensure_utc_dt(m["end_time"])),
                    )
                )

        user_hits = await self.repo.find_participant_conflicts(
            req.participant_ids, start_utc, end_utc, exclude_meeting_id=req.exclude_meeting_id
        )
        users_map = {
            u["id"]: u for u in await self.auth_service.get_directory_users_by_ids(req.participant_ids)
        }
        has_participant_conflict = len(user_hits) > 0
        for uid, m in user_hits:
            user_name = users_map.get(uid, {}).get("full_name") or uid
            warnings.append(
                ConflictWarning(
                    kind="PARTICIPANT_CONFLICT",
                    message=f"{user_name} đang có lịch trùng với '{m['title']}'.",
                    meeting_id=m["id"],
                    meeting_title=m["title"],
                    start_time=to_vn_iso(ensure_utc_dt(m["start_time"])),
                    end_time=to_vn_iso(ensure_utc_dt(m["end_time"])),
                    user_id=uid,
                    user_name=user_name,
                )
            )
        return ConflictCheckResponse(
            has_room_conflict=has_room_conflict,
            has_participant_conflict=has_participant_conflict,
            warnings=warnings,
        )

    async def create_meeting(
        self, req: MeetingCreateRequest, current_user: Dict[str, Any]
    ) -> MeetingItemResponse:
        start_utc = normalize_to_utc(req.start_time)
        end_utc = normalize_to_utc(req.end_time)
        if req.meeting_mode in ("OFFLINE", "HYBRID") and req.location:
            room_hits = await self.repo.find_room_conflicts(req.location, start_utc, end_utc)
            if room_hits:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Phòng '{req.location}' đã có cuộc họp '{room_hits[0]['title']}' trong khung giờ này.",
                )

        meeting_id = str(uuid.uuid4())
        room_code = generate_room_code() if req.meeting_mode in ("ONLINE", "HYBRID") else None
        raw_passcode = req.passcode or generate_passcode()
        pass_hash, pass_salt = hash_passcode(raw_passcode)
        raw_share = generate_raw_token()
        now_utc = datetime.datetime.now(datetime.timezone.utc)

        doc = {
            "id": meeting_id,
            "title": req.title,
            "description": req.description,
            "meeting_mode": req.meeting_mode,
            "start_time": start_utc,
            "end_time": end_utc,
            "timezone": "Asia/Ho_Chi_Minh",
            "location": req.location,
            "location_normalized": normalize_location_key(req.location),
            "room_code": room_code,
            "status": "SCHEDULED",
            "room_state": "NOT_OPENED",
            "allow_screen_share": bool(req.allow_screen_share) if req.meeting_mode != "OFFLINE" else False,
            "screen_share_policy": req.screen_share_policy,
            "is_locked": bool(req.is_locked),
            "passcode_hash": pass_hash,
            "passcode_salt": pass_salt,
            "passcode_cipher": encrypt_passcode(raw_passcode),
            "share_token_hash": hash_token(raw_share),
            "share_token_cipher": encrypt_passcode(raw_share),
            "host_id": current_user["id"],
            "host_name": current_user.get("full_name") or current_user.get("email") or "Host",
            "host_email": current_user.get("email") or "",
            "reminder_sent_at": None,
            "cancel_reason": None,
            "opened_at": None,
            "ended_at": None,
            "created_at": now_utc,
            "updated_at": now_utc,
        }
        await self.repo.create_meeting(doc)

        invitee_ids = [uid for uid in dict.fromkeys(req.participant_ids) if uid != current_user["id"]]
        invitee_users = await self.auth_service.get_directory_users_by_ids(invitee_ids)
        participant_docs = [build_participant_doc(meeting_id, current_user, "HOST", "ACCEPTED", True)]
        default_share = bool(doc["allow_screen_share"] and req.screen_share_policy == "ALL")
        for u in invitee_users:
            participant_docs.append(build_participant_doc(meeting_id, u, "PARTICIPANT", "PENDING", default_share))
        await self.part_repo.insert_participants(participant_docs)
        await self.repo.log_audit(meeting_id, current_user["id"], "CREATED", {"invitees": len(invitee_users)})

        start_vn = to_vn_iso(ensure_utc_dt(start_utc))[:16].replace("T", " ")
        for u in invitee_users:
            await self.notification_service.create_and_push(
                user_id=u["id"],
                type="MEETING_INVITED",
                title=f"Lời mời họp: {req.title}",
                message=f"{doc['host_name']} mời bạn tham gia cuộc họp lúc {start_vn}.",
                level="INFO",
                target_role=u.get("role", "CREATOR"),
                metadata={"meeting_id": meeting_id, "room_code": room_code},
            )
        return serialize_meeting_item(doc, participant_docs, current_user["id"])

    async def list_meetings(
        self,
        current_user: Dict[str, Any],
        filter_tab: str = "all",
        search: Optional[str] = None,
        status_filter: Optional[str] = None,
        mode_filter: Optional[str] = None,
        page: int = 1,
        page_size: int = 10,
    ) -> MeetingListResponse:
        docs, total = await self.repo.list_user_meetings(
            user_id=current_user["id"],
            filter_tab=filter_tab,
            search=search,
            status_filter=status_filter,
            mode_filter=mode_filter,
            page=page,
            page_size=page_size,
        )
        part_map = await self.part_repo.get_participants_by_meeting_ids([d["id"] for d in docs])
        items = [serialize_meeting_item(d, part_map.get(d["id"], []), current_user["id"]) for d in docs]
        total_pages = max(1, (total + page_size - 1) // page_size)
        return MeetingListResponse(items=items, total=total, page=page, page_size=page_size, total_pages=total_pages)

    async def get_meeting_detail(self, meeting_id: str, current_user: Dict[str, Any]) -> MeetingItemResponse:
        doc, parts = await self.lifecycle.require_access(meeting_id, current_user["id"])
        return serialize_meeting_item(doc, parts, current_user["id"])

    async def update_meeting(
        self, meeting_id: str, req: MeetingUpdateRequest, current_user: Dict[str, Any]
    ) -> MeetingItemResponse:
        return await self.lifecycle.update_meeting(meeting_id, req, current_user)

    async def cancel_meeting(
        self, meeting_id: str, reason: Optional[str], current_user: Dict[str, Any]
    ) -> MeetingItemResponse:
        return await self.lifecycle.cancel_meeting(meeting_id, reason, current_user)

    async def respond_rsvp(
        self, meeting_id: str, req: MeetingRsvpRequest, current_user: Dict[str, Any]
    ) -> MeetingItemResponse:
        return await self.lifecycle.respond_rsvp(meeting_id, req, current_user)

    async def export_ics(self, meeting_id: str, current_user: Dict[str, Any]) -> tuple[str, str]:
        return await self.lifecycle.export_ics(meeting_id, current_user)
