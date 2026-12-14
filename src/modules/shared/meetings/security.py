"""
Security helpers cho tính năng Đặt lịch Họp & Phòng họp Trực tuyến:
- Sinh mã phòng (xxx-xxxx-xxx), passcode 6 số, invite/share tokens
- Hash passcode bằng PBKDF2-HMAC-SHA256 kèm salt riêng từng phòng
- Mã hóa đối xứng passcode (XOR-SHA256 + HMAC-SHA256) để Host xem lại
- Phát hành & xác minh JWT room_join_ticket và knock_token
- Rate limiter chống brute-force passcode (5 lần sai / 60 giây)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple

from src.core.config import settings
from src.modules.shared.auth.security import _generate_jwt, _verify_jwt

_CODE_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"


def generate_room_code() -> str:
    """Sinh mã phòng họp dạng Meet (xxx-xxxx-xxx)."""
    seg1 = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(3))
    seg2 = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))
    seg3 = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(3))
    return f"{seg1}-{seg2}-{seg3}"


def generate_passcode(length: int = 6) -> str:
    """Sinh passcode số mặc định 6 chữ số."""
    low = 10 ** (length - 1)
    high = (10 ** length) - 1
    return str(secrets.randbelow(high - low + 1) + low)


def generate_raw_token() -> str:
    """Sinh token URL-safe ngẫu nhiên cho invite hoặc share link."""
    return secrets.token_urlsafe(24)


def hash_token(raw_token: str) -> str:
    """Băm SHA-256 token để lưu DB an toàn."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def hash_passcode(passcode: str, salt: Optional[str] = None) -> Tuple[str, str]:
    """Băm passcode với salt riêng bằng PBKDF2-HMAC-SHA256."""
    actual_salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        passcode.strip().encode("utf-8"),
        actual_salt.encode("utf-8"),
        120_000,
    ).hex()
    return digest, actual_salt


def verify_passcode(passcode: str, salt: str, passcode_hash: str) -> bool:
    """Kiểm tra passcode bằng constant-time comparison."""
    if not passcode or not salt or not passcode_hash:
        return False
    candidate, _ = hash_passcode(passcode, salt=salt)
    return hmac.compare_digest(candidate, passcode_hash)


def _derive_cipher_keys(nonce: bytes) -> Tuple[bytes, bytes]:
    secret = settings.JWT_SECRET.encode("utf-8")
    enc_key = hmac.new(secret, b"meet_enc_v1:" + nonce, hashlib.sha256).digest()
    mac_key = hmac.new(secret, b"meet_mac_v1:" + nonce, hashlib.sha256).digest()
    return enc_key, mac_key


def _xor_keystream(data: bytes, enc_key: bytes, nonce: bytes) -> bytes:
    output = bytearray(len(data))
    offset = 0
    counter = 0
    while offset < len(data):
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        chunk_len = min(len(block), len(data) - offset)
        for i in range(chunk_len):
            output[offset + i] = data[offset + i] ^ block[i]
        offset += chunk_len
        counter += 1
    return bytes(output)


def encrypt_passcode(passcode: str) -> str:
    """Mã hóa authenticated XOR-HMAC để chỉ Host đọc lại passcode gốc."""
    nonce = secrets.token_bytes(16)
    enc_key, mac_key = _derive_cipher_keys(nonce)
    ciphertext = _xor_keystream(passcode.strip().encode("utf-8"), enc_key, nonce)
    tag = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(nonce + ciphertext + tag).decode("ascii")


def decrypt_passcode(cipher_text: str) -> str:
    """Giải mã passcode đã lưu (trả chuỗi rỗng nếu hỏng hoặc sai khóa)."""
    if not cipher_text:
        return ""
    try:
        raw = base64.urlsafe_b64decode(cipher_text.encode("ascii"))
        if len(raw) < 48:
            return ""
        nonce, ciphertext, tag = raw[:16], raw[16:-32], raw[-32:]
        enc_key, mac_key = _derive_cipher_keys(nonce)
        expected_tag = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected_tag):
            return ""
        plain = _xor_keystream(ciphertext, enc_key, nonce)
        return plain.decode("utf-8")
    except Exception:
        return ""


def create_room_join_ticket(
    meeting_id: str,
    room_code: str,
    participant_key: str,
    display_name: str,
    role: str,
    can_share_screen: bool,
    user_id: Optional[str] = None,
    expires_seconds: int = 14400,
) -> str:
    """Phát hành JWT ticket ngắn hạn để kết nối WebSocket phòng họp Live."""
    return _generate_jwt(
        {
            "type": "meeting_room_ticket",
            "meeting_id": meeting_id,
            "room_code": room_code,
            "participant_key": participant_key,
            "display_name": display_name,
            "role": role,
            "can_share_screen": bool(can_share_screen),
            "user_id": user_id,
        },
        expires_seconds=expires_seconds,
    )


def verify_room_join_ticket(token: str) -> Optional[Dict[str, Any]]:
    """Xác thực JWT room_join_ticket."""
    payload = _verify_jwt(token)
    if not payload or payload.get("type") != "meeting_room_ticket":
        return None
    return payload


def create_knock_token(
    knock_id: str,
    meeting_id: str,
    room_code: str,
    guest_name: str,
    user_id: Optional[str] = None,
    expires_seconds: int = 7200,
) -> str:
    """Phát hành JWT cho người dùng/khách đang chờ duyệt tại Waiting Room."""
    return _generate_jwt(
        {
            "type": "meeting_knock",
            "knock_id": knock_id,
            "meeting_id": meeting_id,
            "room_code": room_code,
            "guest_name": guest_name,
            "user_id": user_id,
        },
        expires_seconds=expires_seconds,
    )


def verify_knock_token(token: str) -> Optional[Dict[str, Any]]:
    """Xác thực JWT knock_token cho Waiting Room."""
    payload = _verify_jwt(token)
    if not payload or payload.get("type") != "meeting_knock":
        return None
    return payload


class PasscodeRateLimiter:
    """Giới hạn tối đa 5 lần nhập sai passcode trong 60 giây theo IP + room."""

    def __init__(self, max_attempts: int = 5, window_seconds: int = 60) -> None:
        self._max_attempts = max_attempts
        self._window_seconds = window_seconds
        self._attempts: Dict[str, List[float]] = defaultdict(list)
        self._lock = Lock()

    def _prune(self, key: str, now: float) -> List[float]:
        cutoff = now - self._window_seconds
        recent = [ts for ts in self._attempts.get(key, []) if ts > cutoff]
        if recent:
            self._attempts[key] = recent
        else:
            self._attempts.pop(key, None)
        return recent

    def check_allowed(self, key: str) -> Tuple[bool, int]:
        """Trả về (được_phép, số_giây_chờ_nếu_bị_chặn)."""
        with self._lock:
            now = time.monotonic()
            recent = self._prune(key, now)
            if len(recent) >= self._max_attempts:
                retry_after = max(1, int(recent[0] + self._window_seconds - now))
                return False, retry_after
            return True, 0

    def record_failure(self, key: str) -> None:
        """Ghi nhận một lần nhập sai passcode."""
        with self._lock:
            now = time.monotonic()
            recent = self._prune(key, now)
            recent.append(now)
            self._attempts[key] = recent

    def reset(self, key: str) -> None:
        """Xóa lịch sử thử sai sau khi xác minh thành công."""
        with self._lock:
            self._attempts.pop(key, None)


passcode_rate_limiter = PasscodeRateLimiter(max_attempts=5, window_seconds=60)
