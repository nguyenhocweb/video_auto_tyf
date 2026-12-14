"""
Tạo file lịch RFC 5545 (.ics) tương thích Google Calendar / Outlook / Apple Calendar
theo chuẩn múi giờ Asia/Ho_Chi_Minh (UTC+7).
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, Optional

from src.core.utils.date_utils import VN_TZ


def _escape_ics_text(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _format_ics_utc(dt: datetime.datetime) -> str:
    if dt.tzinfo is None:
        aware = dt.replace(tzinfo=datetime.timezone.utc)
    else:
        aware = dt.astimezone(datetime.timezone.utc)
    return aware.strftime("%Y%m%dT%H%M%SZ")


def _format_ics_vn_local(dt: datetime.datetime) -> str:
    if dt.tzinfo is None:
        aware = dt.replace(tzinfo=datetime.timezone.utc).astimezone(VN_TZ)
    else:
        aware = dt.astimezone(VN_TZ)
    return aware.strftime("%Y%m%dT%H%M%S")


def build_meeting_ics(meeting: Dict[str, Any], join_url: Optional[str] = None) -> str:
    """Sinh nội dung .ics theo RFC 5545."""
    uid = f"meeting-{meeting['id']}@videoai.studio"
    dtstamp = _format_ics_utc(datetime.datetime.now(datetime.timezone.utc))
    dtstart = _format_ics_vn_local(meeting["start_time"])
    dtend = _format_ics_vn_local(meeting["end_time"])

    summary = _escape_ics_text(meeting.get("title") or "Cuộc họp")
    desc_parts = [meeting.get("description") or ""]
    if join_url:
        desc_parts.append(f"Link tham gia: {join_url}")
    description = _escape_ics_text("\n".join([p for p in desc_parts if p]))

    location_parts = []
    if meeting.get("location"):
        location_parts.append(meeting["location"])
    if join_url and meeting.get("meeting_mode") in ("ONLINE", "HYBRID"):
        location_parts.append(join_url)
    location = _escape_ics_text(" | ".join(location_parts) or "Online Meeting")
    status_ics = "CANCELLED" if meeting.get("status") == "CANCELLED" else "CONFIRMED"

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Video AI Studio//Meeting Scheduler//VI",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VTIMEZONE",
        "TZID:Asia/Ho_Chi_Minh",
        "BEGIN:STANDARD",
        "TZOFFSETFROM:+0700",
        "TZOFFSETTO:+0700",
        "TZNAME:+07",
        "DTSTART:19700101T000000",
        "END:STANDARD",
        "END:VTIMEZONE",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{dtstamp}",
        f"DTSTART;TZID=Asia/Ho_Chi_Minh:{dtstart}",
        f"DTEND;TZID=Asia/Ho_Chi_Minh:{dtend}",
        f"SUMMARY:{summary}",
        f"DESCRIPTION:{description}",
        f"LOCATION:{location}",
        f"STATUS:{status_ics}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"
