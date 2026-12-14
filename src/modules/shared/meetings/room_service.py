"""
Service điều hành Phòng họp Trực tuyến cho Host (Open/End room, Room settings,
Waiting Room approval, Screen Share permission) & ủy quyền RoomAccessGateService.
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status

from src.modules.shared.meetings.meet_ws import MeetRoomWSManager
from src.modules.shared.meetings.repository import MeetingMongoRepository
from src.modules.shared.meetings.repository_participants import MeetingParticipantRepository
from src.modules.shared.meetings.room_access_service import RoomAccessGateService
from src.modules.shared.meetings.schemas import (
    KnockDecisionRequest,
    KnockItemResponse,
    MeetingAccessRequest,
    MeetingAccessResponse,
    RoomSettingsUpdateRequest,
)
from src.modules.shared.meetings.security import create_room_join_ticket
from src.modules.shared.meetings.serializer import serialize_knock_item, serialize_room_summary
from src.modules.shared.notifications.service import NotificationService


class MeetingRoomService:
    """Quản lý vòng đời Live Room và điều phối kiểm duyệt phòng họp."""

    def __init__(
        self,
        repo: Optional[MeetingMongoRepository] = None,
        part_repo: Optional[MeetingParticipantRepository] = None,
        ws_manager: Optional[MeetRoomWSManager] = None,
        notification_service: Optional[NotificationService] = None,
    ) -> None:
        self.repo = repo or MeetingMongoRepository()
        self.part_repo = part_repo or MeetingParticipantRepository()
        self.ws_manager = ws_manager or MeetRoomWSManager.get_instance()
        self.notification_service = notification_service or NotificationService()
        self.access_gate = RoomAccessGateService(
            repo=self.repo,
            part_repo=self.part_repo,
            ws_manager=self.ws_manager,
            notification_service=self.notification_service,
        )

    async def evaluate_room_access(
        self,
        room_code: str,
        req: MeetingAccessRequest,
        current_user: Optional[Dict[str, Any]],
        client_ip: str = "unknown",
    ) -> MeetingAccessResponse:
        return await self.access_gate.evaluate_room_access(room_code, req, current_user, client_ip=client_ip)

    async def get_knock_status(self, room_code: str, knock_id: str, knock_token: str) -> KnockItemResponse:
        return await self.access_gate.get_knock_status(room_code, knock_id, knock_token)

    async def _require_host(self, meeting_id: str, user_id: str) -> Dict[str, Any]:
        doc = await self.repo.get_meeting_by_id(meeting_id)
        if not doc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cuộc họp.")
        if doc["host_id"] != user_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Chỉ chủ phòng mới có quyền điều hành.")
        return doc

    async def open_room(self, meeting_id: str, current_user: Dict[str, Any]) -> Dict[str, Any]:
        doc = await self._require_host(meeting_id, current_user["id"])
        if doc["meeting_mode"] == "OFFLINE":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cuộc họp Offline không có phòng trực tuyến.")
        if doc["status"] == "CANCELLED":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cuộc họp đã bị hủy.")
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        updated = await self.repo.update_meeting(
            meeting_id,
            {"room_state": "LIVE", "status": "LIVE", "opened_at": doc.get("opened_at") or now_utc, "updated_at": now_utc},
        ) or doc
        await self.repo.log_audit(meeting_id, current_user["id"], "ROOM_OPENED")
        if updated.get("room_code"):
            await self.ws_manager.push_room_opened(updated["room_code"])
        parts = (await self.part_repo.get_participants_by_meeting_ids([meeting_id])).get(meeting_id, [])
        for p in parts:
            if p["user_id"] != doc["host_id"] and p.get("rsvp_status") == "ACCEPTED":
                await self.notification_service.create_and_push(
                    user_id=p["user_id"],
                    type="MEETING_STARTED",
                    title=f"Phòng họp đã mở: {doc['title']}",
                    message=f"{doc['host_name']} đã bắt đầu cuộc họp. Nhấn để tham gia ngay.",
                    level="SUCCESS",
                    metadata={"meeting_id": meeting_id, "room_code": updated.get("room_code")},
                )
        return serialize_room_summary(updated)

    async def end_room(self, meeting_id: str, current_user: Dict[str, Any]) -> Dict[str, Any]:
        doc = await self._require_host(meeting_id, current_user["id"])
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        updated = await self.repo.update_meeting(
            meeting_id,
            {"room_state": "ENDED", "status": "ENDED", "ended_at": now_utc, "updated_at": now_utc},
        ) or doc
        await self.repo.log_audit(meeting_id, current_user["id"], "ROOM_ENDED")
        if updated.get("room_code"):
            await self.ws_manager.close_room_on_end(updated["room_code"])
        return serialize_room_summary(updated)

    async def update_room_settings(
        self, meeting_id: str, req: RoomSettingsUpdateRequest, current_user: Dict[str, Any]
    ) -> Dict[str, Any]:
        doc = await self._require_host(meeting_id, current_user["id"])
        updates: Dict[str, Any] = {"updated_at": datetime.datetime.now(datetime.timezone.utc)}
        if req.allow_screen_share is not None:
            updates["allow_screen_share"] = bool(req.allow_screen_share) if doc["meeting_mode"] != "OFFLINE" else False
        if req.screen_share_policy is not None:
            updates["screen_share_policy"] = req.screen_share_policy
        if req.is_locked is not None:
            updates["is_locked"] = bool(req.is_locked)
        updated = await self.repo.update_meeting(meeting_id, updates) or doc
        if updated.get("room_code"):
            await self.ws_manager.update_room_runtime_settings(updated)
        return serialize_room_summary(updated)

    async def list_knocks(self, meeting_id: str, current_user: Dict[str, Any]) -> List[KnockItemResponse]:
        await self._require_host(meeting_id, current_user["id"])
        rows = await self.part_repo.list_waiting_knocks(meeting_id)
        return [serialize_knock_item(r) for r in rows]

    async def decide_knock(
        self, meeting_id: str, knock_id: str, req: KnockDecisionRequest, current_user: Dict[str, Any]
    ) -> KnockItemResponse:
        doc = await self._require_host(meeting_id, current_user["id"])
        knock = await self.part_repo.get_knock_by_id(knock_id)
        if not knock or knock["meeting_id"] != meeting_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy yêu cầu vào phòng.")

        if req.decision == "APPROVE":
            can_share = bool(doc.get("allow_screen_share")) and (
                req.allow_screen_share or doc.get("screen_share_policy") == "ALL"
            )
            ticket = create_room_join_ticket(
                meeting_id=meeting_id,
                room_code=doc["room_code"],
                participant_key=f"knock:{knock_id}",
                display_name=knock["guest_name"],
                role="PARTICIPANT",
                can_share_screen=can_share,
                user_id=knock.get("user_id"),
            )
            updated = await self.part_repo.decide_knock(knock_id, "APPROVED", current_user["id"], can_share, ticket)
            await self.ws_manager.push_lobby_decision(
                knock_id,
                {
                    "event": "KNOCK_APPROVED",
                    "room_join_ticket": ticket,
                    "can_share_screen": can_share,
                    "room_state": doc.get("room_state", "NOT_OPENED"),
                },
            )
        else:
            updated = await self.part_repo.decide_knock(knock_id, "REJECTED", current_user["id"], False, None)
            await self.ws_manager.push_lobby_decision(
                knock_id,
                {"event": "KNOCK_REJECTED", "message": "Chủ phòng đã từ chối yêu cầu tham gia của bạn."},
            )
        await self.repo.log_audit(meeting_id, current_user["id"], f"KNOCK_{req.decision}", {"knock_id": knock_id})
        return serialize_knock_item(updated or knock)

    async def set_participant_screen_permission(
        self, meeting_id: str, target_user_id: str, can_share_screen: bool, current_user: Dict[str, Any]
    ) -> Dict[str, Any]:
        doc = await self._require_host(meeting_id, current_user["id"])
        updated = await self.part_repo.update_screen_share_permission(meeting_id, target_user_id, can_share_screen)
        if not updated:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy thành viên trong cuộc họp.")
        if doc.get("room_code"):
            await self.ws_manager.update_peer_screen_permission(doc["room_code"], target_user_id, can_share_screen)
        return {"user_id": target_user_id, "can_share_screen": bool(can_share_screen)}
