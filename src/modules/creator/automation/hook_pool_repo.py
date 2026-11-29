import os
import uuid
import logging
from pathlib import Path
from typing import Dict, Any, Optional
from src.core.config import settings
from src.core.database_mongo import get_mongo_db
from src.core.utils.date_utils import get_vn_now, to_vn_iso

logger = logging.getLogger("hook_pool_repo")


class HookPoolMongoRepository:
    """Quản lý kho đệm các đoạn Hook đã cắt của Kênh Nguồn 1 trong MongoDB (hỗ trợ Cloudinary CDN)."""

    def __init__(self):
        self.db = get_mongo_db()
        self.col = self.db["automation_hook_pools"]

    @staticmethod
    def _is_hook_doc_usable(doc: Dict[str, Any]) -> bool:
        """Kiểm tra bản ghi Hook có file tồn tại trên đĩa hiện tại hoặc có link Cloudinary HTTPS."""
        cloud_url = str(doc.get("cloudinary_url") or "").strip()
        if cloud_url.startswith(("http://", "https://")):
            return True

        hook_path = str(doc.get("hook_path") or "").strip()
        if hook_path and os.path.exists(hook_path) and os.path.getsize(hook_path) > 1024:
            return True

        if hook_path:
            alt_name = Path(hook_path.replace("\\", "/")).name
            if alt_name:
                cand = settings.TEMP_DIR / "hook_pool" / alt_name
                if cand.exists() and cand.stat().st_size > 1024:
                    return True
        return False

    async def is_hook_already_saved(self, campaign_id: str, item_id: str, require_usable: bool = False) -> bool:
        """Kiểm tra video Hook này đã từng được cào và lưu kho chưa (tùy chọn yêu cầu còn file dùng được)."""
        doc = await self.col.find_one({
            "campaign_id": campaign_id,
            "item_id": str(item_id),
        })
        if not doc:
            return False
        if require_usable:
            return self._is_hook_doc_usable(doc)
        return True

    async def has_any_usable_hook(self, campaign_id: str) -> bool:
        """Kiểm tra chiến dịch có ít nhất 1 Hook khả dụng (còn file local hoặc có Cloudinary URL)."""
        cursor = self.col.find({
            "campaign_id": campaign_id,
            "status": {"$in": ["available", "used"]},
        }).limit(50)
        async for doc in cursor:
            if self._is_hook_doc_usable(doc):
                return True
        return False

    async def save_hook(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Lưu mới hoặc cập nhật một đoạn Hook đã cắt thành công vào kho đệm."""
        now_str = to_vn_iso(get_vn_now())
        campaign_id = data["campaign_id"]
        item_id = str(data["item_id"])

        existing = await self.col.find_one({"campaign_id": campaign_id, "item_id": item_id})
        if existing:
            update_fields = {
                "hook_path": str(data["hook_path"]),
                "cloudinary_url": data.get("cloudinary_url"),
                "cloudinary_public_id": data.get("cloudinary_public_id"),
                "duration": float(data.get("duration", existing.get("duration", 0.0))),
                "status": "available",
                "updated_at": now_str,
            }
            await self.col.update_one({"_id": existing["_id"]}, {"$set": update_fields})
            existing.update(update_fields)
            logger.info(f"Đã cập nhật lại Hook [{item_id}] trong kho đệm chiến dịch [{campaign_id}]")
            return existing

        doc = {
            "id": data.get("id") or str(uuid.uuid4()),
            "campaign_id": campaign_id,
            "user_id": data.get("user_id", "default_user"),
            "item_id": item_id,
            "video_url": data.get("video_url", ""),
            "title": data.get("title", ""),
            "hook_path": str(data["hook_path"]),
            "cloudinary_url": data.get("cloudinary_url"),
            "cloudinary_public_id": data.get("cloudinary_public_id"),
            "duration": float(data.get("duration", 0.0)),
            "status": "available",  # available | used | missing
            "used_count": 0,
            "used_in_videos": [],
            "created_at": now_str,
            "updated_at": now_str,
        }
        await self.col.insert_one(doc)
        logger.info(f"Đã lưu Hook [{doc['item_id']}] vào kho đệm chiến dịch [{doc['campaign_id']}]")
        return doc

    async def get_available_hook(self, campaign_id: str) -> Optional[Dict[str, Any]]:
        """Lấy một Hook mới nhất đang 'available' có file tồn tại trên đĩa hoặc Cloudinary CDN."""
        cursor = self.col.find({
            "campaign_id": campaign_id,
            "status": "available",
        }).sort("created_at", -1)

        async for doc in cursor:
            if self._is_hook_doc_usable(doc):
                return doc
            await self.col.update_one({"id": doc["id"]}, {"$set": {"status": "missing"}})
        return None

    async def get_fallback_hook(self, campaign_id: str, policy: str = "reuse_oldest") -> Optional[Dict[str, Any]]:
        """Lấy Hook dự phòng khi kho hết Hook mới (ưu tiên Hook có used_count thấp nhất và còn file/cloud)."""
        if policy != "reuse_oldest":
            return None

        cursor = self.col.find({
            "campaign_id": campaign_id,
            "status": "used",
        }).sort([("used_count", 1), ("updated_at", 1)])

        async for doc in cursor:
            if self._is_hook_doc_usable(doc):
                return doc
            await self.col.update_one({"id": doc["id"]}, {"$set": {"status": "missing"}})
        return None

    async def mark_hook_missing(self, hook_id: str) -> None:
        """Đánh dấu Hook bị thiếu file không thể sử dụng."""
        await self.col.update_one(
            {"id": hook_id},
            {"$set": {"status": "missing", "updated_at": to_vn_iso(get_vn_now())}},
        )

    async def mark_hook_used(self, hook_id: str, target_video_item_id: str) -> None:
        """Đánh dấu Hook đã được ghép vào một video thân bài cụ thể."""
        now_str = to_vn_iso(get_vn_now())
        await self.col.update_one(
            {"id": hook_id},
            {
                "$set": {
                    "status": "used",
                    "updated_at": now_str,
                },
                "$inc": {"used_count": 1},
                "$push": {"used_in_videos": str(target_video_item_id)},
            },
        )
        logger.info(f"Hook [{hook_id}] đã được ghép vào video [{target_video_item_id}]")

    async def get_hook_stats(self, campaign_id: str) -> Dict[str, int]:
        """Thống kê số lượng Hook có sẵn và đã dùng trong kho."""
        available = await self.col.count_documents({"campaign_id": campaign_id, "status": "available"})
        used = await self.col.count_documents({"campaign_id": campaign_id, "status": "used"})
        return {"available": available, "used": used, "total": available + used}
