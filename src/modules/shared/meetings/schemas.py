"""
Pydantic v2 Schemas cho tính năng Đặt lịch Họp & Phòng họp Trực tuyến.
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from src.core.utils.date_utils import VN_TZ

MeetingMode = Literal["ONLINE", "OFFLINE", "HYBRID"]
MeetingStatus = Literal["SCHEDULED", "LIVE", "ENDED", "CANCELLED"]
RoomState = Literal["NOT_OPENED", "LIVE", "ENDED"]
ScreenSharePolicy = Literal["HOST_ONLY", "REQUIRE_APPROVAL", "ALL"]
RsvpStatus = Literal["PENDING", "ACCEPTED", "DECLINED", "TENTATIVE"]
ParticipantRole = Literal["HOST", "CO_HOST", "PARTICIPANT"]
KnockStatus = Literal["WAITING_APPROVAL", "APPROVED", "REJECTED", "EXPIRED"]


def normalize_to_vn_aware(dt: datetime.datetime) -> datetime.datetime:
    """Chuẩn hóa datetime đầu vào về timezone-aware UTC+7."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=VN_TZ)
    return dt.astimezone(VN_TZ)


def normalize_to_utc(dt: datetime.datetime) -> datetime.datetime:
    """Chuẩn hóa datetime sang UTC-aware để lưu và truy vấn MongoDB chính xác."""
    return normalize_to_vn_aware(dt).astimezone(datetime.timezone.utc)


def validate_time_window(start_time: datetime.datetime, end_time: datetime.datetime) -> None:
    """Kiểm tra start < end và thời lượng cuộc họp hợp lệ (5 phút - 12 giờ)."""
    start_utc = normalize_to_utc(start_time)
    end_utc = normalize_to_utc(end_time)
    if end_utc <= start_utc:
        raise ValueError("Thời gian kết thúc phải sau thời gian bắt đầu.")
    minutes = (end_utc - start_utc).total_seconds() / 60.0
    if minutes < 5:
        raise ValueError("Thời lượng cuộc họp tối thiểu là 5 phút.")
    if minutes > 720:
        raise ValueError("Thời lượng cuộc họp tối đa là 12 giờ.")


class MeetingCreateRequest(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    description: str = Field(default="", max_length=3000)
    meeting_mode: MeetingMode = "ONLINE"
    start_time: datetime.datetime
    end_time: datetime.datetime
    location: Optional[str] = Field(default=None, max_length=250)
    passcode: Optional[str] = Field(default=None, min_length=4, max_length=20)
    allow_screen_share: bool = False
    screen_share_policy: ScreenSharePolicy = "REQUIRE_APPROVAL"
    is_locked: bool = False
    participant_ids: List[str] = Field(default_factory=list)

    @field_validator("title", "description", "location", "passcode", mode="before")
    @classmethod
    def _strip_strings(cls, v: Any) -> Any:
        if isinstance(v, str):
            trimmed = v.strip()
            return trimmed if trimmed else None
        return v

    @field_validator("description", mode="before")
    @classmethod
    def _default_description(cls, v: Any) -> str:
        return v.strip() if isinstance(v, str) else ""

    @model_validator(mode="after")
    def _validate_meeting(self) -> "MeetingCreateRequest":
        validate_time_window(self.start_time, self.end_time)
        if self.meeting_mode in ("OFFLINE", "HYBRID") and not self.location:
            raise ValueError("Cuộc họp Offline hoặc Hybrid bắt buộc phải nhập phòng/địa điểm.")
        return self


class MeetingUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=3, max_length=200)
    description: Optional[str] = Field(default=None, max_length=3000)
    meeting_mode: Optional[MeetingMode] = None
    start_time: Optional[datetime.datetime] = None
    end_time: Optional[datetime.datetime] = None
    location: Optional[str] = Field(default=None, max_length=250)
    passcode: Optional[str] = Field(default=None, min_length=4, max_length=20)
    allow_screen_share: Optional[bool] = None
    screen_share_policy: Optional[ScreenSharePolicy] = None
    is_locked: Optional[bool] = None
    participant_ids: Optional[List[str]] = None
    reschedule_reason: Optional[str] = Field(default=None, max_length=500)

    @field_validator("title", "location", "passcode", "reschedule_reason", mode="before")
    @classmethod
    def _strip_optional(cls, v: Any) -> Any:
        if isinstance(v, str):
            trimmed = v.strip()
            return trimmed if trimmed else None
        return v


class MeetingCancelRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


class MeetingRsvpRequest(BaseModel):
    status: Literal["ACCEPTED", "DECLINED", "TENTATIVE"]
    note: Optional[str] = Field(default=None, max_length=300)


