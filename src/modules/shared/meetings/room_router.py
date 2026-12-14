"""
FastAPI REST + WebSocket Routers cho Phòng họp Trực tuyến,
Cổng Passcode/Waiting Room và WebRTC Signaling.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect

from src.modules.shared.auth.dependencies import get_current_user, get_current_user_optional
from src.modules.shared.auth.security import decode_access_token
from src.modules.shared.meetings.meet_ws import MeetRoomWSManager
from src.modules.shared.meetings.repository import MeetingMongoRepository
from src.modules.shared.meetings.repository_participants import MeetingParticipantRepository
from src.modules.shared.meetings.room_service import MeetingRoomService
from src.modules.shared.meetings.schemas import (
    KnockDecisionRequest,
    KnockItemResponse,
    MeetingAccessRequest,
    MeetingAccessResponse,
    ParticipantPermissionRequest,
    RoomSettingsUpdateRequest,
)
from src.modules.shared.meetings.security import verify_knock_token

meeting_rooms_router = APIRouter(prefix="/shared/meetings", tags=["Shared Meeting Rooms"])
meeting_ws_router = APIRouter(prefix="/ws/meetings", tags=["Shared Meeting WebSockets"])


@meeting_rooms_router.post("/rooms/{room_code}/access", response_model=MeetingAccessResponse)
async def evaluate_room_access(
    room_code: str,
    req: MeetingAccessRequest,
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_current_user_optional),
) -> MeetingAccessResponse:
    """Kiểm tra quyền vào phòng: Bypass qua Personal Invite đã ACCEPT hoặc Passcode + Waiting Room."""
    client_ip = request.client.host if request.client else "unknown"
    return await MeetingRoomService().evaluate_room_access(room_code, req, current_user, client_ip=client_ip)


@meeting_rooms_router.get("/rooms/{room_code}/knock-status/{knock_id}", response_model=KnockItemResponse)
async def get_knock_status(
    room_code: str,
    knock_id: str,
    knock_token: str = Query(...),
) -> KnockItemResponse:
    """Kiểm tra trạng thái duyệt phòng chờ của người dùng/khách."""
    return await MeetingRoomService().get_knock_status(room_code, knock_id, knock_token)


@meeting_rooms_router.post("/{meeting_id}/room/open")
async def open_meeting_room(
    meeting_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """Chủ phòng bấm Mở cuộc họp trực tuyến."""
    return await MeetingRoomService().open_room(meeting_id, current_user)


@meeting_rooms_router.post("/{meeting_id}/room/end")
async def end_meeting_room(
    meeting_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """Chủ phòng kết thúc cuộc họp cho tất cả."""
    return await MeetingRoomService().end_room(meeting_id, current_user)


@meeting_rooms_router.patch("/{meeting_id}/room/settings")
async def update_room_settings(
    meeting_id: str,
    req: RoomSettingsUpdateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """Chủ phòng bật/tắt chia sẻ màn hình, policy hoặc khóa phòng."""
    return await MeetingRoomService().update_room_settings(meeting_id, req, current_user)


@meeting_rooms_router.get("/{meeting_id}/room/knocks", response_model=List[KnockItemResponse])
async def list_waiting_knocks(
    meeting_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> List[KnockItemResponse]:
    """Danh sách người đang chờ chủ phòng duyệt vào phòng."""
    return await MeetingRoomService().list_knocks(meeting_id, current_user)


@meeting_rooms_router.post("/{meeting_id}/room/knocks/{knock_id}/decision", response_model=KnockItemResponse)
async def decide_knock(
    meeting_id: str,
    knock_id: str,
    req: KnockDecisionRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> KnockItemResponse:
    """Chủ phòng duyệt hoặc từ chối người ở phòng chờ."""
    return await MeetingRoomService().decide_knock(meeting_id, knock_id, req, current_user)


@meeting_rooms_router.patch("/{meeting_id}/participants/{target_user_id}/permissions")
async def update_participant_permissions(
    meeting_id: str,
    target_user_id: str,
    req: ParticipantPermissionRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """Chủ phòng cấp hoặc thu hồi quyền chia sẻ màn hình cho từng thành viên."""
    return await MeetingRoomService().set_participant_screen_permission(
        meeting_id, target_user_id, req.can_share_screen, current_user
    )


@meeting_ws_router.websocket("/lobby")
async def meeting_lobby_ws(
    websocket: WebSocket,
    room_code: str = Query(...),
    knock_token: Optional[str] = Query(default=None),
    access_token: Optional[str] = Query(default=None),
) -> None:
    """WebSocket theo dõi phòng chờ (duyệt knock hoặc chờ Host bắt đầu phòng)."""
    ws_manager = MeetRoomWSManager.get_instance()
    knock_id: Optional[str] = None
    waiter_key: Optional[str] = None

    if knock_token:
        payload = verify_knock_token(knock_token)
        if not payload or payload.get("room_code") != room_code:
            await websocket.close(code=4401, reason="Invalid knock token")
            return
        knock_id = str(payload["knock_id"])
        waiter_key = f"knock:{knock_id}"
        await websocket.accept()
        await ws_manager.register_lobby_knock(knock_id, websocket)
        await ws_manager.register_lobby_waiter(room_code, waiter_key, websocket)

        knock = await MeetingParticipantRepository().get_knock_by_id(knock_id)
        meeting = await MeetingMongoRepository().get_meeting_by_room_code(room_code)
        if knock and knock.get("status") == "APPROVED":
            await websocket.send_json(
                {
                    "event": "KNOCK_APPROVED",
                    "room_join_ticket": knock.get("room_join_ticket"),
                    "can_share_screen": bool(knock.get("can_share_screen", False)),
                    "room_state": meeting.get("room_state", "NOT_OPENED") if meeting else "NOT_OPENED",
                }
            )
        elif knock and knock.get("status") == "REJECTED":
            await websocket.send_json({"event": "KNOCK_REJECTED", "message": "Chủ phòng đã từ chối yêu cầu của bạn."})
    elif access_token:
        user_payload = decode_access_token(access_token)
        if not user_payload:
            await websocket.close(code=4401, reason="Unauthorized")
            return
        waiter_key = f"user:{user_payload['sub']}"
        await websocket.accept()
        await ws_manager.register_lobby_waiter(room_code, waiter_key, websocket)
        meeting = await MeetingMongoRepository().get_meeting_by_room_code(room_code)
        if meeting and meeting.get("room_state") == "LIVE":
            await websocket.send_json({"event": "ROOM_OPENED", "room_code": room_code})
    else:
        await websocket.close(code=4401, reason="Missing auth token")
        return

    try:
        while True:
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        pass
    finally:
        if knock_id:
            ws_manager.unregister_lobby_knock(knock_id)
        if waiter_key:
            ws_manager.unregister_lobby_waiter(room_code, waiter_key)


@meeting_ws_router.websocket("/room/{room_code}")
async def meeting_room_ws(
    websocket: WebSocket,
    room_code: str,
    ticket: str = Query(...),
) -> None:
    """WebSocket signaling WebRTC + chat + moderation trong phòng họp Live."""
    ws_manager = MeetRoomWSManager.get_instance()
    connected = await ws_manager.connect_room_peer(websocket, room_code, ticket)
    if not connected:
        return
    runtime, peer = connected
    try:
        while True:
            data = await websocket.receive_json()
            await ws_manager.handle_room_message(runtime, peer, data)
    except WebSocketDisconnect:
        pass
    finally:
        await ws_manager.disconnect_room_peer(room_code, peer.participant_key)
