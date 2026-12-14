"""
FastAPI REST Router cho quản lý lịch họp, danh bạ thành viên, RSVP và xuất ICS.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Response

from src.modules.shared.auth.dependencies import get_current_user
from src.modules.shared.meetings.schemas import (
    ConflictCheckRequest,
    ConflictCheckResponse,
    DirectoryUserResponse,
    MeetingCancelRequest,
    MeetingCreateRequest,
    MeetingItemResponse,
    MeetingListResponse,
    MeetingRsvpRequest,
    MeetingUpdateRequest,
)
from src.modules.shared.meetings.service import MeetingService

meetings_router = APIRouter(prefix="/shared/meetings", tags=["Shared Meetings"])


@meetings_router.get("/directory/users", response_model=List[DirectoryUserResponse])
async def list_directory_users(
    search: Optional[str] = Query(default=None, max_length=100),
    limit: int = Query(default=30, ge=1, le=100),
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> List[DirectoryUserResponse]:
    """Lấy danh bạ người dùng trong hệ thống để mời tham gia cuộc họp."""
    _ = current_user
    return await MeetingService().list_directory_users(search=search, limit=limit)


@meetings_router.post("/conflicts/check", response_model=ConflictCheckResponse)
async def check_meeting_conflicts(
    req: ConflictCheckRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> ConflictCheckResponse:
    """Kiểm tra trùng phòng họp Offline và trùng lịch người tham dự."""
    _ = current_user
    return await MeetingService().check_conflicts(req)


@meetings_router.post("", response_model=MeetingItemResponse, status_code=201)
async def create_meeting(
    req: MeetingCreateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> MeetingItemResponse:
    """Tạo cuộc họp mới (Online / Offline / Hybrid) kèm passcode & gửi thông báo."""
    return await MeetingService().create_meeting(req, current_user)


@meetings_router.get("", response_model=MeetingListResponse)
async def list_meetings(
    filter_tab: str = Query(default="all"),
    search: Optional[str] = Query(default=None, max_length=100),
    status: Optional[str] = Query(default=None),
    mode: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=50),
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> MeetingListResponse:
    """Danh sách cuộc họp có phân trang theo tab và từ khóa."""
    return await MeetingService().list_meetings(
        current_user=current_user,
        filter_tab=filter_tab,
        search=search,
        status_filter=status,
        mode_filter=mode,
        page=page,
        page_size=page_size,
    )


@meetings_router.get("/{meeting_id}", response_model=MeetingItemResponse)
async def get_meeting_detail(
    meeting_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> MeetingItemResponse:
    """Xem chi tiết cuộc họp."""
    return await MeetingService().get_meeting_detail(meeting_id, current_user)


@meetings_router.patch("/{meeting_id}", response_model=MeetingItemResponse)
async def update_meeting(
    meeting_id: str,
    req: MeetingUpdateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> MeetingItemResponse:
    """Cập nhật / dời lịch cuộc họp (reset RSVP về PENDING nếu đổi giờ)."""
    return await MeetingService().update_meeting(meeting_id, req, current_user)


@meetings_router.post("/{meeting_id}/cancel", response_model=MeetingItemResponse)
async def cancel_meeting(
    meeting_id: str,
    req: MeetingCancelRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> MeetingItemResponse:
    """Hủy cuộc họp và thông báo cho toàn bộ người tham gia."""
    return await MeetingService().cancel_meeting(meeting_id, req.reason, current_user)


@meetings_router.post("/{meeting_id}/rsvp", response_model=MeetingItemResponse)
async def respond_rsvp(
    meeting_id: str,
    req: MeetingRsvpRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> MeetingItemResponse:
    """Phản hồi tham gia cuộc họp (ACCEPTED / DECLINED / TENTATIVE)."""
    return await MeetingService().respond_rsvp(meeting_id, req, current_user)


@meetings_router.get("/{meeting_id}/ics")
async def export_meeting_ics(
    meeting_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Response:
    """Xuất tệp lịch .ics chuẩn múi giờ Asia/Ho_Chi_Minh."""
    filename, ics_content = await MeetingService().export_ics(meeting_id, current_user)
    return Response(
        content=ics_content,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
