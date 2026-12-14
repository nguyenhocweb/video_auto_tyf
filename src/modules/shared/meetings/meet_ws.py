"""
WebSocket Signaling & Moderation Manager cho phòng họp trực tuyến (WebRTC Mesh)
và hàng đợi phòng chờ (Waiting Room Lobby).
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import WebSocket

from src.core.utils.date_utils import get_vn_now, to_vn_iso
from src.modules.shared.meetings.meet_ws_lobby import MeetLobbyRegistry
from src.modules.shared.meetings.meet_ws_models import (
    PeerConn,
    RoomRuntime,
    can_peer_share_screen,
    send_ws_safe,
)
from src.modules.shared.meetings.repository import MeetingMongoRepository
from src.modules.shared.meetings.repository_participants import MeetingParticipantRepository
from src.modules.shared.meetings.security import verify_room_join_ticket


class MeetRoomWSManager(MeetLobbyRegistry):
    """Quản lý WebSocket cho Live Room (`/ws/meetings/room`) và Lobby (`/ws/meetings/lobby`)."""

    _instance: Optional["MeetRoomWSManager"] = None

    def __init__(self) -> None:
        super().__init__()
        self._rooms: Dict[str, RoomRuntime] = {}

    @classmethod
    def get_instance(cls) -> "MeetRoomWSManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _get_or_init_runtime(self, meeting: Dict[str, Any]) -> RoomRuntime:
        room_code = meeting["room_code"]
        runtime = self._rooms.get(room_code)
        if not runtime:
            runtime = RoomRuntime(
                room_code=room_code,
                meeting_id=meeting["id"],
                allow_screen_share=bool(meeting.get("allow_screen_share", False)),
                screen_share_policy=meeting.get("screen_share_policy", "REQUIRE_APPROVAL"),
                is_locked=bool(meeting.get("is_locked", False)),
            )
            self._rooms[room_code] = runtime
        else:
            runtime.allow_screen_share = bool(meeting.get("allow_screen_share", False))
            runtime.screen_share_policy = meeting.get("screen_share_policy", "REQUIRE_APPROVAL")
            runtime.is_locked = bool(meeting.get("is_locked", False))
        return runtime

    async def broadcast_room(
        self,
        room_code: str,
        payload: Dict[str, Any],
        exclude_key: Optional[str] = None,
    ) -> None:
        runtime = self._rooms.get(room_code)
        if not runtime:
            return
        for key, peer in list(runtime.peers.items()):
            if exclude_key and key == exclude_key:
                continue
            await send_ws_safe(peer.websocket, payload)

    async def notify_hosts_in_room(self, room_code: str, payload: Dict[str, Any]) -> None:
        runtime = self._rooms.get(room_code)
        if not runtime:
            return
        for peer in list(runtime.peers.values()):
            if peer.role == "HOST":
                await send_ws_safe(peer.websocket, payload)

    async def update_room_runtime_settings(self, meeting: Dict[str, Any]) -> None:
        runtime = self._get_or_init_runtime(meeting)
        await self.broadcast_room(
            runtime.room_code,
            {
                "event": "ROOM_SETTINGS_UPDATED",
                "allow_screen_share": runtime.allow_screen_share,
                "screen_share_policy": runtime.screen_share_policy,
                "is_locked": runtime.is_locked,
            },
        )
        for peer in list(runtime.peers.values()):
            if peer.screen_sharing and not can_peer_share_screen(runtime, peer):
                peer.screen_sharing = False
                await send_ws_safe(
                    peer.websocket,
                    {"event": "FORCE_STOP_SCREEN_SHARE", "reason": "Chủ phòng đã tắt quyền chia sẻ màn hình."},
                )
                await self.broadcast_room(
                    runtime.room_code, {"event": "PEER_STATE_UPDATED", "peer": peer.to_public_dict()}
                )

    async def update_peer_screen_permission(
        self, room_code: str, target_user_id: str, can_share: bool
    ) -> None:
        runtime = self._rooms.get(room_code)
        if not runtime:
            return
        for peer in list(runtime.peers.values()):
            if peer.user_id == target_user_id:
                peer.can_share_screen = bool(can_share)
                if not can_peer_share_screen(runtime, peer) and peer.screen_sharing:
                    peer.screen_sharing = False
                    await send_ws_safe(
                        peer.websocket,
                        {"event": "FORCE_STOP_SCREEN_SHARE", "reason": "Quyền chia sẻ màn hình của bạn đã bị thu hồi."},
                    )
                await self.broadcast_room(
                    room_code, {"event": "PEER_STATE_UPDATED", "peer": peer.to_public_dict()}
                )

    async def close_room_on_end(self, room_code: str) -> None:
        runtime = self._rooms.get(room_code)
        if not runtime:
            return
        await self.broadcast_room(room_code, {"event": "MEETING_ENDED", "room_code": room_code})
        for peer in list(runtime.peers.values()):
            try:
                await peer.websocket.close(code=1000, reason="Meeting ended")
            except Exception:
                pass
        self._rooms.pop(room_code, None)

    async def connect_room_peer(
        self, websocket: WebSocket, room_code: str, ticket: str
    ) -> Optional[tuple[RoomRuntime, PeerConn]]:
        payload = verify_room_join_ticket(ticket)
        if not payload or payload.get("room_code") != room_code:
            await websocket.close(code=4401, reason="Invalid room ticket")
            return None

        repo = MeetingMongoRepository()
        part_repo = MeetingParticipantRepository()
        meeting = await repo.get_meeting_by_room_code(room_code)
        if not meeting or meeting.get("room_state") != "LIVE" or meeting.get("status") == "CANCELLED":
            await websocket.close(code=4410, reason="Meeting room is not live")
            return None

        runtime = self._get_or_init_runtime(meeting)
        pkey = str(payload["participant_key"])
        if pkey in runtime.kicked_keys:
            await websocket.close(code=4403, reason="Removed by host")
            return None

        can_share = bool(payload.get("can_share_screen", False))
        uid = payload.get("user_id")
        role = str(payload.get("role") or "PARTICIPANT")
        if uid:
            part_doc = await part_repo.get_participant(meeting["id"], uid)
            if part_doc:
                can_share = bool(part_doc.get("can_share_screen", False))
                role = part_doc.get("role", role)
        if pkey.startswith("knock:"):
            knock_doc = await part_repo.get_knock_by_id(pkey.split("knock:", 1)[1])
            if knock_doc and knock_doc.get("status") == "APPROVED":
                can_share = bool(knock_doc.get("can_share_screen", False))
            elif knock_doc and knock_doc.get("status") == "REJECTED":
                await websocket.close(code=4403, reason="Rejected")
                return None

        await websocket.accept()
        old_conn = runtime.peers.get(pkey)
        if old_conn:
            try:
                await old_conn.websocket.close(code=4000, reason="Replaced by new tab")
            except Exception:
                pass

        peer = PeerConn(
            participant_key=pkey,
            user_id=uid,
            display_name=str(payload.get("display_name") or "Thành viên"),
            role=role,
            can_share_screen=True if role == "HOST" else can_share,
            websocket=websocket,
        )
        runtime.peers[pkey] = peer

        await send_ws_safe(
            websocket,
            {
                "event": "ROOM_WELCOME",
                "self": peer.to_public_dict(),
                "peers": [p.to_public_dict() for p in runtime.peers.values() if p.participant_key != pkey],
                "settings": {
                    "allow_screen_share": runtime.allow_screen_share,
                    "screen_share_policy": runtime.screen_share_policy,
                    "is_locked": runtime.is_locked,
                },
            },
        )
        await self.broadcast_room(room_code, {"event": "PEER_JOINED", "peer": peer.to_public_dict()}, exclude_key=pkey)
        return runtime, peer

    async def handle_room_message(self, runtime: RoomRuntime, peer: PeerConn, data: Dict[str, Any]) -> None:
        event = str(data.get("event") or "")
        if event in ("WEBRTC_OFFER", "WEBRTC_ANSWER", "WEBRTC_ICE"):
            target = runtime.peers.get(str(data.get("target_key") or ""))
            if target:
                await send_ws_safe(target.websocket, {**data, "from_key": peer.participant_key})
            return

        if event == "MEDIA_STATE":
            if "mic_on" in data:
                peer.mic_on = bool(data["mic_on"])
            if "cam_on" in data:
                peer.cam_on = bool(data["cam_on"])
            if "hand_raised" in data:
                peer.hand_raised = bool(data["hand_raised"])
            await self.broadcast_room(runtime.room_code, {"event": "PEER_STATE_UPDATED", "peer": peer.to_public_dict()})
            return

        if event == "SCREEN_SHARE_START":
            if not can_peer_share_screen(runtime, peer):
                await send_ws_safe(
                    peer.websocket,
                    {"event": "FORCE_STOP_SCREEN_SHARE", "reason": "Chủ phòng chưa cho phép bạn chia sẻ màn hình."},
                )
                return
            peer.screen_sharing = True
            await self.broadcast_room(runtime.room_code, {"event": "PEER_STATE_UPDATED", "peer": peer.to_public_dict()})
            return

        if event == "SCREEN_SHARE_STOP":
            peer.screen_sharing = False
            await self.broadcast_room(runtime.room_code, {"event": "PEER_STATE_UPDATED", "peer": peer.to_public_dict()})
            return

        if event == "ROOM_CHAT":
            text = str(data.get("text") or "").strip()[:1000]
            if not text:
                return
            await self.broadcast_room(
                runtime.room_code,
                {
                    "event": "ROOM_CHAT",
                    "sender_key": peer.participant_key,
                    "sender_name": peer.display_name,
                    "sender_role": peer.role,
                    "text": text,
                    "timestamp": to_vn_iso(get_vn_now()),
                },
            )
            return

        if peer.role == "HOST":
            await self._handle_host_signal(runtime, data)

    async def _handle_host_signal(self, runtime: RoomRuntime, data: Dict[str, Any]) -> None:
        event = str(data.get("event") or "")
        target_key = str(data.get("target_key") or "")
        if event == "HOST_MUTE_ALL":
            for p in list(runtime.peers.values()):
                if p.role != "HOST":
                    p.mic_on = False
                    await send_ws_safe(p.websocket, {"event": "FORCE_MUTE"})
                    await self.broadcast_room(runtime.room_code, {"event": "PEER_STATE_UPDATED", "peer": p.to_public_dict()})
        elif event == "HOST_FORCE_MUTE" and target_key in runtime.peers:
            target = runtime.peers[target_key]
            target.mic_on = False
            await send_ws_safe(target.websocket, {"event": "FORCE_MUTE"})
            await self.broadcast_room(runtime.room_code, {"event": "PEER_STATE_UPDATED", "peer": target.to_public_dict()})
        elif event == "HOST_FORCE_STOP_SCREEN" and target_key in runtime.peers:
            target = runtime.peers[target_key]
            target.screen_sharing = False
            await send_ws_safe(
                target.websocket,
                {"event": "FORCE_STOP_SCREEN_SHARE", "reason": "Chủ phòng đã dừng chia sẻ màn hình của bạn."},
            )
            await self.broadcast_room(runtime.room_code, {"event": "PEER_STATE_UPDATED", "peer": target.to_public_dict()})
        elif event == "HOST_KICK_PEER" and target_key in runtime.peers:
            target = runtime.peers[target_key]
            if target.role == "HOST":
                return
            runtime.kicked_keys.add(target_key)
            await send_ws_safe(target.websocket, {"event": "ROOM_KICKED", "reason": "Bạn đã bị mời rời khỏi phòng."})
            try:
                await target.websocket.close(code=4403, reason="Kicked by host")
            except Exception:
                pass

    async def disconnect_room_peer(self, room_code: str, participant_key: str) -> None:
        runtime = self._rooms.get(room_code)
        if not runtime:
            return
        if runtime.peers.pop(participant_key, None):
            await self.broadcast_room(room_code, {"event": "PEER_LEFT", "participant_key": participant_key})
