import re
from typing import Optional
from fastapi import Request

_IPV4_WITH_PORT = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){3}):\d+$")
_SAFE_IP_CHARS = re.compile(r"[^a-zA-Z0-9.:_-]")


def normalize_ip(raw_ip: Optional[str]) -> str:
    """Chuẩn hóa địa chỉ IP (xử lý IPv6 loopback, ::ffff:, cổng đính kèm)."""
    val = (raw_ip or "").strip()
    if not val:
        return "unknown"

    if val.lower().startswith("::ffff:"):
        val = val[7:]

    m = _IPV4_WITH_PORT.match(val)
    if m:
        val = m.group(1)

    if val in ("::1", "0:0:0:0:0:0:0:1"):
        val = "127.0.0.1"

    cleaned = _SAFE_IP_CHARS.sub("", val)[:64]
    return cleaned or "unknown"


def extract_forwarded_chain(request: Optional[Request]) -> str:
    """Lấy chuỗi header proxy chuyển tiếp phục vụ ghi nhận thiết bị cấu hình."""
    if not request:
        return ""
    return (request.headers.get("x-forwarded-for") or "").strip()[:255]


def extract_client_ip(request: Optional[Request]) -> str:
    """Trích xuất IP máy khách thực tế từ reverse proxy (ngrok/Vercel/nginx) hoặc socket."""
    if not request:
        return "unknown"

    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        return normalize_ip(cf_ip)

    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        first_ip = xff.split(",")[0].strip()
        if first_ip:
            return normalize_ip(first_ip)

    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip:
        return normalize_ip(real_ip)

    if request.client and request.client.host:
        return normalize_ip(request.client.host)

    return "unknown"


def extract_user_agent(request: Optional[Request]) -> str:
    """Lấy thông tin trình duyệt / thiết bị thực hiện cấu hình."""
    if not request:
        return ""
    return (request.headers.get("user-agent") or "").strip()[:300]


def build_ip_key(client_ip: str) -> str:
    """Tạo khóa định danh theo IP máy để tra cứu cấu hình nhất quán trong MongoDB."""
    clean = normalize_ip(client_ip)
    return f"ip:{clean}" if clean != "unknown" else ""


def build_tiktok_user_key(client_ip: str, session_id: str, user_id: str = "") -> str:
    """Tạo user_id cô lập theo tài khoản đăng nhập (hoặc IP máy) cho TikTok Studio riêng biệt."""
    if user_id:
        safe_uid = re.sub(r"[^a-zA-Z0-9_-]", "_", str(user_id).strip())
        return f"social_user:{safe_uid}"
    clean = normalize_ip(client_ip)
    if clean != "unknown":
        slug = re.sub(r"[^a-zA-Z0-9_-]", "_", clean)
        return f"public_ip:{slug}"
    return f"public:{session_id}"
