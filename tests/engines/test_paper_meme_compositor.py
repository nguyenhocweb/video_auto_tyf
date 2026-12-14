"""Tests cho PaperMemeCompositor (1-pass FFmpeg overlay) và tích hợp Automation."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient

BE_DIR = Path(__file__).resolve().parents[2]
INTEGRATION_DIR = BE_DIR / "tests" / "integration"
for _p in (str(BE_DIR), str(INTEGRATION_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fake_mongo import FakeMongoDatabase  # noqa: E402
from src.core.engines.video.paper_meme_compositor import PaperMemeCompositor  # noqa: E402
from src.modules.creator.automation import repository as auto_repo_mod  # noqa: E402
from src.modules.creator.automation import router as auto_router_mod  # noqa: E402
from src.modules.creator.automation.executor import AutomationExecutor  # noqa: E402
from src.modules.shared.auth.dependencies import get_current_user  # noqa: E402


def _probe_video(path: Path) -> tuple[int, int, bool]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,width,height",
        "-of",
        "json",
        str(path),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    assert res.returncode == 0, res.stderr.decode("utf-8", errors="ignore")
    streams = json.loads(res.stdout.decode("utf-8")).get("streams", [])
    v_stream = next(s for s in streams if s.get("codec_type") == "video")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    return int(v_stream["width"]), int(v_stream["height"]), has_audio


class TestPaperMemeCompositor(unittest.TestCase):
    def test_list_presets_returns_plain_and_grid(self) -> None:
        presets = PaperMemeCompositor.list_presets()
        styles = [p["style"] for p in presets]
        self.assertEqual(styles, ["plain", "grid"])
        self.assertEqual(presets[0]["variants"]["9:16"]["w"], 642)
        self.assertEqual(presets[1]["variants"]["1:1"]["h"], 874)
        self.assertTrue(str(presets[0]["cloudinary_urls"]["9:16"]).startswith("https://res.cloudinary.com/"))
        self.assertTrue(str(presets[1]["cloudinary_urls"]["9:16"]).startswith("https://res.cloudinary.com/"))

    def test_compose_silent_and_audio_videos_plain_and_grid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            silent_in = tmp_dir / "silent.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=720x1280:rate=30:duration=1.5",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-pix_fmt",
                    "yuv420p",
                    str(silent_in),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
            )

            out_grid_9x16 = tmp_dir / "out_grid_9x16.mp4"
            asyncio.run(
                PaperMemeCompositor.compose_video_async(
                    video_path=str(silent_in),
                    output_path=str(out_grid_9x16),
                    style="grid",
                    aspect_ratio="9:16",
                )
            )
            w, h, has_audio = _probe_video(out_grid_9x16)
            self.assertEqual((w, h), (1080, 1920))
            self.assertTrue(has_audio)

            out_plain_1x1 = tmp_dir / "out_plain_1x1.mp4"
            asyncio.run(
                PaperMemeCompositor.compose_video_async(
                    video_path=str(silent_in),
                    output_path=str(out_plain_1x1),
                    style="plain",
                    aspect_ratio="1:1",
                )
            )
            w2, h2, has_audio2 = _probe_video(out_plain_1x1)
            self.assertEqual((w2, h2), (1080, 1080))
            self.assertTrue(has_audio2)

    def test_automation_api_presets_and_campaign_persistence(self) -> None:
        fake_db = FakeMongoDatabase()
        auto_repo_mod.get_mongo_db = lambda: fake_db

        # Patch find_one_and_update / create_campaign friendly fake_db
        app = FastAPI()
        app.include_router(auto_router_mod.automation_router, prefix="/api/v1/creator")
        app.dependency_overrides[get_current_user] = lambda: {"id": "u_creator_1", "role": "CREATOR"}
        client = TestClient(app)

        r_presets = client.get("/api/v1/creator/automation/paper-templates")
        self.assertEqual(r_presets.status_code, 200)
        self.assertEqual([p["style"] for p in r_presets.json()["presets"]], ["plain", "grid"])

        r_create = client.post(
            "/api/v1/creator/automation/campaigns",
            json={
                "name": "Daily Meme Grid Campaign",
                "source_channels": [{"channel_url": "https://www.douyin.com/user/MS4wLjAB123", "name": "Douyin 1"}],
                "target_pages": [{"page_id": "pg_1", "page_name": "Page 1"}],
                "processing_mode": "download_only",
                "paper_template": {"enabled": True, "style": "grid", "aspect_ratio": "9:16"},
            },
        )
        self.assertEqual(r_create.status_code, 200)
        body = r_create.json()
        self.assertEqual(body["paper_template"], {"enabled": True, "style": "grid", "aspect_ratio": "9:16"})

        # Test PUT update persistence onto existing campaign ObjectId in MongoDB
        existing_oid = ObjectId()
        fake_db["automation_campaigns"].rows.append({
            "_id": existing_oid,
            "user_id": "u_creator_1",
            "name": "Existing Campaign",
            "source_channels": [{"channel_url": "https://www.douyin.com/user/MS4wLjAB123", "name": "Douyin 1"}],
            "target_pages": [{"page_id": "pg_1", "page_name": "Page 1"}],
            "target_youtube_channels": [],
            "caption_template": "{title}",
            "auto_add_title_tag": True,
            "crawl_interval_minutes": 30,
            "only_today": True,
            "only_new_unprocessed": True,
            "max_videos_per_crawl": 1,
            "processing_mode": "download_only",
            "remove_subtitles": True,
            "is_active": True,
            "status": "idle",
            "total_posted": 0,
            "created_at": "2026-12-12T15:00:00+07:00",
            "updated_at": "2026-12-12T15:00:00+07:00",
        })
        r_upd = client.put(
            f"/api/v1/creator/automation/campaigns/{str(existing_oid)}",
            json={"paper_template": {"enabled": True, "style": "grid", "aspect_ratio": "1:1"}},
        )
        self.assertEqual(r_upd.status_code, 200)
        self.assertEqual(r_upd.json()["paper_template"], {"enabled": True, "style": "grid", "aspect_ratio": "1:1"})

        r_list = client.get("/api/v1/creator/automation/campaigns")
        self.assertEqual(r_list.status_code, 200)
        updated_doc = next(c for c in r_list.json()["campaigns"] if c["id"] == str(existing_oid))
        self.assertEqual(updated_doc["paper_template"], {"enabled": True, "style": "grid", "aspect_ratio": "1:1"})

        # Verify MongoDB sync_presets_to_mongo stores Cloudinary URLs
        asyncio.run(PaperMemeCompositor.sync_presets_to_mongo(fake_db))
        self.assertEqual(len(fake_db["paper_templates"].rows), 2)

    @patch("src.modules.creator.automation.executor.AutomationExecutor._publish_to_youtube", new_callable=AsyncMock)
    @patch("src.modules.creator.automation.executor.AutomationExecutor._publish_to_facebook", new_callable=AsyncMock)
    @patch("src.modules.creator.automation.reup_transformer.ReupTransformer.transform_for_automation", new_callable=AsyncMock)
    @patch("src.modules.creator.automation.reup_transformer.ReupTransformer.apply_paper_template_for_automation", new_callable=AsyncMock)
    @patch("src.modules.creator.automation.executor_helpers.ExecutorHelpers.download_stream_to_file")
    def test_executor_uses_single_pass_paper_compositor_on_download_only(
        self,
        mock_dl: object,
        mock_paper: AsyncMock,
        mock_reup: AsyncMock,
        mock_fb: AsyncMock,
        mock_yt: AsyncMock,
    ) -> None:
        mock_fb.return_value = [{"page_id": "pg_1", "page_name": "P1", "success": True}]
        mock_yt.return_value = []
        mock_paper.return_value = "paper_ready.mp4"

        def _fake_dl(_url: str, dst: str) -> None:
            Path(dst).write_bytes(b"fake_mp4")

        mock_dl.side_effect = _fake_dl

        campaign = {
            "id": "c1",
            "user_id": "u1",
            "name": "Paper Auto",
            "processing_mode": "download_only",
            "target_pages": [{"page_id": "pg_1", "page_name": "P1"}],
            "paper_template": {"enabled": True, "style": "grid", "aspect_ratio": "9:16"},
        }
        video_item = {
            "item_id": "vid_99",
            "title": "Test clip",
            "clean_stream_url": "https://cdn.example.com/v.mp4",
        }
        asyncio.run(AutomationExecutor.process_and_publish_video(campaign, video_item, "Source A", 1))
        mock_reup.assert_not_called()
        mock_paper.assert_awaited_once()
        _, kwargs = mock_paper.call_args
        self.assertTrue(kwargs.get("mix_bgm"))


if __name__ == "__main__":
    unittest.main()
