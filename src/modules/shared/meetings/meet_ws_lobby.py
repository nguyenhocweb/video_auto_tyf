"""
Registry quản lý WebSocket phòng chờ (Waiting Room Knocks & Waiters).
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import WebSocket

from src.modules.shared.meetings.meet_ws_models import send_ws_safe


class MeetLobbyRegistry:
    """Theo dõi các socket đang đứng chờ duyệt hoặc chờ chủ phòng mở họp."""

    def __init__(self) -> None:
        self._lobby_knocks: Dict[str, WebSocket] = {}
        self._lobby_waiters: Dict[str, Dict[str, WebSocket]] = {}

    async def register_lobby_knock(self, knock_id: str, websocket: WebSocket) -> None:
        self._lobby_knocks[knock_id] = websocket

    def unregister_lobby_knock(self, knock_id: str) -> None:
        self._lobby_knocks.pop(knock_id, None)

    async def register_lobby_waiter(self, room_code: str, waiter_key: str, websocket: WebSocket) -> None:
        self._lobby_waiters.setdefault(room_code, {})[waiter_key] = websocket

    def unregister_lobby_waiter(self, room_code: str, waiter_key: str) -> None:
        waiters = self._lobby_waiters.get(room_code)
        if waiters:
            waiters.pop(waiter_key, None)
            if not waiters:
                self._lobby_waiters.pop(room_code, None)

    async def push_lobby_decision(self, knock_id: str, payload: Dict[str, Any]) -> None:
        ws = self._lobby_knocks.get(knock_id)
        if ws:
            await send_ws_safe(ws, payload)

    async def push_room_opened(self, room_code: str) -> None:
        waiters: List[WebSocket] = list(self._lobby_waiters.get(room_code, {}).values())
        for ws in waiters:
            await send_ws_safe(ws, {"event": "ROOM_OPENED", "room_code": room_code})
