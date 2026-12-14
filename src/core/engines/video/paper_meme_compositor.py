import asyncio
import json
import logging
import os
import subprocess
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.core.config import settings

logger = logging.getLogger("paper_meme_compositor")

ASSETS_DIR = (
    Path(__file__).resolve().parents[2]
    / "assets"
    / "templates"
    / "nobody_is_perfect_paper"
)
SPEC_PATH = ASSETS_DIR / "spec.json"

STYLE_LABELS: Dict[str, Dict[str, str]] = {
    "plain": {
        "name": "Giấy Trơn Tự Nhiên",
        "description": "Nền giấy mỹ thuật màu kem trơn, thớ giấy tự nhiên như ảnh mẫu.",
    },
    "grid": {
        "name": "Giấy Kẻ Ô (Sọc Dọc & Ngang)",
        "description": "Nền giấy vở ô vuông kẻ sọc dọc và ngang đều nét, dễ xoay vòng tránh trùng khung.",
    },
}


class PaperMemeCompositor:
    """Engine 1-pass ghép video vào khung nền giấy meme ('Nobody is perfect')."""

    _render_semaphore: Optional[asyncio.Semaphore] = None
    _cached_spec: Optional[Dict[str, Any]] = None

    @classmethod
    def _get_semaphore(cls) -> asyncio.Semaphore:
        if cls._render_semaphore is None:
            cls._render_semaphore = asyncio.Semaphore(2)
        return cls._render_semaphore

    @classmethod
    def load_spec(cls) -> Dict[str, Any]:
        if cls._cached_spec is None:
            if not SPEC_PATH.exists():
                raise FileNotFoundError(f"Không tìm thấy spec mẫu giấy tại: {SPEC_PATH}")
            cls._cached_spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
        return cls._cached_spec

    @classmethod
    def _ensure_template_file(cls, variant_key: str, variant: Dict[str, Any]) -> str:
        """Ưu tiên file cục bộ; nếu thiếu sẽ tự tải từ Cloudinary CDN và cache lại."""
        template_path = ASSETS_DIR / variant["file"]
        if template_path.exists():
            return str(template_path)

        cloud_url = variant.get("cloudinary_url")
        if cloud_url:
            cache_dir = settings.TEMP_DIR / "paper_templates_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            cached = cache_dir / f"{variant_key}_{variant['file']}"
            if not cached.exists() or cached.stat().st_size == 0:
                logger.info(f"Đang tải mẫu nền giấy '{variant_key}' từ Cloudinary CDN: {cloud_url}")
                req = urllib.request.Request(cloud_url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=30) as resp, open(cached, "wb") as out:
                    out.write(resp.read())
            return str(cached)

        raise FileNotFoundError(f"Thiếu file ảnh nền và không có Cloudinary URL: {template_path}")

    @classmethod
    def resolve_variant(cls, style: str = "plain", aspect_ratio: str = "9:16") -> Dict[str, Any]:
        spec = cls.load_spec()
        clean_style = "grid" if str(style).strip().lower() == "grid" else "plain"
        clean_ratio = "1x1" if str(aspect_ratio).strip() in ("1:1", "1x1") else "9x16"
        variant_key = f"grid_{clean_ratio}" if clean_style == "grid" else clean_ratio

        variant = spec.get("variants", {}).get(variant_key)
        if not variant:
            raise ValueError(f"Không tìm thấy biến thể mẫu nền giấy '{variant_key}'.")

        template_path = cls._ensure_template_file(variant_key, variant)
        return {
            "variant_key": variant_key,
            "style": clean_style,
            "aspect_ratio": "1:1" if clean_ratio == "1x1" else "9:16",
            "template_path": template_path,
            "cloudinary_url": variant.get("cloudinary_url"),
            "canvas": variant["canvas"],
            "video_slot": variant["video_slot"],
        }

    @classmethod
    def list_presets(cls) -> List[Dict[str, Any]]:
        """Trả về danh sách 2 mẫu nền giấy khả dụng kèm Cloudinary URL và tọa độ vùng ghép video."""
        spec = cls.load_spec()
        variants = spec.get("variants", {})
        presets: List[Dict[str, Any]] = []
        for style_key in ("plain", "grid"):
            meta = STYLE_LABELS[style_key]
            key_9x16 = "grid_9x16" if style_key == "grid" else "9x16"
            key_1x1 = "grid_1x1" if style_key == "grid" else "1x1"
            v_9x16 = variants.get(key_9x16, {})
            v_1x1 = variants.get(key_1x1, {})
            cloud_9x16 = v_9x16.get("cloudinary_url")
            cloud_1x1 = v_1x1.get("cloudinary_url")
            presets.append({
                "style": style_key,
                "name": meta["name"],
                "description": meta["description"],
                "preview_urls": {
                    "9:16": cloud_9x16 or f"/templates/paper-meme/{style_key}_9x16.jpg",
                    "1:1": cloud_1x1 or f"/templates/paper-meme/{style_key}_1x1.jpg",
                },
                "cloudinary_urls": {
                    "9:16": cloud_9x16,
                    "1:1": cloud_1x1,
                },
                "variants": {
                    "9:16": v_9x16.get("video_slot"),
                    "1:1": v_1x1.get("video_slot"),
                },
            })
        return presets

    @classmethod
    async def sync_presets_to_mongo(cls, db: Any) -> None:
        """Đồng bộ metadata & URL Cloudinary của 2 mẫu giấy vào collection MongoDB 'paper_templates'."""
        col = db["paper_templates"]
        for preset in cls.list_presets():
            await col.update_one(
                {"style": preset["style"]},
                {"$set": {**preset, "template_id": "nobody_is_perfect_paper"}},
                upsert=True,
            )

    @staticmethod
    def _has_audio_stream(video_path: str) -> bool:
        try:
            cmd = [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_type", "-of", "default=nw=1:nk=1", video_path,
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)
            return "audio" in res.stdout.decode("utf-8", errors="ignore").lower()
        except Exception:
            return False

    @staticmethod
    def _get_duration(video_path: str) -> float:
        try:
            cmd = [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=nw=1:nk=1", video_path,
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            return max(0.5, float(res.stdout.decode("utf-8", errors="ignore").strip()))
        except Exception:
            return 30.0

    @classmethod
    def compose_video(
        cls,
        video_path: str,
        output_path: str,
        style: str = "plain",
        aspect_ratio: str = "9:16",
        bgm_path: Optional[str] = None,
        bgm_volume: float = 0.95,
        orig_audio_volume: float = 0.15,
        subtle_eq: bool = True,
    ) -> str:
        """Render 1-pass FFmpeg: đặt video vào vùng phải của ảnh nền giấy và xử lý âm thanh."""
        if not os.path.exists(video_path):
            raise FileNotFoundError(f"Không tìm thấy video nguồn: {video_path}")

        variant = cls.resolve_variant(style=style, aspect_ratio=aspect_ratio)
        slot = variant["video_slot"]
        sx, sy, sw, sh = int(slot["x"]), int(slot["y"]), int(slot["w"]), int(slot["h"])

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        has_orig_audio = cls._has_audio_stream(video_path)
        dur = cls._get_duration(video_path)
        fade_start = max(0.5, dur - 2.0)

        eq_filter = ",eq=contrast=1.02:brightness=0.01:saturation=1.02" if subtle_eq else ""
        fc_parts = [
            "[0:v]format=yuv420p[bg]",
            (
                f"[1:v]scale={sw}:{sh}:force_original_aspect_ratio=increase,"
                f"crop={sw}:{sh},setsar=1,fps=30{eq_filter},format=yuv420p[vid]"
            ),
            f"[bg][vid]overlay=x={sx}:y={sy}:shortest=1[vout]",
        ]

        has_valid_bgm = bool(bgm_path and os.path.exists(bgm_path))
        cmd: List[str] = [
            "ffmpeg", "-y",
            "-loop", "1", "-framerate", "30", "-i", variant["template_path"],
            "-i", video_path,
        ]
        if has_valid_bgm and bgm_path:
            cmd.extend(["-i", bgm_path])
            if has_orig_audio and orig_audio_volume > 0.01:
                fc_parts.extend([
                    f"[1:a]aformat=channel_layouts=stereo:sample_rates=44100,volume={orig_audio_volume:.2f}[a_orig]",
                    (
                        f"[2:a]aformat=channel_layouts=stereo:sample_rates=44100,"
                        f"aloop=loop=-1:size=2e+09,atrim=0:{dur:.2f},asetpts=PTS-STARTPTS,"
                        f"volume={bgm_volume:.2f},afade=t=out:st={fade_start:.2f}:d=2[a_bgm]"
                    ),
                    "[a_orig][a_bgm]amix=inputs=2:duration=first:dropout_transition=0[aout]",
                ])
            else:
                fc_parts.append(
                    f"[2:a]aformat=channel_layouts=stereo:sample_rates=44100,"
                    f"aloop=loop=-1:size=2e+09,atrim=0:{dur:.2f},asetpts=PTS-STARTPTS,"
                    f"volume={bgm_volume:.2f},afade=t=out:st={fade_start:.2f}:d=2[aout]"
                )
        elif has_orig_audio:
            fc_parts.append("[1:a]aformat=channel_layouts=stereo:sample_rates=44100[aout]")
        else:
            fc_parts.append(f"anullsrc=channel_layout=stereo:sample_rate=44100:d={dur:.2f}[aout]")

        cmd.extend([
            "-filter_complex", ";".join(fc_parts),
            "-map", "[vout]", "-map", "[aout]",
            "-t", f"{dur:.2f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-c:a", "aac", "-b:a", "192k",
            "-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709",
            "-pix_fmt", "yuv420p", "-map_metadata", "-1", "-movflags", "+faststart",
            output_path,
        ])

        logger.info(f"Render Paper Meme ({variant['variant_key']}) cho video {Path(video_path).name}...")
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
        if proc.returncode != 0:
            err_tail = proc.stderr.decode("utf-8", errors="ignore")[-350:]
            raise RuntimeError(f"FFmpeg PaperMemeCompositor thất bại: {err_tail}")
        return output_path

    @classmethod
    async def compose_video_async(
        cls,
        video_path: str,
        output_path: str,
        style: str = "plain",
        aspect_ratio: str = "9:16",
        bgm_path: Optional[str] = None,
        bgm_volume: float = 0.95,
        orig_audio_volume: float = 0.15,
        subtle_eq: bool = True,
    ) -> str:
        """Render bất đồng bộ không khóa event loop, có giới hạn đồng thời qua Semaphore."""
        async with cls._get_semaphore():
            return await asyncio.to_thread(
                cls.compose_video,
                video_path=video_path,
                output_path=output_path,
                style=style,
                aspect_ratio=aspect_ratio,
                bgm_path=bgm_path,
                bgm_volume=bgm_volume,
                orig_audio_volume=orig_audio_volume,
                subtle_eq=subtle_eq,
            )
