"""Helper xuất bản Facebook Reels kèm tự động fallback sang Feed Video Dài khi quá thời lượng."""
from __future__ import annotations

import logging
from typing import Optional

from src.core.engines.facebook.facebook_feed_publisher import FacebookFeedPublisher
from src.core.engines.facebook.facebook_reels_publisher import FacebookReelsPublisher
from src.core.utils.video_duration_router import (
    FACEBOOK_REELS_MAX_SEC,
    is_facebook_reel_fallback_error,
    resolve_facebook_post_type,
)
from src.modules.creator.facebook.schemas import PublishReelResponse

logger = logging.getLogger("facebook_publish_helper")


async def execute_facebook_publish(
    resolved_path: str,
    caption: str,
    title: str,
    page_id: Optional[str],
    token: Optional[str],
    requested_post_type: str = "reel",
) -> PublishReelResponse:
    """
    Đăng video lên Facebook Fanpage:
    - Nếu chọn 'reel' nhưng thời lượng > 90s (hoặc Meta API từ chối reel do độ dài/định dạng),
      tự động chuyển sang FacebookFeedPublisher.publish_feed_video thay vì bỏ/xóa video.
    """
    effective_type, dur_sec, switched = resolve_facebook_post_type(resolved_path, requested_post_type)
    if switched:
        logger.warning(
            f"Video dài {dur_sec:.1f}s > {FACEBOOK_REELS_MAX_SEC:.0f}s (quá dài cho Facebook Reels) "
            "-> Tự động chuyển sang đăng Bài viết Video Dài (Feed)!"
        )

    if effective_type == "feed":
        result = await FacebookFeedPublisher.publish_feed_video(
            video_path=resolved_path,
            caption=caption,
            title=title,
            page_id=page_id,
            access_token=token,
        )
        msg = (
            f"Video dài {dur_sec:.0f}s vượt giới hạn Reels (>90s), đã tự động chuyển sang đăng Bài viết Video Dài trên Fanpage!"
            if switched
            else "Đã đăng thành công Bài viết video lên Fanpage!"
        )
        return PublishReelResponse(
            success=result.get("success", False),
            video_id=result.get("video_id", ""),
            page_id=result.get("page_id", ""),
            page_name=result.get("page_name", ""),
            caption=result.get("caption", ""),
            reel_url=result.get("post_url", ""),
            post_type="feed",
            switched_to_long=switched,
            message=msg,
        )

    try:
        result = await FacebookReelsPublisher.publish_reel_from_file(
            video_path=resolved_path,
            caption=caption,
            page_id=page_id,
            access_token=token,
        )
        return PublishReelResponse(
            success=result.get("success", False),
            video_id=result.get("video_id", ""),
            page_id=result.get("page_id", ""),
            page_name=result.get("page_name", ""),
            caption=result.get("caption", ""),
            reel_url=result.get("reel_url", ""),
            post_type="reel",
            switched_to_long=False,
            message="Đã đăng thành công Thước phim (Reel) lên Facebook!",
        )
    except Exception as reel_err:
        if not is_facebook_reel_fallback_error(reel_err):
            raise
        logger.warning(
            f"Meta Reels API từ chối video ({reel_err}) -> Tự động chuyển sang đăng Video Dài (Feed Post)!"
        )
        feed_res = await FacebookFeedPublisher.publish_feed_video(
            video_path=resolved_path,
            caption=caption,
            title=title,
            page_id=page_id,
            access_token=token,
        )
        return PublishReelResponse(
            success=feed_res.get("success", False),
            video_id=feed_res.get("video_id", ""),
            page_id=feed_res.get("page_id", ""),
            page_name=feed_res.get("page_name", ""),
            caption=feed_res.get("caption", ""),
            reel_url=feed_res.get("post_url", ""),
            post_type="feed",
            switched_to_long=True,
            message="Facebook Reels không hỗ trợ định dạng/độ dài này -> Đã tự động chuyển sang đăng Bài viết Video Dài!",
        )
