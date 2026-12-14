import asyncio
import logging
import os
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from src.core.config import settings
from src.core.engines.dubbing.video_mixer import DubbingVideoMixer
from src.core.engines.video.paper_meme_compositor import PaperMemeCompositor
from src.modules.creator.bgm.service import BgmService

logger = logging.getLogger(__name__)


class ReupTransformer:
    """Xử lý biến đổi video (lách pHash, mix BGM bản quyền sạch, và ghép khung nền giấy meme)."""

    @classmethod
    async def _resolve_bgm_for_campaign(
        cls,
        local_video_path: str,
        campaign: Dict[str, Any],
        item_id: str,
    ) -> Tuple[Optional[str], float, float]:
        """Chọn BGM theo cấu hình chiến dịch hoặc giữ nguyên âm thanh gốc."""
        bgm_vol = float(campaign.get("bgm_volume") or 0.95)
        keep_orig_audio = bool(campaign.get("keep_original_audio", False))
        if keep_orig_audio:
            logger.info(
                f"Chiến dịch được thiết lập [Giữ nguyên âm thanh gốc], bảo toàn 100% tiếng & nhạc gốc cho video {item_id}"
            )
            return None, bgm_vol, 1.0

        video_dur = await asyncio.to_thread(DubbingVideoMixer.get_media_duration, local_video_path)
        selected_ids = campaign.get("selected_bgm_ids") or []
        bgm_service = BgmService()
        chosen_track, resolved_bgm = await bgm_service.pick_and_resolve_random_bgm(
            user_id=campaign.get("user_id"),
            candidate_ids=selected_ids if len(selected_ids) > 0 else None,
            min_duration=video_dur,
        )
        if chosen_track and resolved_bgm:
            logger.info(
                f"Đã chọn BGM '{chosen_track.get('title')}' "
                f"(thời lượng {chosen_track.get('duration')}s vs video {video_dur:.1f}s) cho video {item_id}"
            )
            return resolved_bgm, bgm_vol, 0.15

        logger.warning(f"Không có bài BGM khả dụng cho video {item_id}, render biến đổi visual không kèm BGM mới.")
        return None, bgm_vol, 0.15

    @classmethod
    async def transform_for_automation(
        cls,
        local_video_path: str,
        campaign: Dict[str, Any],
        item_id: str,
    ) -> str:
        """Biến đổi Re-up Mô hình 2 không chặn event loop (Zoom 1.04x + Mix BGM sạch)."""
        try:
            temp_dir = settings.TEMP_DIR / "automation_reup"
            temp_dir.mkdir(parents=True, exist_ok=True)
            output_path = str(temp_dir / f"reup_{item_id}_{uuid.uuid4().hex[:6]}.mp4")

            bgm_file_path, bgm_vol, orig_audio_vol = await cls._resolve_bgm_for_campaign(
                local_video_path, campaign, item_id
            )
            return await asyncio.to_thread(
                DubbingVideoMixer.transform_reup_video,
                video_path=local_video_path,
                output_path=output_path,
                bgm_path=bgm_file_path,
                bgm_volume=bgm_vol,
                orig_audio_volume=orig_audio_vol,
                zoom_factor=1.04,
            )
        except Exception as e:
            logger.error(f"Lỗi khi biến đổi Re-up Mô hình 2 cho video {item_id}: {e}", exc_info=True)
            return local_video_path

    @classmethod
    async def apply_paper_template_for_automation(
        cls,
        local_video_path: str,
        campaign: Dict[str, Any],
        item_id: str,
        mix_bgm: bool = True,
    ) -> str:
        """Ghép video vào khung nền giấy meme ('plain' hoặc 'grid') trong 1 pass FFmpeg."""
        paper_cfg = campaign.get("paper_template") or {}
        if not paper_cfg.get("enabled"):
            return local_video_path

        try:
            temp_dir = settings.TEMP_DIR / "automation_paper"
            temp_dir.mkdir(parents=True, exist_ok=True)
            output_path = str(temp_dir / f"paper_{item_id}_{uuid.uuid4().hex[:6]}.mp4")

            if mix_bgm:
                bgm_path, bgm_vol, orig_vol = await cls._resolve_bgm_for_campaign(
                    local_video_path, campaign, item_id
                )
            else:
                bgm_path, bgm_vol, orig_vol = None, 0.95, 1.0

            style = str(paper_cfg.get("style") or "plain")
            aspect_ratio = str(paper_cfg.get("aspect_ratio") or "9:16")
            return await PaperMemeCompositor.compose_video_async(
                video_path=local_video_path,
                output_path=output_path,
                style=style,
                aspect_ratio=aspect_ratio,
                bgm_path=bgm_path,
                bgm_volume=bgm_vol,
                orig_audio_volume=orig_vol,
            )
        except Exception as e:
            logger.error(f"Lỗi ghép khung nền giấy cho video {item_id}: {e}", exc_info=True)
            return local_video_path

    @classmethod
    async def apply_dual_source_stitch_if_enabled(
        cls,
        local_video_path: str,
        campaign: Dict[str, Any],
        item_id: str,
    ) -> Optional[str]:
        """Nếu chiến dịch bật Dual Source Stitching, ghép Hook Nguồn 1 vào Body Nguồn 2 (trả về None nếu không có Hook)."""
        dual_cfg = campaign.get("dual_source") or {}
        if not dual_cfg.get("enabled"):
            return local_video_path

        try:
            from src.modules.creator.automation.dual_source_worker import DualSourceWorker

            worker = DualSourceWorker()
            return await worker.prepare_stitched_video(
                campaign=campaign,
                body_video_path=local_video_path,
                body_item_id=item_id,
            )
        except Exception as ex:
            logger.error(f"Lỗi khi ghép 2 nguồn cho video {item_id}: {ex}")
            if str(dual_cfg.get("fallback_policy") or "reuse_oldest") == "bypass":
                return local_video_path
            return None
