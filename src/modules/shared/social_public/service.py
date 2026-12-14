import re
import logging
from typing import Any, Dict, List, Optional
from fastapi import HTTPException

from src.core.config import settings
from src.core.engines.facebook.facebook_reels_publisher import FacebookReelsPublisher
from src.core.engines.facebook.facebook_token_helper import FacebookTokenHelper
from src.modules.creator.facebook.schemas import (
    FacebookPageItem,
    FacebookPostItem,
    FacebookVideoItem,
)
from src.modules.creator.tiktok.schemas import TikTokVideoListResponse
from src.modules.creator.tiktok.service import TikTokService
from src.modules.shared.social_public.fb_helper import (
    build_token_status_response,
    fetch_pages_for_user_token,
    inspect_token_safe,
    sanitize_public_pages,
)
from src.modules.shared.social_public.ip_helper import build_tiktok_user_key
from src.modules.shared.social_public.repository import SocialPublicRepository
from src.modules.shared.social_public.schemas import (
    PublicFacebookConnectResponse,
    PublicFacebookTokenStatusResponse,
    PublicTikTokChannelListResponse,
)

logger = logging.getLogger("social_public_service")

_SESSION_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{8,64}$")
_ALLOWED_TIKTOK_PATHS = {"/connect/tiktok", "/creator/tiktok"}


def validate_session_id(session_id: str) -> str:
    """Chuẩn hóa và xác thực session_id."""
    clean = (session_id or "").strip()
    if not _SESSION_PATTERN.match(clean):
        raise HTTPException(
            status_code=400,
            detail="Mã phiên không hợp lệ. Vui lòng tải lại trang để khởi tạo phiên mới.",
        )
    return clean


def resolve_tiktok_redirect_path(fe_path: Optional[str]) -> str:
    """Chỉ cho phép đường dẫn nội bộ an toàn sau khi TikTok OAuth callback."""
    clean = (fe_path or "").strip()
    return clean if clean in _ALLOWED_TIKTOK_PATHS else "/creator/tiktok"


