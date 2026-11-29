import os
import uuid
import asyncio
import logging
from pathlib import Path
from typing import Dict, Any, Optional, Tuple

from src.core.config import settings
from src.modules.creator.automation.executor_helpers import ExecutorHelpers
from src.modules.shared.cloudinary.service import FastCloudinaryService

logger = logging.getLogger("hook_media_helper")


class HookMediaHelper:
    """Helper quản lý tải, cache cục bộ và đồng bộ Cloudinary cho các clip Hook & nhạc BGM ghép nối."""

    @staticmethod
    async def ensure_hook_local_file(hook_doc: Dict[str, Any]) -> Optional[str]:
        """Đảm bảo file Hook tồn tại trên đĩa hiện tại (tự tải từ Cloudinary về cache nếu chạy trên VPS/máy khác)."""
        hook_path = str(hook_doc.get("hook_path") or "").strip()
        if hook_path and os.path.exists(hook_path) and os.path.getsize(hook_path) > 1024:
            return hook_path

        temp_hooks_dir = settings.TEMP_DIR / "hook_pool"
        temp_hooks_dir.mkdir(parents=True, exist_ok=True)

        if hook_path:
            alt_name = Path(hook_path.replace("\\", "/")).name
            if alt_name:
                cand = temp_hooks_dir / alt_name
                if cand.exists() and cand.stat().st_size > 1024:
                    return str(cand)

        cloud_url = str(hook_doc.get("cloudinary_url") or "").strip()
        if cloud_url.startswith(("http://", "https://")):
            campaign_id = str(hook_doc.get("campaign_id") or "camp")
            item_id = str(hook_doc.get("item_id") or uuid.uuid4().hex[:6])
            cache_path = temp_hooks_dir / f"hook_{campaign_id}_{item_id}.mp4"
            try:
                await asyncio.to_thread(ExecutorHelpers.download_stream_to_file, cloud_url, str(cache_path))
                if cache_path.exists() and cache_path.stat().st_size > 1024:
                    logger.info(f"Đã tải Hook [{item_id}] từ Cloudinary về cache: {cache_path.name}")
                    return str(cache_path)
            except Exception as ex:
                logger.warning(f"Lỗi tải Hook [{item_id}] từ Cloudinary ({cloud_url}): {ex}")

        return None

    @staticmethod
    async def upload_hook_to_cloud(file_path: Path, filename: str, item_id: str) -> Tuple[Optional[str], Optional[str]]:
        """Đẩy clip Hook đã cắt lên Cloudinary CDN để đồng bộ giữa Local và VPS."""
        try:
            c_res = await FastCloudinaryService.upload_large_file(
                file_path=str(file_path),
                filename=filename,
                folder="video_ai/hook_pool",
                resource_type="video",
            )
            if c_res and c_res.get("secure_url"):
                return str(c_res["secure_url"]), c_res.get("public_id")
        except Exception as c_err:
            logger.warning(f"Không thể đẩy Hook {item_id} lên Cloudinary, tạm giữ bản local: {c_err}")
        return None, None

    @staticmethod
    async def resolve_bgm_for_stitch(
        campaign: Dict[str, Any], user_id: str, est_total_dur: float
    ) -> Optional[str]:
        """Random 1 bài BGM từ danh sách user chọn (ưu tiên >= est_total_dur) và tải về cache cục bộ."""
        try:
            from src.modules.creator.bgm.service import BgmService
            bgm_service = BgmService()
            raw_bgm_ids = campaign.get("selected_bgm_ids")
            selected_ids = [str(i) for i in raw_bgm_ids] if isinstance(raw_bgm_ids, list) else []
            chosen, resolved_fp = await bgm_service.pick_and_resolve_random_bgm(
                user_id=user_id,
                candidate_ids=selected_ids if selected_ids else None,
                min_duration=est_total_dur,
            )
            if chosen and resolved_fp:
                logger.info(
                    f"Đã random BGM '{chosen.get('title')}' "
                    f"({chosen.get('duration')}s vs video ghép ~{est_total_dur:.1f}s)!"
                )
                return resolved_fp
            logger.warning("Không tìm thấy bài BGM khả dụng cho video ghép Dual Source!")
        except Exception as ex:
            logger.warning(f"Không thể random bài BGM cho video ghép: {ex}")
        return None
