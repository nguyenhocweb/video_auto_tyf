import uuid
import asyncio
import logging
from typing import Dict, Any, Optional

from src.core.config import settings
from src.core.utils.date_utils import get_vn_now
from src.core.engines.stitch.video_stitcher import VideoStitcher
from src.core.engines.douyin.extractor import DouyinExtractor
from src.modules.creator.automation.hook_pool_repo import HookPoolMongoRepository
from src.modules.creator.automation.hook_media_helper import HookMediaHelper
from src.modules.creator.automation.executor_helpers import ExecutorHelpers

logger = logging.getLogger("dual_source_worker")


class DualSourceWorker:
    """Worker chuyên trách thu hoạch Kênh Hook (Nguồn 1, lưu Cloudinary) và ghép nối vào Kênh Body (Nguồn 2)."""

    def __init__(self, hook_repo: Optional[HookPoolMongoRepository] = None):
        self._hook_repo = hook_repo

    @property
    def hook_repo(self) -> HookPoolMongoRepository:
        if self._hook_repo is None:
            self._hook_repo = HookPoolMongoRepository()
        return self._hook_repo

    async def harvest_hook_channel(self, campaign: Dict[str, Any]) -> int:
        """
        Quét Kênh Hook, cắt đoạn đầu, đẩy lên Cloudinary & nạp vào kho đệm.
        Nếu kho Hook đang trống (0 file khả dụng), tự bỏ giới hạn giờ để nạp mồi ngay 1 Hook mới nhất!
        """
        dual_cfg = campaign.get("dual_source") or {}
        if not dual_cfg.get("enabled"):
            return 0

        hook_channels = dual_cfg.get("hook_channels") or []
        if not hook_channels and dual_cfg.get("hook_channel_url"):
            hook_channels = [{
                "channel_url": dual_cfg["hook_channel_url"],
                "name": dual_cfg.get("hook_channel_name") or "Kênh Hook",
            }]
        if not hook_channels:
            return 0

        campaign_id = str(campaign.get("id") or campaign.get("_id") or "")
        user_id = str(campaign.get("user_id", "default_user"))
        hook_duration = float(dual_cfg.get("hook_duration_sec") or 3.5)
        aspect_ratio = str(dual_cfg.get("aspect_ratio") or "9:16")
        total_harvested = 0

        needs_bootstrap = not await self.hook_repo.has_any_usable_hook(campaign_id)
        if needs_bootstrap:
            logger.info(
                f"[{campaign.get('name')}] Kho Hook khả dụng đang trống (0 clip). "
                "Tạm bỏ qua giới hạn thời gian để nạp ngay clip Hook mới nhất!"
            )

        now_ts = get_vn_now().timestamp()
        max_age_hours = float(campaign.get("max_video_age_hours") if campaign.get("max_video_age_hours") is not None else 24)
        only_today = bool(campaign.get("only_today", True))

        for target_ch in hook_channels:
            ch_url = target_ch.get("channel_url")
            ch_name = target_ch.get("name") or "Kênh Hook"
            if not ch_url:
                continue

            logger.info(f"[{campaign.get('name')}] Đang quét Kênh Hook [{ch_name}]...")
            try:
                from src.modules.creator.automation.executor import AutomationExecutor
                crawled = await AutomationExecutor.crawl_channel_videos(ch_url, limit=6)
            except Exception as ex:
                logger.warning(f"Không thể cào Kênh Hook {ch_name}: {ex}")
                continue
            if not crawled:
                continue

            crawled.sort(key=lambda x: x.get("created_timestamp", 0), reverse=True)
            for v in crawled:
                item_id = str(v.get("item_id", ""))
                if not item_id:
                    continue

                if not needs_bootstrap and max_age_hours > 0:
                    create_ts = int(v.get("created_timestamp") or 0)
                    if create_ts > 0 and (now_ts - create_ts) / 3600.0 > max_age_hours:
                        continue
                    if create_ts <= 0 and only_today and not v.get("is_today", False):
                        continue

                if await self.hook_repo.is_hook_already_saved(campaign_id, item_id, require_usable=needs_bootstrap):
                    continue

                video_url = v.get("video_url") or f"https://www.douyin.com/video/{item_id}"
                stream_url = v.get("clean_stream_url")
                if not stream_url:
                    try:
                        stream_url = (await DouyinExtractor.extract_no_watermark_video(video_url)).get("video_url")
                    except Exception as ex:
                        logger.warning(f"Lỗi extract hook video {item_id}: {ex}")
                        continue
                if not stream_url:
                    continue

                temp_hooks_dir = settings.TEMP_DIR / "hook_pool"
                temp_hooks_dir.mkdir(parents=True, exist_ok=True)
                raw_tmp = temp_hooks_dir / f"raw_hook_{item_id}_{uuid.uuid4().hex[:6]}.mp4"
                hook_filename = f"hook_{campaign_id}_{item_id}.mp4"
                clipped_path = temp_hooks_dir / hook_filename

                try:
                    await asyncio.to_thread(ExecutorHelpers.download_stream_to_file, stream_url, str(raw_tmp))
                    if not raw_tmp.exists() or raw_tmp.stat().st_size == 0:
                        continue

                    await asyncio.to_thread(
                        VideoStitcher.extract_hook_clip,
                        raw_video_path=str(raw_tmp),
                        duration=hook_duration,
                        out_path=str(clipped_path),
                        aspect_ratio=aspect_ratio,
                    )
                    cloud_url, cloud_pid = await HookMediaHelper.upload_hook_to_cloud(clipped_path, hook_filename, item_id)

                    await self.hook_repo.save_hook({
                        "campaign_id": campaign_id,
                        "user_id": user_id,
                        "item_id": item_id,
                        "video_url": video_url,
                        "title": v.get("title") or f"Hook {item_id}",
                        "hook_path": str(clipped_path),
                        "cloudinary_url": cloud_url,
                        "cloudinary_public_id": cloud_pid,
                        "duration": hook_duration,
                    })
                    total_harvested += 1
                    needs_bootstrap = False
                    logger.info(f"Đã nạp Hook [{item_id}] ({hook_duration}s, cloud={'yes' if cloud_url else 'local'}) từ [{ch_name}]!")
                    break
                except Exception as ex:
                    logger.error(f"Lỗi xử lý cắt Hook clip {item_id}: {ex}")
                finally:
                    if raw_tmp.exists():
                        try:
                            raw_tmp.unlink()
                        except Exception:
                            pass

        return total_harvested

    async def prepare_stitched_video(
        self,
        campaign: Dict[str, Any],
        body_video_path: str,
        body_item_id: str,
        bgm_file_path: Optional[str] = None,
    ) -> Optional[str]:
        """Lấy Hook từ kho đệm (tự tải từ Cloudinary nếu cần) và ghép 1-pass vào đầu video thân bài."""
        dual_cfg = campaign.get("dual_source") or {}
        if not dual_cfg.get("enabled"):
            return body_video_path

        campaign_id = str(campaign.get("id") or campaign.get("_id") or "")
        user_id = str(campaign.get("user_id", "default_user"))
        skip_sec = float(dual_cfg.get("body_skip_start_sec") or 3.0)
        audio_mode = str(dual_cfg.get("audio_mode") or "sequential")
        fallback_policy = str(dual_cfg.get("fallback_policy") or "reuse_oldest")
        trans_sec = float(dual_cfg.get("transition_duration_sec") or 1.2)
        bgm_vol = float(campaign.get("bgm_volume") or 0.95)

        hook_doc = await self.hook_repo.get_available_hook(campaign_id)
        if not hook_doc:
            logger.warning(f"[{campaign.get('name')}] Hết Hook mới, kích hoạt fallback: {fallback_policy}...")
            hook_doc = await self.hook_repo.get_fallback_hook(campaign_id, policy=fallback_policy)

        if not hook_doc:
            if fallback_policy == "bypass":
                logger.info("Fallback='bypass': Tiến hành đăng video thân bài gốc.")
                return body_video_path
            logger.warning(f"Chính sách '{fallback_policy}': Không có Hook hợp lệ. Tạm hoãn video {body_item_id}.")
            return None

        hook_path = await HookMediaHelper.ensure_hook_local_file(hook_doc)
        if not hook_path:
            await self.hook_repo.mark_hook_missing(str(hook_doc.get("id") or ""))
            return body_video_path if fallback_policy == "bypass" else None

        out_dir = settings.TEMP_DIR / "stitched_videos"
        out_dir.mkdir(parents=True, exist_ok=True)
        stitched_out = str(out_dir / f"stitched_{campaign_id}_{body_item_id}_{uuid.uuid4().hex[:6]}.mp4")

        hook_dur = VideoStitcher.get_media_duration(hook_path)
        body_dur = VideoStitcher.get_media_duration(str(body_video_path))
        safe_skip = min(skip_sec, max(0.0, body_dur - 2.0)) if body_dur > 0 else skip_sec
        est_total_dur = max(3.0, hook_dur + max(0.0, body_dur - safe_skip) - trans_sec)

        if audio_mode == "bgm_override" and not bgm_file_path:
            bgm_file_path = await HookMediaHelper.resolve_bgm_for_stitch(campaign, user_id, est_total_dur)

        try:
            logger.info(
                f"Ghép 1-pass: Hook [{hook_doc.get('item_id')}] ({hook_dur:.1f}s) + "
                f"Body [{body_item_id}] (skip {safe_skip:.1f}s) | Audio={audio_mode} | Trans={trans_sec}s"
            )
            stitched_file = await asyncio.to_thread(
                VideoStitcher.stitch_hook_and_body,
                hook_path=hook_path,
                body_path=str(body_video_path),
                body_skip_sec=safe_skip,
                out_path=stitched_out,
                audio_mode=audio_mode,
                bgm_path=bgm_file_path,
                bgm_volume=bgm_vol,
                aspect_ratio=str(dual_cfg.get("aspect_ratio") or "9:16"),
                transition_duration=trans_sec,
            )
            await self.hook_repo.mark_hook_used(str(hook_doc.get("id") or ""), body_item_id)
            return stitched_file
        except Exception as ex:
            logger.error(f"Lỗi ghép nối video {body_item_id}: {ex}", exc_info=True)
            return body_video_path if fallback_policy == "bypass" else None
