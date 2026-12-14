"""
Tiện ích kiểm tra thời lượng video và tự động chuyển luồng xuất bản:
- Video quá dài so với ngưỡng video ngắn (YouTube Shorts > 60s, Facebook Reels > 90s)
  sẽ tự động chuyển sang đăng ở luồng Video Dài (YouTube Video 16:9 / Facebook Feed Post)
  thay vì bỏ qua, thất bại hay xóa video.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from typing import List, Optional, Tuple

logger = logging.getLogger("video_duration_router")

YOUTUBE_SHORTS_MAX_SEC = 60.0
FACEBOOK_REELS_MAX_SEC = 90.0


def probe_video_duration_sec(video_path: str) -> float:
    """Đọc thời lượng thực tế (giây) của file video bằng ffprobe (stream + format fallback)."""
    if not video_path:
        return 0.0
    try:
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=duration",
            "-of",
            "json",
            video_path,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            fmt_dur = float((data.get("format") or {}).get("duration") or 0.0)
            if fmt_dur > 0:
                return fmt_dur
            for stream in data.get("streams") or []:
                s_dur = float(stream.get("duration") or 0.0)
                if s_dur > 0:
                    return s_dur
    except Exception as ex:
        logger.debug(f"Không thể probe thời lượng video '{video_path}': {ex}")
    return 0.0


def strip_shorts_hashtags(text: str) -> str:
    """Loại bỏ hashtag #shorts / #Shorts khi chuyển video dài sang luồng Video Thường."""
    if not text:
        return ""
    cleaned = re.sub(r"(?i)(?:^|\s)#shorts\b", " ", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
    return "\n".join(line for line in lines if line or len(lines) == 1).strip()


def clean_shorts_tags(tags: Optional[List[str]]) -> List[str]:
    """Lọc bỏ tag 'shorts' khỏi danh sách tags YouTube khi đăng Video Thường."""
    if not tags:
        return ["VideoAI"]
    filtered = [t for t in tags if t and t.strip().lower() != "shorts"]
    return filtered or ["VideoAI"]


def resolve_youtube_video_type(
    video_path: str,
    requested_type: Optional[str],
    max_shorts_sec: float = YOUTUBE_SHORTS_MAX_SEC,
) -> Tuple[str, float, bool]:
    """
    Trả về (effective_video_type, duration_sec, switched_to_long).
    Nếu người dùng chọn 'shorts' nhưng video dài > 60s -> tự động chuyển sang 'video' (16:9).
    """
    req_type = (requested_type or "video").strip().lower()
    dur = probe_video_duration_sec(video_path)
    if req_type == "shorts" and dur > max_shorts_sec:
        return "video", dur, True
    return req_type, dur, False


def resolve_facebook_post_type(
    video_path: str,
    requested_type: Optional[str],
    max_reel_sec: float = FACEBOOK_REELS_MAX_SEC,
) -> Tuple[str, float, bool]:
    """
    Trả về (effective_post_type, duration_sec, switched_to_long).
    Nếu người dùng chọn 'reel' nhưng video dài > 90s -> tự động chuyển sang 'feed' (Video dài).
    """
    req_type = (requested_type or "reel").strip().lower()
    dur = probe_video_duration_sec(video_path)
    if req_type == "reel" and dur > max_reel_sec:
        return "feed", dur, True
    return req_type, dur, False


def is_facebook_reel_fallback_error(err: Exception) -> bool:
    """
    Xác định lỗi Facebook Reels có thể fallback an toàn sang Feed Video dài
    (tránh nuốt lỗi thiếu token / hết hạn token / thiếu file).
    """
    if isinstance(err, (FileNotFoundError, ValueError)):
        return False
    msg = str(err).lower()
    auth_markers = ("oauth", "access token", "session has expired", "code\":190", "code\": 190", "permissions error")
    if any(marker in msg for marker in auth_markers):
        return False
    return True
