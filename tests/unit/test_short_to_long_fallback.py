"""
Unit & flow tests cho cơ chế tự động chuyển Video Quá Dài sang luồng Video Dài
trên YouTube (Shorts -> Video Thường 16:9) và Facebook (Reels -> Feed Video Dài).
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

BE_DIR = Path(__file__).resolve().parents[2]
if str(BE_DIR) not in sys.path:
    sys.path.insert(0, str(BE_DIR))

from src.core.engines.youtube.youtube_publisher import YouTubePublisher  # noqa: E402
from src.core.utils import video_duration_router as router_mod  # noqa: E402
from src.modules.creator.automation.executor import AutomationExecutor  # noqa: E402
from src.modules.creator.facebook.publish_helper import execute_facebook_publish  # noqa: E402


class ShortToLongFallbackTests(unittest.TestCase):
    def test_router_thresholds_and_tag_cleanup(self) -> None:
        with patch.object(router_mod, "probe_video_duration_sec", return_value=75.0):
            eff_yt, dur_yt, sw_yt = router_mod.resolve_youtube_video_type("dummy.mp4", "shorts")
            self.assertEqual((eff_yt, dur_yt, sw_yt), ("video", 75.0, True))

            eff_fb, dur_fb, sw_fb = router_mod.resolve_facebook_post_type("dummy.mp4", "reel")
            self.assertEqual((eff_fb, dur_fb, sw_fb), ("reel", 75.0, False))

        with patch.object(router_mod, "probe_video_duration_sec", return_value=112.0):
            eff_fb2, dur_fb2, sw_fb2 = router_mod.resolve_facebook_post_type("dummy.mp4", "reel")
            self.assertEqual((eff_fb2, dur_fb2, sw_fb2), ("feed", 112.0, True))

        cleaned = router_mod.strip_shorts_hashtags("Bài đăng 14 #Douyin #Shorts #Viral #shorts")
        self.assertNotIn("#shorts", cleaned.lower())
        self.assertIn("#Douyin", cleaned)
        self.assertIn("#Viral", cleaned)
        self.assertEqual(router_mod.clean_shorts_tags(["Shorts", "Douyin"]), ["Douyin"])

    def test_youtube_upload_switches_to_long_16_9_when_over_60s(self) -> None:
        tmp = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        try:
            tmp.write(b"fake-mp4-data")
            tmp.close()

            captured_bodies = []

            class _FakeResponse:
                def __init__(self, status_code: int, json_data=None, headers=None) -> None:
                    self.status_code = status_code
                    self._json = json_data or {}
                    self.headers = headers or {}
                    self.text = ""

                def json(self):
                    return self._json

            class _FakeClient:
                def __init__(self, *args, **kwargs) -> None:
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return None

                async def post(self, url, headers=None, json=None):
                    captured_bodies.append(json)
                    return _FakeResponse(200, headers={"Location": "https://upload.example/123"})

                async def put(self, url, headers=None, content=None, timeout=None):
                    return _FakeResponse(200, json_data={"id": "yt_long_999"})

            with (
                patch.object(router_mod, "probe_video_duration_sec", return_value=95.0),
                patch("src.core.engines.youtube.youtube_publisher.VideoAspectConverter.ensure_horizontal_16_9", return_value=tmp.name) as h169,
                patch("src.core.engines.youtube.youtube_publisher.VideoAspectConverter.ensure_vertical_9_16") as v916,
                patch("src.core.engines.youtube.youtube_publisher.httpx.AsyncClient", _FakeClient),
            ):
                res = asyncio.run(
                    YouTubePublisher.upload_shorts(
                        access_token="tok",
                        video_path=tmp.name,
                        title="Review xe #Shorts",
                        description="Mô tả chi tiết\n\n#Shorts #Douyin",
                        tags=["Shorts", "Review"],
                        video_type="shorts",
                    )
                )

            h169.assert_called_once()
            v916.assert_not_called()
            self.assertEqual(res["video_type"], "video")
            self.assertTrue(res["switched_to_long"])
            self.assertEqual(res["video_url"], "https://www.youtube.com/watch?v=yt_long_999")
            sent_snippet = captured_bodies[0]["snippet"]
            self.assertNotIn("#shorts", sent_snippet["title"].lower())
            self.assertNotIn("#shorts", sent_snippet["description"].lower())
            self.assertEqual(sent_snippet["tags"], ["Review"])

            # Verify <= 60s video stays Shorts (9:16 + #shorts)
            with (
                patch.object(router_mod, "probe_video_duration_sec", return_value=45.0),
                patch("src.core.engines.youtube.youtube_publisher.VideoAspectConverter.ensure_horizontal_16_9") as h169_s,
                patch("src.core.engines.youtube.youtube_publisher.VideoAspectConverter.ensure_vertical_9_16", return_value=tmp.name) as v916_s,
                patch("src.core.engines.youtube.youtube_publisher.httpx.AsyncClient", _FakeClient),
            ):
                res_short = asyncio.run(
                    YouTubePublisher.upload_shorts(
                        access_token="tok",
                        video_path=tmp.name,
                        title="Clip ngắn hay",
                        video_type="shorts",
                    )
                )
            v916_s.assert_called_once()
            h169_s.assert_not_called()
            self.assertEqual(res_short["video_type"], "shorts")
            self.assertFalse(res_short["switched_to_long"])
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def test_facebook_publish_switches_to_feed_on_duration_or_reel_error(self) -> None:
        feed_mock = AsyncMock(
            return_value={
                "success": True,
                "video_id": "fb_feed_1",
                "page_id": "p1",
                "page_name": "Page 1",
                "caption": "cap",
                "post_url": "https://www.facebook.com/fb_feed_1",
            }
        )
        # Case 1: Duration > 90s -> direct switch to Feed
        with (
            patch.object(router_mod, "probe_video_duration_sec", return_value=125.0),
            patch("src.modules.creator.facebook.publish_helper.FacebookFeedPublisher.publish_feed_video", feed_mock),
            patch("src.modules.creator.facebook.publish_helper.FacebookReelsPublisher.publish_reel_from_file") as reel_mock,
        ):
            res = asyncio.run(execute_facebook_publish("a.mp4", "cap", "title", "p1", "tok", "reel"))
            reel_mock.assert_not_called()
            self.assertTrue(res.success)
            self.assertEqual(res.post_type, "feed")
            self.assertTrue(res.switched_to_long)

        # Case 2: <= 90s but Meta /video_reels rejects -> fallback to Feed
        feed_mock.reset_mock()
        with (
            patch.object(router_mod, "probe_video_duration_sec", return_value=55.0),
            patch(
                "src.modules.creator.facebook.publish_helper.FacebookReelsPublisher.publish_reel_from_file",
                AsyncMock(side_effect=RuntimeError("Facebook Reel Finish Error: Video duration unsupported")),
            ),
            patch("src.modules.creator.facebook.publish_helper.FacebookFeedPublisher.publish_feed_video", feed_mock),
        ):
            res2 = asyncio.run(execute_facebook_publish("b.mp4", "cap", "title", "p1", "tok", "reel"))
            feed_mock.assert_awaited_once()
            self.assertTrue(res2.success)
            self.assertEqual(res2.post_type, "feed")
            self.assertTrue(res2.switched_to_long)

    def test_automation_executor_youtube_strips_shorts_before_calling_service(self) -> None:
        mock_yt_instance = MagicMock()
        mock_yt_instance.publish_shorts = AsyncMock(
            return_value=MagicMock(
                success=True,
                video_id="vid_long",
                shorts_url="https://www.youtube.com/shorts/vid_long",
                watch_url="https://www.youtube.com/watch?v=vid_long",
                video_type="video",
                switched_to_long=True,
                error=None,
            )
        )
        with (
            patch.object(router_mod, "probe_video_duration_sec", return_value=82.0),
            patch("src.modules.creator.automation.executor.YouTubeService", return_value=mock_yt_instance),
        ):
            res = asyncio.run(
                AutomationExecutor._publish_to_youtube(
                    user_id="u1",
                    channels=[{"channel_id": "ch1", "channel_title": "Kênh A"}],
                    video_path="long.mp4",
                    title="Bài đăng 15 #Shorts",
                    description="Nội dung #Shorts #Viral",
                    video_type="shorts",
                )
            )
        sent_req = mock_yt_instance.publish_shorts.call_args.kwargs["req"]
        self.assertEqual(sent_req.video_type, "video")
        self.assertNotIn("#shorts", sent_req.title.lower())
        self.assertNotIn("#shorts", sent_req.description.lower())
        self.assertEqual(res[0]["video_type"], "video")
        self.assertTrue(res[0]["switched_to_long"])