class SocialPublicService:
    """Dịch vụ quản lý kết nối Facebook / TikTok kèm lưu IP máy và user_id vào MongoDB."""

    def __init__(self) -> None:
        self.repo = SocialPublicRepository()
        self.tiktok_service = TikTokService()

    async def get_facebook_token_status(
        self, session_id: str, client_ip: str = "unknown", user_id: str = ""
    ) -> PublicFacebookTokenStatusResponse:
        clean_id = validate_session_id(session_id)
        doc = await self.repo.get_facebook_session(clean_id, client_ip=client_ip, user_id=user_id)
        if not doc or not doc.get("user_token"):
            return PublicFacebookTokenStatusResponse(
                is_valid=False,
                has_token=False,
                error=None,
                expires_at_formatted="Chưa kết nối Token",
                token_type_label="Chưa kết nối",
                client_ip=client_ip if client_ip != "unknown" else None,
                saved_in_db=False,
            )
        info = await inspect_token_safe(doc["user_token"])
        base_status = build_token_status_response(doc, info)
        return PublicFacebookTokenStatusResponse(
            **base_status.model_dump(),
            client_ip=doc.get("client_ip") or (client_ip if client_ip != "unknown" else None),
            saved_in_db=True,
        )

    async def connect_facebook(
        self,
        session_id: str,
        user_token: str,
        client_ip: str = "unknown",
        user_agent: str = "",
        forwarded_for: str = "",
        user_id: str = "",
    ) -> PublicFacebookConnectResponse:
        clean_id = validate_session_id(session_id)
        token_to_use = user_token.strip()
        is_long_lived = False
        days_valid: Optional[float] = None

        if getattr(settings, "FB_APP_SECRET", "").strip():
            try:
                ex_res = await FacebookTokenHelper.exchange_to_long_lived_token(token_to_use)
                if ex_res.get("access_token"):
                    token_to_use = ex_res["access_token"]
                    days_valid = ex_res.get("expires_days", 60.0)
                    is_long_lived = True
            except Exception as ex:
                logger.info(f"Bỏ qua bước đổi Long-Lived Token: {ex}")

        raw_pages = await fetch_pages_for_user_token(token_to_use)
        await self.repo.upsert_facebook_session(
            session_id=clean_id,
            client_ip=client_ip,
            user_agent=user_agent,
            forwarded_for=forwarded_for,
            user_token=token_to_use,
            pages=raw_pages,
            is_long_lived=is_long_lived,
            days_valid=days_valid,
            user_id=user_id,
        )
        sanitized = sanitize_public_pages(raw_pages)
        await self.repo.upsert_machine_config(
            platform="facebook",
            client_ip=client_ip,
            user_agent=user_agent,
            forwarded_for=forwarded_for,
            session_id=clean_id,
            user_key=f"fb:{user_id or client_ip}",
            user_id=user_id,
            config_data={
                "pages_count": len(sanitized),
                "page_ids": [p.id for p in sanitized],
                "page_names": [p.name for p in sanitized],
                "is_long_lived": is_long_lived,
                "days_valid": days_valid,
            },
        )
        msg = (
            f"Đã kết nối {len(sanitized)} Fanpage và lưu cấu hình theo IP ({client_ip})."
            if client_ip != "unknown"
            else f"Đã kết nối thành công {len(sanitized)} Fanpage qua Meta Graph API."
        )
        return PublicFacebookConnectResponse(
            success=True,
            message=msg,
            is_long_lived=is_long_lived,
            days_valid=days_valid,
            pages_count=len(sanitized),
            pages=sanitized,
            client_ip=client_ip if client_ip != "unknown" else None,
        )

    async def get_facebook_pages(
        self, session_id: str, client_ip: str = "unknown", force_refresh: bool = False, user_id: str = ""
    ) -> List[FacebookPageItem]:
        clean_id = validate_session_id(session_id)
        doc = await self.repo.get_facebook_session(clean_id, client_ip=client_ip, user_id=user_id)
        if not doc:
            return []
        if force_refresh and doc.get("user_token"):
            try:
                raw_pages = await fetch_pages_for_user_token(doc["user_token"])
                await self.repo.update_facebook_pages(clean_id, client_ip, raw_pages, user_id=user_id)
                return sanitize_public_pages(raw_pages)
            except Exception as ex:
                logger.warning(f"Lỗi làm mới danh sách Fanpage: {ex}")
        return sanitize_public_pages(doc.get("pages", []))

    async def _find_page_token(self, session_id: str, client_ip: str, page_id: str, user_id: str = "") -> Optional[str]:
        doc = await self.repo.get_facebook_session(validate_session_id(session_id), client_ip=client_ip, user_id=user_id)
        if not doc:
            return None
        for p in doc.get("pages", []):
            if str(p.get("id")) == str(page_id):
                return p.get("access_token") or doc.get("user_token")
        return None

    async def get_facebook_page_videos(
        self, session_id: str, page_id: str, client_ip: str = "unknown", limit: int = 20, user_id: str = ""
    ) -> List[FacebookVideoItem]:
        token = await self._find_page_token(session_id, client_ip, page_id, user_id=user_id)
        if not token:
            return []
        raw_videos = await FacebookReelsPublisher.get_page_videos(page_id=page_id, access_token=token, limit=limit)
        return [FacebookVideoItem(**v) for v in raw_videos]

    async def get_facebook_page_posts(
        self, session_id: str, page_id: str, client_ip: str = "unknown", limit: int = 20, user_id: str = ""
    ) -> List[FacebookPostItem]:
        token = await self._find_page_token(session_id, client_ip, page_id, user_id=user_id)
        if not token:
            return []
        raw_posts = await FacebookReelsPublisher.get_page_posts(page_id=page_id, access_token=token, limit=limit)
        return [FacebookPostItem(**p) for p in raw_posts]

    async def disconnect_facebook_session(
        self, session_id: str, client_ip: str = "unknown", user_id: str = ""
    ) -> bool:
        return await self.repo.delete_facebook_session(validate_session_id(session_id), client_ip=client_ip, user_id=user_id)

    async def get_tiktok_auth_url(
        self,
        session_id: str,
        fe_origin: Optional[str],
        scope: Optional[str],
        client_ip: str = "unknown",
        user_agent: str = "",
        forwarded_for: str = "",
        user_id: str = "",
    ) -> str:
        clean_id = validate_session_id(session_id)
        user_key = build_tiktok_user_key(client_ip, clean_id, user_id=user_id)
        origin = (fe_origin or settings.FRONTEND_URL).rstrip("/")
        state = f"{user_key}___{origin}___/connect/tiktok"
        target_scope = scope or "user.info.basic,user.info.profile,user.info.stats,video.list"
        await self.repo.upsert_machine_config(
            platform="tiktok",
            client_ip=client_ip,
            user_agent=user_agent,
            forwarded_for=forwarded_for,
            session_id=clean_id,
            user_key=user_key,
            user_id=user_id,
            config_data={"status": "oauth_initiated", "scope": target_scope, "fe_origin": origin},
        )
        return self.tiktok_service.get_auth_url(user_id=state, scope=target_scope)

    async def record_tiktok_callback_config(
        self,
        user_key: str,
        client_ip: str,
        user_agent: str,
        forwarded_for: str,
        channel_data: Dict[str, Any],
    ) -> None:
        """Lưu thông tin IP máy và kênh TikTok vừa ủy quyền vào public_channel_configs."""
        uid = user_key.split(":", 1)[1] if user_key.startswith("social_user:") else ""
        existing = await self.repo.get_machine_config(platform="tiktok", client_ip=client_ip, user_id=uid)
        session_id = (existing or {}).get("session_id") or ""
        await self.repo.upsert_machine_config(
            platform="tiktok",
            client_ip=client_ip,
            user_agent=user_agent,
            forwarded_for=forwarded_for,
            session_id=session_id,
            user_key=user_key,
            user_id=uid,
            config_data={
                "status": "connected",
                "channel_id": channel_data.get("channel_id"),
                "display_name": channel_data.get("display_name"),
                "username": channel_data.get("username"),
            },
        )

    async def get_tiktok_channels(
        self, session_id: str, client_ip: str = "unknown", user_id: str = ""
    ) -> PublicTikTokChannelListResponse:
        clean_id = validate_session_id(session_id)
        user_key = build_tiktok_user_key(client_ip, clean_id, user_id=user_id)
        res = await self.tiktok_service.get_channels(user_id=user_key)
        cfg = await self.repo.get_machine_config(platform="tiktok", client_ip=client_ip, session_id=clean_id, user_id=user_id)
        return PublicTikTokChannelListResponse(
            channels=res.channels,
            total=res.total,
            client_ip=(cfg or {}).get("client_ip") or (client_ip if client_ip != "unknown" else None),
            saved_in_db=bool(res.total > 0 or cfg),
        )

    async def get_tiktok_channel_videos(
        self, session_id: str, channel_id: str, client_ip: str = "unknown", max_count: int = 20, user_id: str = ""
    ) -> TikTokVideoListResponse:
        clean_id = validate_session_id(session_id)
        user_key = build_tiktok_user_key(client_ip, clean_id, user_id=user_id)
        return await self.tiktok_service.get_channel_videos(user_id=user_key, channel_id=channel_id, max_count=max_count)

    async def disconnect_tiktok_channel(
        self, session_id: str, channel_id: str, client_ip: str = "unknown", user_id: str = ""
    ) -> bool:
        clean_id = validate_session_id(session_id)
        user_key = build_tiktok_user_key(client_ip, clean_id, user_id=user_id)
        deleted = await self.tiktok_service.disconnect_channel(user_id=user_key, channel_id=channel_id)
        if deleted:
            remaining = await self.tiktok_service.get_channels(user_id=user_key)
            if remaining.total == 0:
                await self.repo.delete_machine_config(platform="tiktok", client_ip=client_ip, session_id=clean_id, user_id=user_id)
        return deleted
