"""
Serializer & builder helpers cho `MeetingService` và `MeetingRoomService`.
"""
from __future__ import annotations

import datetime
import json
import os
import uuid
from typing import Any, Dict, List, Optional, Tuple

from src.core.config import settings
from src.core.utils.date_utils import to_vn_iso
from src.modules.shared.meetings.repository import ensure_utc_dt
from src.modules.shared.meetings.schemas import (
    IceServerResponse,
    KnockItemResponse,
    MeetingItemResponse,
    ParticipantResponse,
)
from src.modules.shared.meetings.security import (
    decrypt_passcode,
    encrypt_passcode,
    generate_raw_token,
    hash_token,
)


def get_ice_servers() -> List[IceServerResponse]:
    """Đọc cấu hình STUN/TURN từ env MEETING_ICE_SERVERS hoặc dùng Google STUN mặc định."""
    raw = os.getenv("MEETING_ICE_SERVERS", "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [IceServerResponse(**item) for item in parsed if isinstance(item, dict)]
        except Exception:
            pass
    return [IceServerResponse(urls=["stun:stun.l.google.com:19302", "stun:stun1.l.google.com:19302"])]


def build_join_urls(
    room_code: Optional[str],
    personal_token: Optional[str] = None,
    share_token: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    if not room_code:
        return None, None
    base = settings.FRONTEND_URL.rstrip("/")
    personal_url = (
        f"{base}/meet/{room_code}?invite={personal_token}"
        if personal_token
        else f"{base}/meet/{room_code}"
    )
    share_url = f"{base}/meet/{room_code}?share={share_token}" if share_token else None
    return personal_url, share_url


def build_participant_doc(
    meeting_id: str,
    user_info: Dict[str, Any],
    role: str,
    rsvp_status: str,
    can_share_screen: bool,
) -> Dict[str, Any]:
    raw_token = generate_raw_token()
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    return {
        "id": str(uuid.uuid4()),
        "meeting_id": meeting_id,
        "user_id": user_info["id"],
        "full_name": user_info.get("full_name") or user_info.get("email") or "Thành viên",
        "email": user_info.get("email") or "",
        "avatar_url": user_info.get("avatar_url"),
        "role": role,
        "rsvp_status": rsvp_status,
        "rsvp_note": None,
        "can_share_screen": bool(can_share_screen),
        "personal_invite_token_hash": hash_token(raw_token),
        "personal_invite_token_cipher": encrypt_passcode(raw_token),
        "responded_at": now_utc if role == "HOST" else None,
        "created_at": now_utc,
    }


def serialize_room_summary(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": doc["id"],
        "title": doc["title"],
        "description": doc.get("description", ""),
        "meeting_mode": doc["meeting_mode"],
        "room_code": doc.get("room_code"),
        "location": doc.get("location"),
        "start_time": to_vn_iso(ensure_utc_dt(doc["start_time"])),
        "end_time": to_vn_iso(ensure_utc_dt(doc["end_time"])),
        "status": doc["status"],
        "room_state": doc.get("room_state", "NOT_OPENED"),
        "allow_screen_share": bool(doc.get("allow_screen_share", False)),
        "screen_share_policy": doc.get("screen_share_policy", "REQUIRE_APPROVAL"),
        "is_locked": bool(doc.get("is_locked", False)),
        "host_id": doc["host_id"],
        "host_name": doc.get("host_name", ""),
    }


def serialize_knock_item(doc: Dict[str, Any]) -> KnockItemResponse:
    return KnockItemResponse(
        id=doc["id"],
        meeting_id=doc["meeting_id"],
        room_code=doc["room_code"],
        user_id=doc.get("user_id"),
        guest_name=doc["guest_name"],
        access_via=doc.get("access_via", "SHARED_LINK"),
        status=doc["status"],
        room_join_ticket=doc.get("room_join_ticket"),
        can_share_screen=bool(doc.get("can_share_screen", False)),
        created_at=to_vn_iso(ensure_utc_dt(doc["created_at"])),
        decided_at=to_vn_iso(ensure_utc_dt(doc["decided_at"])) if doc.get("decided_at") else None,
    )


def serialize_meeting_item(
    doc: Dict[str, Any],
    participant_rows: List[Dict[str, Any]],
    viewer_id: str,
) -> MeetingItemResponse:
    is_host = doc["host_id"] == viewer_id
    room_code = doc.get("room_code")
    share_plain = decrypt_passcode(doc.get("share_token_cipher") or "") if is_host else None
    _, share_url = build_join_urls(room_code, share_token=share_plain)
    passcode_plain = decrypt_passcode(doc.get("passcode_cipher") or "") if is_host else None

    my_rsvp = None
    my_role = None
    my_join_url = None
    serialized_parts: List[ParticipantResponse] = []
    counts = {"ACCEPTED": 0, "PENDING": 0, "DECLINED": 0, "TENTATIVE": 0}

    for row in participant_rows:
        rsvp = row.get("rsvp_status", "PENDING")
        if rsvp in counts:
            counts[rsvp] += 1
        raw_personal = decrypt_passcode(row.get("personal_invite_token_cipher") or "")
        personal_url, _ = build_join_urls(room_code, personal_token=raw_personal)
        is_self = row["user_id"] == viewer_id
        if is_self:
            my_rsvp = rsvp
            my_role = row.get("role")
            my_join_url = personal_url
        serialized_parts.append(
            ParticipantResponse(
                id=row["id"],
                meeting_id=row["meeting_id"],
                user_id=row["user_id"],
                full_name=row.get("full_name", ""),
                email=row.get("email", ""),
                avatar_url=row.get("avatar_url"),
                role=row.get("role", "PARTICIPANT"),
                rsvp_status=rsvp,
                rsvp_note=row.get("rsvp_note"),
                can_share_screen=bool(row.get("can_share_screen", False)),
                responded_at=(
                    to_vn_iso(ensure_utc_dt(row["responded_at"])) if row.get("responded_at") else None
                ),
                personal_join_url=personal_url if (is_host or is_self) else None,
            )
        )

    return MeetingItemResponse(
        id=doc["id"],
        title=doc["title"],
        description=doc.get("description", ""),
        meeting_mode=doc["meeting_mode"],
        start_time=to_vn_iso(ensure_utc_dt(doc["start_time"])),
        end_time=to_vn_iso(ensure_utc_dt(doc["end_time"])),
        location=doc.get("location"),
        room_code=room_code,
        status=doc["status"],
        room_state=doc.get("room_state", "NOT_OPENED"),
        allow_screen_share=bool(doc.get("allow_screen_share", False)),
        screen_share_policy=doc.get("screen_share_policy", "REQUIRE_APPROVAL"),
        is_locked=bool(doc.get("is_locked", False)),
        host_id=doc["host_id"],
        host_name=doc.get("host_name", ""),
        host_email=doc.get("host_email", ""),
        my_rsvp_status=my_rsvp,
        my_role=my_role,
        my_join_url=my_join_url,
        share_join_url=share_url if is_host else None,
        passcode=passcode_plain if is_host else None,
        participants=serialized_parts,
        accepted_count=counts["ACCEPTED"],
        pending_count=counts["PENDING"],
        declined_count=counts["DECLINED"],
        tentative_count=counts["TENTATIVE"],
        cancel_reason=doc.get("cancel_reason"),
        opened_at=to_vn_iso(ensure_utc_dt(doc["opened_at"])) if doc.get("opened_at") else None,
        ended_at=to_vn_iso(ensure_utc_dt(doc["ended_at"])) if doc.get("ended_at") else None,
        created_at=to_vn_iso(ensure_utc_dt(doc["created_at"])),
        updated_at=to_vn_iso(ensure_utc_dt(doc["updated_at"])),
    )
