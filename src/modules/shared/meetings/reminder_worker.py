"""
Background Worker nhắc lịch trước giờ họp (15 phút) và dọn dẹp phòng họp quá hạn.
Theo đúng pattern singleton của AutomationScheduler.
"""
from __future__ import annotations

import asyncio
import datetime
import logging
from typing import Optional

from src.core.utils.date_utils import to_vn_iso
from src.modules.shared.meetings.meet_ws import MeetRoomWSManager
from src.modules.shared.meetings.repository import MeetingMongoRepository, ensure_utc_dt
from src.modules.shared.meetings.repository_participants import MeetingParticipantRepository
from src.modules.shared.notifications.service import NotificationService

logger = logging.getLogger(__name__)


class MeetingReminderScheduler:
    """Singleton asyncio worker chạy mỗi 30 giây."""

    _instance: Optional["MeetingReminderScheduler"] = None

    def __init__(self, interval_seconds: int = 30) -> None:
        self._interval_seconds = interval_seconds
        self._task: Optional[asyncio.Task[None]] = None
        self._running = False

    @classmethod
    def get_instance(cls) -> "MeetingReminderScheduler":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._running = True
            self._task = asyncio.create_task(self._run_loop())
            logger.info("[MeetingReminderScheduler] Started (30s interval)")

    def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None

    async def run_once(self) -> None:
        repo = MeetingMongoRepository()
        part_repo = MeetingParticipantRepository()
        notify = NotificationService()
        ws_manager = MeetRoomWSManager.get_instance()

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        window_end = now_utc + datetime.timedelta(minutes=16)

        due_meetings = await repo.find_due_reminder_meetings(now_utc, window_end)
        for m in due_meetings:
            locked = await repo.mark_reminder_sent_atomic(m["id"], now_utc)
            if not locked:
                continue
            parts = (await part_repo.get_participants_by_meeting_ids([m["id"]])).get(m["id"], [])
            start_vn = to_vn_iso(ensure_utc_dt(m["start_time"]))[11:16]
            for p in parts:
                if p.get("rsvp_status") == "DECLINED":
                    continue
                await notify.create_and_push(
                    user_id=p["user_id"],
                    type="MEETING_REMINDER",
                    title=f"Sắp đến giờ họp: {m['title']}",
                    message=f"Cuộc họp sẽ bắt đầu lúc {start_vn} (còn khoảng 15 phút).",
                    level="INFO",
                    metadata={"meeting_id": m["id"], "room_code": m.get("room_code")},
                )

        zombie_cutoff = now_utc - datetime.timedelta(hours=2)
        zombies = await repo.find_zombie_live_meetings(zombie_cutoff)
        for z in zombies:
            await repo.update_meeting(
                z["id"],
                {"status": "ENDED", "room_state": "ENDED", "ended_at": now_utc, "updated_at": now_utc},
            )
            if z.get("room_code"):
                await ws_manager.close_room_on_end(z["room_code"])

    async def _run_loop(self) -> None:
        while self._running:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("[MeetingReminderScheduler] Lỗi vòng lặp nhắc họp: %s", exc)
            await asyncio.sleep(self._interval_seconds)
