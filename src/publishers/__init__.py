from .channels import publish_channels
from .douyin import publish_douyin
from .xhs import publish_xhs

SUPPORTED_PLATFORMS = ("xhs", "douyin", "channels")

PLATFORM_LABELS = {
    "xhs": "小红书",
    "douyin": "抖音",
    "channels": "视频号",
}

__all__ = [
    "publish_xhs",
    "publish_douyin",
    "publish_channels",
    "SUPPORTED_PLATFORMS",
    "PLATFORM_LABELS",
]
