"""
Integration tests cho tài khoản SOCIAL_MANAGER (videotest@gmail.com / Matkhauvideo), khóa đăng nhập, và lưu IP máy + cấu hình lên MongoDB.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

BE_DIR = Path(__file__).resolve().parents[2]
TEST_CUR_DIR = Path(__file__).resolve().parent
for _p in (str(BE_DIR), str(TEST_CUR_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fake_mongo import FakeMongoDatabase  # noqa: E402
from src.core import database_mongo  # noqa: E402
from src.modules.creator.tiktok import repository as tiktok_repo_mod  # noqa: E402
from src.modules.creator.tiktok import router as tiktok_router_mod  # noqa: E402
from src.modules.shared.auth import repository as auth_repo_mod  # noqa: E402
from src.modules.shared.auth.router import auth_router  # noqa: E402
from src.modules.shared.social_public import repository as public_repo_mod  # noqa: E402
from src.modules.shared.social_public.router import social_public_router  # noqa: E402
from src.modules.shared.social_public.service import resolve_tiktok_redirect_path  # noqa: E402
from src.modules.shared.voice import repository_mongo as voice_repo_mod  # noqa: E402


def _make_client(fake_db: FakeMongoDatabase) -> TestClient:
    database_mongo.MongoDBManager.get_database = classmethod(lambda cls: fake_db)
    database_mongo.get_mongo_db = lambda: fake_db
    auth_repo_mod.get_mongo_db = lambda: fake_db
    voice_repo_mod.get_mongo_db = lambda: fake_db
    public_repo_mod.get_mongo_db = lambda: fake_db
    tiktok_repo_mod.get_mongo_db = lambda: fake_db

    app = FastAPI()
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(social_public_router, prefix="/api/v1")
    app.include_router(tiktok_router_mod.tiktok_router, prefix="/api/v1/creator")
    return TestClient(app)


class TestSocialManagerAuthAndConnect(unittest.TestCase):
    def setUp(self) -> None:
        self.db = FakeMongoDatabase()
        self.client = _make_client(self.db)
        self.session_id = "pub_reviewer_123456"

    def _login_test_account(self, login_identifier: str = "videotest@gmail.com") -> tuple[str, str]:
        res = self.client.post(
            "/api/v1/auth/login",
            json={"email": login_identifier, "password": "Matkhauvideo"},
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["user"]["email"], "videotest@gmail.com")
        self.assertEqual(body["user"]["role"], "SOCIAL_MANAGER")
        return body["access_token"], body["user"]["id"]

    def test_unauthenticated_social_routes_require_login(self) -> None:
        r1 = self.client.get(
            "/api/v1/public/social/facebook/token-status",
            params={"session_id": self.session_id},
        )
        r2 = self.client.get(
            "/api/v1/public/social/tiktok/channels",
            params={"session_id": self.session_id},
        )
        self.assertEqual(r1.status_code, 401)
        self.assertEqual(r2.status_code, 401)

    def test_login_test_account_case_insensitive_and_legacy_alias(self) -> None:
        token1, uid1 = self._login_test_account("videotest@gmail.com")
        token2, uid2 = self._login_test_account("videotest@Gmail.com")
        token3, uid3 = self._login_test_account("test")
        self.assertTrue(len(token1) > 10)
        self.assertTrue(len(token2) > 10)
        self.assertTrue(len(token3) > 10)
        self.assertEqual(uid1, uid2)
        self.assertEqual(uid1, uid3)

    def test_migrates_legacy_test_account_to_videotest_email(self) -> None:
        self.db["users"].rows.append(
            {
                "_id": "legacy_social_1",
                "email": "test",
                "username": "test@gnstudio.app",
                "password_hash": auth_repo_mod.hash_password("Matkhauvideo"),
                "full_name": "Social Channel Manager (FB & TikTok)",
                "role": "SOCIAL_MANAGER",
                "status": "ACTIVE",
            }
        )
        token, uid = self._login_test_account("videotest@Gmail.com")
        self.assertTrue(len(token) > 10)
        self.assertEqual(uid, "legacy_social_1")

    @patch(
        "src.modules.shared.social_public.service.fetch_pages_for_user_token",
        new_callable=AsyncMock,
    )
    @patch(
        "src.modules.shared.social_public.service.FacebookTokenHelper.exchange_to_long_lived_token",
        new_callable=AsyncMock,
    )
    @patch(
        "src.modules.shared.social_public.service.inspect_token_safe",
        new_callable=AsyncMock,
    )
    def test_authenticated_facebook_connect_persists_user_and_ip(
        self,
        mock_inspect: AsyncMock,
        mock_exchange: AsyncMock,
        mock_fetch_pages: AsyncMock,
    ) -> None:
        token, user_id = self._login_test_account("videotest@gmail.com")
        mock_exchange.return_value = {"access_token": "long_tok_999", "expires_days": 60.0}
        mock_inspect.return_value = {"is_valid": True, "expires_at": 0, "scopes": ["pages_show_list"]}
        mock_fetch_pages.return_value = [
            {
                "id": "pg_101",
                "name": "GN Official Page",
                "category": "Media",
                "picture_url": "https://example.com/p.png",
                "fan_count": 320,
                "followers_count": 510,
                "access_token": "secret_page_tok",
            }
        ]

        headers = {
            "Authorization": f"Bearer {token}",
            "X-Forwarded-For": "203.0.113.45, 10.0.0.1",
            "User-Agent": "ReviewerBrowser/1.0",
        }
        with patch("src.modules.shared.social_public.service.settings.FB_APP_SECRET", "sec_1"):
            connect_res = self.client.post(
                "/api/v1/public/social/facebook/connect",
                json={"session_id": self.session_id, "user_token": "short_user_token_abc"},
                headers=headers,
            )

        self.assertEqual(connect_res.status_code, 200)
        payload = connect_res.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["client_ip"], "203.0.113.45")
        self.assertEqual(payload["pages"][0]["access_token"], "")

        cfg_rows = self.db["public_channel_configs"].rows
        self.assertEqual(len(cfg_rows), 1)
        self.assertEqual(cfg_rows[0]["platform"], "facebook")
        self.assertEqual(cfg_rows[0]["user_id"], user_id)
        self.assertEqual(cfg_rows[0]["client_ip"], "203.0.113.45")

        pages_res = self.client.get(
            "/api/v1/public/social/facebook/pages",
            params={"session_id": "pub_other_tab_999"},
            headers={"Authorization": f"Bearer {token}", "X-Forwarded-For": "203.0.113.45"},
        )
        self.assertEqual(pages_res.status_code, 200)
        self.assertEqual(pages_res.json()[0]["name"], "GN Official Page")

        del_res = self.client.delete(
            "/api/v1/public/social/facebook/session",
            params={"session_id": self.session_id},
            headers={"Authorization": f"Bearer {token}", "X-Forwarded-For": "203.0.113.45"},
        )
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(del_res.json()["status"], "success")
        self.assertEqual(self.db["public_channel_configs"].rows, [])

    def test_authenticated_tiktok_auth_url_and_callback_persists_user_and_ip(self) -> None:
        token, user_id = self._login_test_account("videotest@gmail.com")
        with patch("src.modules.creator.tiktok.service.settings.TIKTOK_CLIENT_KEY", "tk_key_1"):
            res = self.client.get(
                "/api/v1/public/social/tiktok/auth-url",
                params={"session_id": self.session_id, "fe_origin": "https://nguyen-video.vercel.app"},
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Forwarded-For": "203.0.113.88",
                    "User-Agent": "TikTokReviewer/2.0",
                },
            )
        self.assertEqual(res.status_code, 200)
        expected_state_key = f"social_user:{user_id}"
        self.assertIn(f"{expected_state_key}___", res.json()["auth_url"].replace("%3A", ":"))

        with patch.object(
            tiktok_router_mod.service,
            "handle_callback",
            new_callable=AsyncMock,
            return_value={"channel_id": "open_1", "display_name": "Creator Demo", "username": "creatordemo"},
        ) as mock_cb:
            cb_res = self.client.get(
                "/api/v1/creator/tiktok/callback",
                params={
                    "code": "auth_code_1",
                    "state": f"{expected_state_key}___https://nguyen-video.vercel.app___/connect/tiktok",
                },
                headers={"X-Forwarded-For": "203.0.113.88", "User-Agent": "TikTokReviewer/2.0"},
                follow_redirects=False,
            )
            mock_cb.assert_awaited_once_with(code="auth_code_1", user_id=expected_state_key)

        self.assertEqual(cb_res.status_code, 307)
        self.assertEqual(
            cb_res.headers["location"],
            "https://nguyen-video.vercel.app/connect/tiktok?tiktok_connected=true",
        )
        cfg_rows = self.db["public_channel_configs"].rows
        self.assertEqual(len(cfg_rows), 1)
        self.assertEqual(cfg_rows[0]["platform"], "tiktok")
        self.assertEqual(cfg_rows[0]["user_id"], user_id)
        self.assertEqual(cfg_rows[0]["client_ip"], "203.0.113.88")
        self.assertEqual(cfg_rows[0]["config"]["status"], "connected")

    def test_resolve_tiktok_redirect_path_blocks_arbitrary_redirect(self) -> None:
        self.assertEqual(resolve_tiktok_redirect_path("/connect/tiktok"), "/connect/tiktok")
        self.assertEqual(resolve_tiktok_redirect_path("//evil.com"), "/creator/tiktok")
        self.assertEqual(resolve_tiktok_redirect_path("/admin"), "/creator/tiktok")
