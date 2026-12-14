from typing import List, Optional
from pydantic import BaseModel, Field


class SourceChannelConfig(BaseModel):
    channel_url: str = Field(..., description="Link trang cá nhân kênh Douyin")
    name: str = Field(..., description="Tên kênh hiển thị")
    original_name: Optional[str] = Field(None, description="Tên gốc tiếng Trung của kênh")
    avatar_url: Optional[str] = Field(None, description="Avatar kênh")


class TargetPageConfig(BaseModel):
    page_id: str = Field(..., description="ID Fanpage Facebook")
    page_name: str = Field(..., description="Tên Fanpage Facebook")
    access_token: Optional[str] = Field(None, description="Page Access Token (nếu có)")


class TargetYouTubeChannelConfig(BaseModel):
    channel_id: str = Field(..., description="ID Kênh YouTube")
    channel_title: str = Field(..., description="Tên Kênh YouTube")
    avatar_url: Optional[str] = Field(None, description="Avatar kênh")


class DualSourceConfig(BaseModel):
    enabled: bool = Field(default=False, description="Bật chế độ ghép 2 nguồn (Hook + Body)")
    hook_channel_url: Optional[str] = Field(None, description="Link kênh nguồn 1 (Kênh Hook)")
    hook_channel_name: Optional[str] = Field(None, description="Tên kênh nguồn 1")
    hook_channels: Optional[List[SourceChannelConfig]] = Field(
        default=[], description="Danh sách các kênh nguồn Hook (Đoạn đầu)"
    )
    hook_duration_sec: float = Field(default=3.5, ge=1.0, le=30.0, description="Số giây lấy từ đầu video nguồn 1")
    body_skip_start_sec: float = Field(default=3.0, ge=0.0, le=60.0, description="Số giây bỏ qua ở đầu video nguồn 2")
    audio_mode: str = Field(default="sequential", description="Chế độ âm thanh: sequential | body_audio | hook_audio | bgm_override")
    aspect_ratio: str = Field(default="9:16", description="Tỷ lệ khung hình: '9:16' (Dọc) hoặc '16:9' (Ngang)")
    transition_duration_sec: float = Field(default=1.2, ge=0.4, le=5.0, description="Thời lượng chuyển cảnh xfade (giây)")
    fallback_policy: str = Field(default="reuse_oldest", description="Chính sách khi hết Hook mới: reuse_oldest | wait | bypass")


class PlatformTitleConfig(BaseModel):
    """Cấu hình tiêu đề & hashtags riêng biệt cho từng nền tảng (Facebook / YouTube)."""
    title_mode: str = Field(default="auto_number", description="'auto_number' hoặc 'original_title'")
    custom_title_prefix: Optional[str] = Field(default="Bài đăng", description="Tiền tố khi đánh số bài đăng")
    hashtags: Optional[str] = Field(default="", description="Hashtags bổ sung riêng cho nền tảng này")
    auto_add_title_tag: bool = Field(default=True, description="Tự động tạo hashtag từ tên video đã dịch")


class PaperTemplateConfig(BaseModel):
    """Cấu hình ghép khung nền giấy meme ('Nobody is perfect') cho video cào tự động."""
    enabled: bool = Field(default=False, description="Bật chế độ ghép video vào khung nền giấy")
    style: str = Field(default="plain", description="Mẫu nền: 'plain' (Giấy trơn) hoặc 'grid' (Giấy kẻ ô sọc dọc & ngang)")
    aspect_ratio: str = Field(default="9:16", description="Tỷ lệ khung xuất: '9:16' (Reels/Shorts) hoặc '1:1' (Vuông Feed)")
