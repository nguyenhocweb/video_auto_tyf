import time
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List
import httpx
from fastapi import HTTPException

from src.core.config import settings
from src.core.engines.facebook.facebook_token_helper import FacebookTokenHelper
from src.modules.creator.facebook.schemas import FacebookPageItem, TokenStatusResponse


def sanitize_public_pages(raw_pages: List[Dict[str, Any]]) -> List[FacebookPageItem]:
    """Loại bỏ page access_token khỏi payload trả về trình duyệt công khai."""
    items: List[FacebookPageItem] = []
    for p in raw_pages:
        items.append(
            FacebookPageItem(
                id=str(p.get("id", "")),
                name=str(p.get("name", "Fanpage")),
                category=p.get("category") or "Trang cộng đồng",
                picture_url=p.get("picture_url") or "",
                fan_count=int(p.get("fan_count") or 0),
                followers_count=int(p.get("followers_count") or 0),
                access_token="",
            )
        )
    return items


async def fetch_pages_for_user_token(token: str) -> List[Dict[str, Any]]:
    """Truy vấn Meta Graph API bằng đúng token người dùng cung cấp, không fallback sang .env."""
    clean_token = token.strip()
    base = FacebookTokenHelper.GRAPH_API_BASE
    pages: List[Dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=20.0) as client:
        acc_res = await client.get(
            f"{base}/me/accounts",
            params={
                "fields": "id,name,category,picture{url},fan_count,followers_count,access_token",
                "access_token": clean_token,
            },
        )
        if acc_res.status_code == 200:
            for item in acc_res.json().get("data", []):
                pages.append(
                    {
                        "id": str(item.get("id", "")),
                        "name": item.get("name", "Fanpage"),
                        "category": item.get("category") or "Trang",
                        "picture_url": item.get("picture", {}).get("data", {}).get("url", ""),
                        "fan_count": int(item.get("fan_count") or 0),
                        "followers_count": int(item.get("followers_count") or 0),
                        "access_token": item.get("access_token") or clean_token,
                    }
                )
            if pages:
                return pages
        elif acc_res.status_code in (400, 401):
            err_msg = acc_res.json().get("error", {}).get("message", "")
            if err_msg and "nonexisting field (accounts)" not in err_msg.lower():
                raise HTTPException(status_code=400, detail=f"Token Meta không hợp lệ: {err_msg}")

        me_res = await client.get(
            f"{base}/me",
            params={
                "fields": "id,name,category,picture{url},fan_count,followers_count",
                "access_token": clean_token,
            },
        )
        if me_res.status_code == 200:
            item = me_res.json()
            if item.get("category") is not None or item.get("fan_count") is not None:
                pages.append(
                    {
                        "id": str(item.get("id", "")),
                        "name": item.get("name", "Fanpage"),
                        "category": item.get("category") or "Trang",
                        "picture_url": item.get("picture", {}).get("data", {}).get("url", ""),
                        "fan_count": int(item.get("fan_count") or 0),
                        "followers_count": int(item.get("followers_count") or 0),
                        "access_token": clean_token,
                    }
                )
    return pages


async def inspect_token_safe(token: str) -> Dict[str, Any]:
    """Kiểm tra token qua debug_token và fallback sang /me nếu chưa cấu hình app secret."""
    info = await FacebookTokenHelper.inspect_token(token=token)
    if info.get("is_valid"):
        return info
    if not getattr(settings, "FB_APP_SECRET", "").strip():
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                res = await client.get(
                    f"{FacebookTokenHelper.GRAPH_API_BASE}/me",
                    params={"fields": "id,name", "access_token": token},
                )
                if res.status_code == 200:
                    return {"is_valid": True, "expires_at": None, "scopes": []}
        except Exception:
            pass
    return info


def build_token_status_response(doc: Dict[str, Any], info: Dict[str, Any]) -> TokenStatusResponse:
    """Định dạng trạng thái Meta Access Token thân thiện cho giao diện kết nối."""
    is_valid = bool(info.get("is_valid"))
    expires_at = info.get("expires_at")
    expires_in_days = None
    expires_at_formatted = "Chưa xác định"
    token_type_label = "Token Đang Hoạt Động"

    if is_valid:
        if expires_at == 0:
            token_type_label = "Token Vĩnh Viễn"
            expires_at_formatted = "Vĩnh viễn (Không giới hạn)"
            expires_in_days = 9999.0
        elif isinstance(expires_at, int) and expires_at > 0:
            diff_sec = expires_at - int(time.time())
            if diff_sec > 0:
                expires_in_days = round(diff_sec / 86400.0, 1)
                dt = datetime.fromtimestamp(expires_at, tz=timezone(timedelta(hours=7)))
                token_type_label = "Token Dài Hạn (60 ngày)" if expires_in_days >= 30 else "Token Tạm Thời"
                expires_at_formatted = f"Còn {expires_in_days} ngày (Hết: {dt.strftime('%d/%m/%Y %H:%M')})"
            else:
                is_valid = False
                token_type_label = "Đã hết hạn"
                expires_at_formatted = "Đã hết hạn"
        elif doc.get("is_long_lived"):
            token_type_label = "Token Dài Hạn (60 ngày)"
            expires_at_formatted = f"Hiệu lực ~{doc.get('days_valid') or 60} ngày"
    else:
        token_type_label = "Token hết hạn"
        expires_at_formatted = "Token đã hết hạn hoặc bị thu hồi"

    return TokenStatusResponse(
        is_valid=is_valid,
        has_token=True,
        error=info.get("error"),
        expires_at=expires_at,
        scopes=info.get("scopes", []),
        expires_in_days=expires_in_days,
        expires_at_formatted=expires_at_formatted,
        token_type_label=token_type_label,
        data_access_expires_at=info.get("data_access_expires_at"),
    )
