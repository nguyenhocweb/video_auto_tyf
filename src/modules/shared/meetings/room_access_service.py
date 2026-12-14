"""
Service đánh giá cổng bảo mật phòng họp (Personal Invite / Passcode / Waiting Room).
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import HTTPException, status

from src.modules.shared.meetings.meet_ws import MeetRoomWSManager
from src.modules.shared.meetings.repository import MeetingMongoRepository
from src.modules.shared.meetings.repository_participants import MeetingParticipantRepository
from src.modules.shared.meetings.schemas import KnockItemResponse, MeetingAccessRequest, MeetingAccessResponse
from src.modules.shared.meetings.security import (
    create_knock_token,
    create_room_join_ticket,
    hash_token,
    passcode_rate_limiter,
    verify_knock_token,
    verify_passcode,
)
from src.modules.shared.meetings.serializer import (
    get_ice_servers,
    serialize_knock_item,
    serialize_room_summary,
)
from src.modules.shared.notifications.service import NotificationService


class RoomAccessGateService:
    """Xử lý kiểm tra link invite cá nhân, passcode brute-force limit và tạo knock request."""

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

    async def evaluate_room_access(
        self,
        room_code: str,
        req: MeetingAccessRequest,
        current_user: Optional[Dict[str, Any]],
        client_ip: str = "unknown",
    ) -> MeetingAccessResponse:
        meeting = await self.repo.get_meeting_by_room_code(room_code)
        if not meeting:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Phòng họp không tồn tại.")

        summary = serialize_room_summary(meeting)
        ice = get_ice_servers()
        if meeting["meeting_mode"] == "OFFLINE":
            return MeetingAccessResponse(
                access_state="OFFLINE_ONLY",
                message="Đây là cuộc họp Offline, không hỗ trợ phòng họp trực tuyến.",
                meeting=summary,
            )
        if meeting["status"] == "CANCELLED":
            return MeetingAccessResponse(access_state="CANCELLED", message="Cuộc họp đã bị hủy.", meeting=summary)
        if meeting.get("room_state") == "ENDED" or meeting["status"] == "ENDED":
            return MeetingAccessResponse(access_state="ENDED", message="Cuộc họp đã kết thúc.", meeting=summary)

        is_host = bool(current_user and current_user["id"] == meeting["host_id"])
        participant = await self.part_repo.get_participant(meeting["id"], current_user["id"]) if current_user else None
        token_owner = (
            await self.part_repo.get_participant_by_token_hash(meeting["id"], hash_token(req.invite_token))
            if req.invite_token
            else None
        )
        invite_belongs_to_other = bool(
            req.invite_token and (not current_user or not token_owner or token_owner["user_id"] != current_user["id"])
        )
        has_accepted = bool(participant and participant.get("rsvp_status") == "ACCEPTED")
        can_bypass = is_host or (has_accepted and not invite_belongs_to_other)

        if meeting.get("is_locked") and not is_host:
            return MeetingAccessResponse(
                access_state="LOCKED",
                message="Chủ phòng đã khóa phòng họp, hiện không nhận thêm người tham gia.",
                meeting=summary,
            )

        if can_bypass and current_user:
            return self._issue_bypass_response(meeting, summary, current_user, participant, is_host, ice)

        if not req.passcode:
            return MeetingAccessResponse(
                access_state="PASSCODE_REQUIRED",
                message="Bạn chưa xác nhận tham gia hoặc đang dùng link chia sẻ. Vui lòng nhập mật khẩu phòng để xin phép vào.",
                meeting=summary,
            )

        return await self._process_passcode_knock(meeting, summary, req, current_user, participant, client_ip, ice)

    def _issue_bypass_response(
        self,
        meeting: Dict[str, Any],
        summary: Dict[str, Any],
        current_user: Dict[str, Any],
        participant: Optional[Dict[str, Any]],
        is_host: bool,
        ice: list,
    ) -> MeetingAccessResponse:
        can_share = True if is_host else (
            bool(meeting.get("allow_screen_share"))
            and (
                meeting.get("screen_share_policy") == "ALL"
                or bool(participant and participant.get("can_share_screen"))
            )
        )
        if meeting.get("room_state") != "LIVE":
            return MeetingAccessResponse(
                access_state="WAIT_HOST_START",
                message=(
                    "Phòng họp chưa mở. Bạn có thể bấm Bắt đầu cuộc họp."
                    if is_host
                    else "Chủ phòng chưa mở cuộc họp. Đang chờ chủ phòng bắt đầu..."
                ),
                meeting=summary,
                can_bypass_passcode=True,
                is_host=is_host,
                can_share_screen=can_share,
                ice_servers=ice,
            )
        ticket = create_room_join_ticket(
            meeting_id=meeting["id"],
            room_code=meeting["room_code"],
            participant_key=f"user:{current_user['id']}",
            display_name=current_user.get("full_name") or current_user.get("email") or "Thành viên",
            role="HOST" if is_host else "PARTICIPANT",
            can_share_screen=can_share,
            user_id=current_user["id"],
        )
        return MeetingAccessResponse(
            access_state="ENTER_LIVE",
            message="Xác nhận vào phòng họp thành công.",
            meeting=summary,
            can_bypass_passcode=True,
            is_host=is_host,
            can_share_screen=can_share,
            room_join_ticket=ticket,
            ice_servers=ice,
        )

    async def _process_passcode_knock(
        self,
        meeting: Dict[str, Any],
        summary: Dict[str, Any],
        req: MeetingAccessRequest,
        current_user: Optional[Dict[str, Any]],
        participant: Optional[Dict[str, Any]],
        client_ip: str,
        ice: list,
    ) -> MeetingAccessResponse:
        rate_key = f"{meeting['room_code']}:{client_ip}"
        allowed, retry_after = passcode_rate_limiter.check_allowed(rate_key)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Nhập sai mật khẩu quá nhiều lần. Vui lòng thử lại sau {retry_after} giây.",
            )
        if not verify_passcode(req.passcode or "", meeting["passcode_salt"], meeting["passcode_hash"]):
            passcode_rate_limiter.record_failure(rate_key)
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Mật khẩu phòng họp không chính xác.")

        passcode_rate_limiter.reset(rate_key)
        display_name = (
            (current_user.get("full_name") or current_user.get("email"))
            if current_user
            else (req.guest_name or "").strip()
        )
        if not display_name:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Vui lòng nhập tên hiển thị của bạn.")

        access_via = "UNACCEPTED_INVITE" if participant else "SHARED_LINK"
        knock_key = f"user:{current_user['id']}" if current_user else f"guest:{client_ip}:{display_name.lower()}"
        knock_doc = await self.part_repo.upsert_knock_request(
            meeting_id=meeting["id"],
            room_code=meeting["room_code"],
            knock_key=knock_key,
            user_id=current_user["id"] if current_user else None,
            guest_name=display_name,
            access_via=access_via,
        )
        knock_token = create_knock_token(
            knock_id=knock_doc["id"],
            meeting_id=meeting["id"],
            room_code=meeting["room_code"],
            guest_name=display_name,
            user_id=current_user["id"] if current_user else None,
        )
        await self.ws_manager.notify_hosts_in_room(
            meeting["room_code"],
            {"event": "KNOCK_NEW", "knock": serialize_knock_item(knock_doc).model_dump()},
        )
        await self.notification_service.create_and_push(
            user_id=meeting["host_id"],
            type="MEETING_KNOCK",
            title=f"Yêu cầu vào phòng: {meeting['title']}",
            message=f"{display_name} đã nhập đúng mật khẩu và đang chờ bạn duyệt vào phòng.",
            level="WARNING",
            metadata={"meeting_id": meeting["id"], "knock_id": knock_doc["id"], "room_code": meeting["room_code"]},
        )
        return MeetingAccessResponse(
            access_state="WAITING_APPROVAL",
            message="Mật khẩu chính xác! Đang chờ chủ phòng duyệt cho bạn vào cuộc họp.",
            meeting=summary,
            knock_id=knock_doc["id"],
            knock_token=knock_token,
            ice_servers=ice,
        )

    async def get_knock_status(self, room_code: str, knock_id: str, knock_token: str) -> KnockItemResponse:
        payload = verify_knock_token(knock_token)
        if not payload or payload.get("knock_id") != knock_id or payload.get("room_code") != room_code:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token phòng chờ không hợp lệ.")
        knock = await self.part_repo.get_knock_by_id(knock_id)
        if not knock:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy yêu cầu vào phòng.")
        return serialize_knock_item(knock)
