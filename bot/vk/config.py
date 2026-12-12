import os
from dataclasses import dataclass


def _load_env_file(path=".env"):
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    _load_env_file()


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


# Диалог с Ариной. Пустой / «https://vk.com/» открывает ленту, не чат.
VK_MANAGER_DIALOG_URL = "https://vk.ru/im/convo/174719462"
_VK_HOME_URLS = {
    "https://vk.com",
    "http://vk.com",
    "https://vk.ru",
    "http://vk.ru",
}


def resolve_vk_manager_link(raw: str | None) -> str:
    """Кнопка менеджера: диалог Арины, если ссылка пустая или на главную VK."""
    link = (raw or "").strip()
    if not link or link.rstrip("/").lower() in _VK_HOME_URLS:
        return VK_MANAGER_DIALOG_URL
    return link


@dataclass(frozen=True)
class VKSettings:
    enabled: bool
    group_id: int | None
    group_token: str
    api_version: str
    admin_peer_id: int | None
    manager_link: str
    community_link: str
    # Ссылка на платную бронь для друзей («не один»). Пока может быть пустой.
    paid_booking_link: str
    system_images_cache: str

    @property
    def is_configured(self) -> bool:
        return bool(self.group_id and self.group_token)


def load_vk_settings() -> VKSettings:
    return VKSettings(
        enabled=_as_bool(os.getenv("VK_ENABLED"), default=False),
        group_id=_as_int(os.getenv("VK_GROUP_ID")),
        group_token=os.getenv("VK_GROUP_TOKEN", "").strip(),
        # 5.199 стабилен для Long Poll; format_data всё равно пробуем (с fallback).
        api_version=os.getenv("VK_API_VERSION", "5.199").strip() or "5.199",
        admin_peer_id=_as_int(os.getenv("VK_ADMIN_PEER_ID")),
        manager_link=resolve_vk_manager_link(os.getenv("VK_MANAGER_LINK")),
        community_link=os.getenv("VK_COMMUNITY_LINK", "https://vk.com/").strip(),
        paid_booking_link=os.getenv("VK_PAID_BOOKING_LINK", "").strip(),
        system_images_cache=os.getenv(
            "VK_SYSTEM_IMAGES_CACHE",
            "data/storage/vk_system_images.json",
        ).strip(),
    )
