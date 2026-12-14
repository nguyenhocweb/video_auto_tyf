from typing import Any, Dict, List, Optional
from src.core.database_mongo import get_mongo_db
from src.core.utils.date_utils import get_vn_now, to_vn_iso
from src.modules.shared.social_public.ip_helper import build_ip_key


class SocialPublicRepository:
    """Repository lưu trữ cấu hình kết nối Facebook/TikTok kèm tài khoản & IP máy trong MongoDB."""

    def __init__(self) -> None:
        self.db = get_mongo_db()
        self.fb_col = self.db["public_facebook_connections"]
        self.config_col = self.db["public_channel_configs"]

    async def upsert_facebook_session(
        self,
        session_id: str,
        client_ip: str,
        user_agent: str,
        forwarded_for: str,
        user_token: str,
        pages: List[Dict[str, Any]],
        is_long_lived: bool = False,
        days_valid: Optional[float] = None,
        user_id: str = "",
    ) -> Dict[str, Any]:
        """Lưu token, danh sách Fanpage, user_id và IP máy cấu hình vào MongoDB."""
        now = to_vn_iso(get_vn_now())
        ip_key = build_ip_key(client_ip)
        lookup = {"user_id": user_id} if user_id else ({"ip_key": ip_key} if ip_key else {"session_id": session_id})

        doc: Dict[str, Any] = {
            "user_id": user_id,
            "ip_key": ip_key or f"session:{session_id}",
            "client_ip": client_ip,
            "forwarded_for": forwarded_for,
            "user_agent": user_agent,
            "session_id": session_id,
            "user_token": user_token,
            "pages": pages,
            "is_long_lived": is_long_lived,
            "days_valid": days_valid,
            "updated_at": now,
        }
        existing = await self.fb_col.find_one(lookup)
        if not existing and not user_id and ip_key:
            existing = await self.fb_col.find_one({"session_id": session_id})

        if existing:
            match_q = (
                {"user_id": existing.get("user_id")}
                if existing.get("user_id")
                else ({"ip_key": existing.get("ip_key")} if existing.get("ip_key") else {"session_id": session_id})
            )
            await self.fb_col.update_one(match_q, {"$set": doc})
            merged = dict(existing)
            merged.update(doc)
            return merged

        insert_doc = {**doc, "created_at": now}
        await self.fb_col.insert_one(insert_doc)
        return insert_doc

    async def get_facebook_session(
        self, session_id: str, client_ip: str = "unknown", user_id: str = ""
    ) -> Optional[Dict[str, Any]]:
        """Tìm cấu hình Facebook theo tài khoản đăng nhập (user_id), IP máy hoặc session_id."""
        if user_id:
            doc = await self.fb_col.find_one({"user_id": user_id})
            if doc:
                return dict(doc)
            return None
        ip_key = build_ip_key(client_ip)
        if ip_key:
            doc = await self.fb_col.find_one({"ip_key": ip_key})
            if doc:
                return dict(doc)
        doc = await self.fb_col.find_one({"session_id": session_id})
        return dict(doc) if doc else None

    async def update_facebook_pages(
        self,
        session_id: str,
        client_ip: str,
        pages: List[Dict[str, Any]],
        user_id: str = "",
    ) -> None:
        """Cập nhật danh sách Fanpage đã đồng bộ."""
        ip_key = build_ip_key(client_ip)
        query = {"user_id": user_id} if user_id else ({"ip_key": ip_key} if ip_key else {"session_id": session_id})
        await self.fb_col.update_one(
            query,
            {"$set": {"pages": pages, "client_ip": client_ip, "updated_at": to_vn_iso(get_vn_now())}},
        )

    async def delete_facebook_session(
        self, session_id: str, client_ip: str = "unknown", user_id: str = ""
    ) -> bool:
        """Ngắt kết nối và xóa cấu hình Facebook của tài khoản / IP máy khỏi MongoDB."""
        deleted = False
        if user_id:
            if await self.fb_col.find_one({"user_id": user_id}):
                await self.fb_col.delete_many({"user_id": user_id})
                deleted = True
            await self.delete_machine_config(platform="facebook", client_ip=client_ip, session_id=session_id, user_id=user_id)
            return deleted

        ip_key = build_ip_key(client_ip)
        if ip_key and await self.fb_col.find_one({"ip_key": ip_key}):
            await self.fb_col.delete_many({"ip_key": ip_key})
            deleted = True
        if await self.fb_col.find_one({"session_id": session_id}):
            await self.fb_col.delete_many({"session_id": session_id})
            deleted = True
        await self.delete_machine_config(platform="facebook", client_ip=client_ip, session_id=session_id)
        return deleted

    async def upsert_machine_config(
        self,
        platform: str,
        client_ip: str,
        user_agent: str,
        forwarded_for: str,
        session_id: str,
        user_key: str,
        config_data: Dict[str, Any],
        user_id: str = "",
    ) -> Dict[str, Any]:
        """Lưu hồ sơ IP máy, user_id và cấu hình nền tảng lên collection public_channel_configs."""
        now = to_vn_iso(get_vn_now())
        ip_key = build_ip_key(client_ip) or f"session:{session_id}"
        query = {"platform": platform, "user_id": user_id} if user_id else {"platform": platform, "ip_key": ip_key}

        doc: Dict[str, Any] = {
            "platform": platform,
            "user_id": user_id,
            "ip_key": ip_key,
            "client_ip": client_ip,
            "forwarded_for": forwarded_for,
            "user_agent": user_agent,
            "session_id": session_id,
            "user_key": user_key,
            "config": config_data,
            "updated_at": now,
        }
        existing = await self.config_col.find_one(query)
        if existing:
            await self.config_col.update_one(query, {"$set": doc})
            merged = dict(existing)
            merged.update(doc)
            return merged

        insert_doc = {**doc, "created_at": now}
        await self.config_col.insert_one(insert_doc)
        return insert_doc

    async def get_machine_config(
        self, platform: str, client_ip: str, session_id: str = "", user_id: str = ""
    ) -> Optional[Dict[str, Any]]:
        """Tra cứu bản ghi cấu hình theo platform, user_id hoặc IP máy."""
        if user_id:
            doc = await self.config_col.find_one({"platform": platform, "user_id": user_id})
            return dict(doc) if doc else None
        ip_key = build_ip_key(client_ip)
        if ip_key:
            doc = await self.config_col.find_one({"platform": platform, "ip_key": ip_key})
            if doc:
                return dict(doc)
        if session_id:
            doc = await self.config_col.find_one({"platform": platform, "session_id": session_id})
            return dict(doc) if doc else None
        return None

    async def delete_machine_config(
        self, platform: str, client_ip: str, session_id: str = "", user_id: str = ""
    ) -> None:
        """Xóa bản ghi cấu hình khỏi public_channel_configs."""
        if user_id:
            await self.config_col.delete_many({"platform": platform, "user_id": user_id})
            return
        ip_key = build_ip_key(client_ip)
        if ip_key:
            await self.config_col.delete_many({"platform": platform, "ip_key": ip_key})
        if session_id:
            await self.config_col.delete_many({"platform": platform, "session_id": session_id})
