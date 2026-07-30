"""账号配置解析：平台与登录档案分离，并保持旧版单账号配置兼容。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

LEGACY_PLATFORM_KEYS = {"xhs", "douyin", "channels"}
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _platform_for(key: str, account: Dict[str, Any]) -> str:
    platform = str(account.get("platform") or "").strip()
    if platform:
        return platform
    if key in LEGACY_PLATFORM_KEYS:
        return key
    return ""


def validate_account_profiles(config: Dict[str, Any], platform: Optional[str] = None) -> None:
    """禁止同一平台的多个账号复用同一个持久化浏览器档案。"""
    seen: Dict[Path, str] = {}
    for key, raw in (config.get("accounts") or {}).items():
        account = raw or {}
        account_platform = _platform_for(str(key), account)
        if not account_platform:
            continue
        if platform and account_platform != platform:
            continue

        value = str(account.get("profile_dir") or "").strip()
        if not value:
            continue
        profile = Path(value).expanduser()
        if not profile.is_absolute():
            profile = PROJECT_ROOT / profile
        profile = profile.resolve()

        previous = seen.get(profile)
        if previous:
            raise ValueError(
                f"账号 {previous} 与 {key} 共用了同一个浏览器档案: "
                f"{profile}。请为每个账号配置独立 profile_dir"
            )
        seen[profile] = str(key)


def list_accounts(config: Dict[str, Any], platform: Optional[str] = None) -> List[Dict[str, Any]]:
    """返回适合 CLI/API/UI 展示的账号信息，不暴露 profile 路径。"""
    out: List[Dict[str, Any]] = []
    for key, raw in (config.get("accounts") or {}).items():
        account = raw or {}
        account_platform = _platform_for(str(key), account)
        if not account_platform:
            continue
        if platform and account_platform != platform:
            continue
        out.append(
            {
                "key": str(key),
                "platform": account_platform,
                "label": str(account.get("label") or key),
                "identity_configured": bool(str(account.get("identity_hint") or "").strip()),
            }
        )
    return out


def resolve_account(
    config: Dict[str, Any],
    platform: str,
    requested_key: Optional[str] = None,
) -> Dict[str, Any]:
    """解析一个具体账号。

    同一平台出现多个账号时必须显式选择，避免把内容误发到错误账号。
    """
    accounts = config.get("accounts") or {}
    platform = str(platform or "").strip()
    requested_key = str(requested_key or "").strip() or None
    validate_account_profiles(config, platform=platform)

    if requested_key:
        if requested_key not in accounts:
            raise ValueError(f"账号不存在: {requested_key}")
        raw = dict(accounts[requested_key] or {})
        account_platform = _platform_for(requested_key, raw)
        if account_platform != platform:
            raise ValueError(f"账号 {requested_key} 不属于平台 {platform}")
        raw.update(
            {
                "key": requested_key,
                "platform": account_platform,
                "label": str(raw.get("label") or requested_key),
            }
        )
        return raw

    matches = []
    for key, raw in accounts.items():
        account = dict(raw or {})
        if _platform_for(str(key), account) == platform:
            matches.append((str(key), account))

    if not matches:
        raise ValueError(f"平台 {platform} 没有配置账号")
    if len(matches) > 1:
        labels = "、".join(str(raw.get("label") or key) for key, raw in matches)
        raise ValueError(f"平台 {platform} 有多个账号，请选择具体账号：{labels}")

    key, raw = matches[0]
    raw.update(
        {
            "key": key,
            "platform": platform,
            "label": str(raw.get("label") or key),
        }
    )
    return raw
