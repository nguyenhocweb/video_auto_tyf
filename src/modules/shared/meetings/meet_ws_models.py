"""
Dataclasses và hàm kiểm tra quyền chia sẻ màn hình phía server cho WebSocket Live Room.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Set

from fastapi import WebSocket


@dataclass
class PeerConn:
    participant_key: str
    user_id: Optional[str]
    display_name: str
    role: str
    can_share_screen: bool
    websocket: WebSocket
    mic_on: bool = False
    cam_on: bool = False
    screen_sharing: bool = False
    hand_raised: bool = False

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "participant_key": self.participant_key,
            "user_id": self.user_id,
            "display_name": self.display_name,
            "role": self.role,
            "can_share_screen": self.can_share_screen,
            "mic_on": self.mic_on,
            "cam_on": self.cam_on,
            "screen_sharing": self.screen_sharing,
            "hand_raised": self.hand_raised,
        }


@dataclass
class RoomRuntime:
    room_code: str
    meeting_id: str
    allow_screen_share: bool = False
    screen_share_policy: str = "REQUIRE_APPROVAL"
    is_locked: bool = False
    peers: Dict[str, PeerConn] = field(default_factory=dict)
    kicked_keys: Set[str] = field(default_factory=set)


def can_peer_share_screen(runtime: RoomRuntime, peer: PeerConn) -> bool:
    """Server authoritative check trước khi cho phép phát luồng screen-share."""
    if peer.role == "HOST":
        return True
    if not runtime.allow_screen_share:
        return False
    if runtime.screen_share_policy == "HOST_ONLY":
        return False
    if runtime.screen_share_policy == "ALL":
        return True
    return bool(peer.can_share_screen)


async def send_ws_safe(ws: WebSocket, payload: Dict[str, Any]) -> bool:
    """Gửi JSON qua WebSocket an toàn, không ném ngoại lệ khi socket đã đóng."""
    try:
        await ws.send_json(payload)
        return True
    except Exception:
        return False
