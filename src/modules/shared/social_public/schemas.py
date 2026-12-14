from typing import List, Optional
from pydantic import BaseModel, Field
from src.modules.creator.facebook.schemas import FacebookPageItem, TokenStatusResponse
from src.modules.creator.tiktok.schemas import TikTokChannelListResponse


class PublicFacebookConnectRequest(BaseModel):
    session_id: str = Field(
        ...,
        min_length=8,
        max_length=64,
        pattern=r"^[a-zA-Z0-9_-]+$",
        description="Mã phiên công khai ẩn danh của trình duyệt",
    )
    user_token: str = Field(
        ...,
        min_length=10,
        description="Meta User hoặc Page Access Token",
    )


class PublicFacebookTokenStatusResponse(TokenStatusResponse):
    client_ip: Optional[str] = None
    saved_in_db: bool = False


class PublicFacebookConnectResponse(BaseModel):
    success: bool
    message: str
    is_long_lived: bool = False
    days_valid: Optional[float] = None
    pages_count: int = 0
    pages: List[FacebookPageItem] = Field(default_factory=list)
    client_ip: Optional[str] = None


class PublicTikTokChannelListResponse(TikTokChannelListResponse):
    client_ip: Optional[str] = None
    saved_in_db: bool = False


class PublicDisconnectResponse(BaseModel):
    status: str
    message: str