class ConflictCheckRequest(BaseModel):
    start_time: datetime.datetime
    end_time: datetime.datetime
    participant_ids: List[str] = Field(default_factory=list)
    location: Optional[str] = Field(default=None, max_length=250)
    meeting_mode: MeetingMode = "ONLINE"
    exclude_meeting_id: Optional[str] = None

    @model_validator(mode="after")
    def _validate_window(self) -> "ConflictCheckRequest":
        validate_time_window(self.start_time, self.end_time)
        return self


class MeetingAccessRequest(BaseModel):
    invite_token: Optional[str] = Field(default=None, max_length=200)
    share_token: Optional[str] = Field(default=None, max_length=200)
    passcode: Optional[str] = Field(default=None, max_length=30)
    guest_name: Optional[str] = Field(default=None, max_length=80)


class RoomSettingsUpdateRequest(BaseModel):
    allow_screen_share: Optional[bool] = None
    screen_share_policy: Optional[ScreenSharePolicy] = None
    is_locked: Optional[bool] = None


class KnockDecisionRequest(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    allow_screen_share: bool = False


class ParticipantPermissionRequest(BaseModel):
    can_share_screen: bool


class DirectoryUserResponse(BaseModel):
    id: str
    email: str
    full_name: str
    role: str
    avatar_url: Optional[str] = None


class ParticipantResponse(BaseModel):
    id: str
    meeting_id: str
    user_id: str
    full_name: str
    email: str
    avatar_url: Optional[str] = None
    role: ParticipantRole
    rsvp_status: RsvpStatus
    rsvp_note: Optional[str] = None
    can_share_screen: bool = False
    responded_at: Optional[str] = None
    personal_join_url: Optional[str] = None


class ConflictWarning(BaseModel):
    kind: Literal["ROOM_CONFLICT", "PARTICIPANT_CONFLICT"]
    message: str
    meeting_id: str
    meeting_title: str
    start_time: str
    end_time: str
    user_id: Optional[str] = None
    user_name: Optional[str] = None


class ConflictCheckResponse(BaseModel):
    has_room_conflict: bool
    has_participant_conflict: bool
    warnings: List[ConflictWarning] = Field(default_factory=list)


class MeetingItemResponse(BaseModel):
    id: str
    title: str
    description: str
    meeting_mode: MeetingMode
    start_time: str
    end_time: str
    timezone: str = "Asia/Ho_Chi_Minh"
    location: Optional[str] = None
    room_code: Optional[str] = None
    status: MeetingStatus
    room_state: RoomState
    allow_screen_share: bool
    screen_share_policy: ScreenSharePolicy
    is_locked: bool
    host_id: str
    host_name: str
    host_email: str
    my_rsvp_status: Optional[RsvpStatus] = None
    my_role: Optional[ParticipantRole] = None
    my_join_url: Optional[str] = None
    share_join_url: Optional[str] = None
    passcode: Optional[str] = None
    participants: List[ParticipantResponse] = Field(default_factory=list)
    accepted_count: int = 0
    pending_count: int = 0
    declined_count: int = 0
    tentative_count: int = 0
    cancel_reason: Optional[str] = None
    opened_at: Optional[str] = None
    ended_at: Optional[str] = None
    created_at: str
    updated_at: str


class MeetingListResponse(BaseModel):
    items: List[MeetingItemResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class KnockItemResponse(BaseModel):
    id: str
    meeting_id: str
    room_code: str
    user_id: Optional[str] = None
    guest_name: str
    access_via: str
    status: KnockStatus
    room_join_ticket: Optional[str] = None
    can_share_screen: bool = False
    created_at: str
    decided_at: Optional[str] = None


class IceServerResponse(BaseModel):
    urls: List[str] | str
    username: Optional[str] = None
    credential: Optional[str] = None


class MeetingAccessResponse(BaseModel):
    access_state: Literal[
        "ENTER_LIVE",
        "WAIT_HOST_START",
        "PASSCODE_REQUIRED",
        "WAITING_APPROVAL",
        "REJECTED",
        "OFFLINE_ONLY",
        "ENDED",
        "CANCELLED",
        "LOCKED",
    ]
    message: str
    meeting: Dict[str, Any]
    can_bypass_passcode: bool = False
    is_host: bool = False
    can_share_screen: bool = False
    room_join_ticket: Optional[str] = None
    knock_id: Optional[str] = None
    knock_token: Optional[str] = None
    ice_servers: List[IceServerResponse] = Field(default_factory=list)
