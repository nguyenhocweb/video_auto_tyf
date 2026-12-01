import re
from typing import Dict, Any, Tuple
from src.modules.creator.automation.executor_helpers import ExecutorHelpers


def _sanitize_chinese(text: str) -> str:
    """Loại bỏ ký tự chữ Hán và dấu # rời rạc còn sót trong caption/title."""
    if not text:
        return ""
    if re.search(r"[\u4e00-\u9fff]", text):
        text = re.sub(r"[\u4e00-\u9fff]", "", text).strip()
        text = re.sub(r"#\s+", "", text)
        text = re.sub(r"#$", "", text).strip()
    return text


def get_platform_title_config(campaign: Dict[str, Any], platform: str) -> Dict[str, Any]:
    """
    Lấy cấu hình tiêu đề & hashtags riêng cho từng nền tảng ('facebook' hoặc 'youtube').
    Tự động fallback về cấu hình chung cũ nếu chiến dịch tạo trước khi tách nền tảng.
    """
    is_dual = bool((campaign.get("dual_source") or {}).get("enabled"))
    legacy_mode = campaign.get("title_mode") or ("auto_number" if is_dual else "auto_number")
    legacy_prefix = (campaign.get("custom_title_prefix") or "Bài đăng").strip()
    legacy_hashtags = campaign.get("hashtags") or ""
    legacy_auto_tag = bool(campaign.get("auto_add_title_tag", True))

    cfg_key = "fb_title_config" if platform == "facebook" else "yt_title_config"
    raw_cfg = campaign.get(cfg_key)
    if isinstance(raw_cfg, dict) and raw_cfg:
        return {
            "title_mode": raw_cfg.get("title_mode") or legacy_mode,
            "custom_title_prefix": (raw_cfg.get("custom_title_prefix") or legacy_prefix or "Bài đăng").strip(),
            "hashtags": raw_cfg.get("hashtags") if raw_cfg.get("hashtags") is not None else legacy_hashtags,
            "auto_add_title_tag": bool(
                raw_cfg.get("auto_add_title_tag")
                if raw_cfg.get("auto_add_title_tag") is not None
                else legacy_auto_tag
            ),
        }

    return {
        "title_mode": legacy_mode,
        "custom_title_prefix": legacy_prefix or "Bài đăng",
        "hashtags": legacy_hashtags,
        "auto_add_title_tag": legacy_auto_tag,
    }


def build_platform_post_text(
    campaign: Dict[str, Any],
    platform: str,
    translated_title: str,
    post_number: int,
) -> Tuple[str, str, str]:
    """
    Sinh (base_title, caption_body_with_tags, short_title_with_tags) riêng cho Facebook hoặc YouTube.
    - auto_number: Đánh số thứ tự theo tiền tố (VD: 'Bài đăng 1', 'Tập 2'...).
    - original_title: Dịch tiêu đề video Douyin theo đề tài (tự fallback về đánh số nếu video gốc không có tiêu đề).
    """
    cfg = get_platform_title_config(campaign, platform)
    mode = cfg["title_mode"]
    prefix = cfg["custom_title_prefix"] or "Bài đăng"

    if mode == "auto_number" or not translated_title:
        base_title = f"{prefix} {post_number}"
        use_auto_tag = False
    else:
        base_title = translated_title
        use_auto_tag = bool(cfg["auto_add_title_tag"])

    tags_str = ExecutorHelpers.generate_hashtags(
        title=translated_title if use_auto_tag else "",
        config_hashtags=cfg["hashtags"],
        auto_add_title_tag=use_auto_tag,
    )

    caption_tpl = campaign.get("caption_template", "{title}")
    caption_body = caption_tpl.replace("{title}", base_title).strip()
    full_caption = f"{caption_body}\n\n{tags_str}".strip() if tags_str else caption_body
    full_caption = _sanitize_chinese(full_caption)
    base_title = _sanitize_chinese(base_title)

    combined = f"{base_title} {tags_str}".strip() if tags_str else base_title
    combined = _sanitize_chinese(combined)
    short_title = combined if len(combined) <= 100 else f"{combined[:97].strip()}..."

    return base_title, full_caption, short_title
