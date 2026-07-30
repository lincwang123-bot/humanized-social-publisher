"""Configuration loading, validation, onboarding and local privacy checks."""

from __future__ import annotations

import importlib.util
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

import yaml

from src.accounts import validate_account_profiles

SUPPORTED_PLATFORMS = ("xhs", "douyin", "channels")
PLATFORM_LABELS = {
    "xhs": "小红书",
    "douyin": "抖音",
    "channels": "视频号",
}
PLATFORM_URLS = {
    "xhs": {
        "home_url": "https://creator.xiaohongshu.com/",
        "publish_url": "https://creator.xiaohongshu.com/publish/publish",
    },
    "douyin": {
        "home_url": "https://creator.douyin.com/",
        "publish_url": "https://creator.douyin.com/creator-micro/content/upload",
    },
    "channels": {
        "home_url": "https://channels.weixin.qq.com/",
        "publish_url": "https://channels.weixin.qq.com/platform/post/create",
    },
}

_ALIAS_RE = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
_SLOT_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def load_config(path: Path) -> Dict[str, Any]:
    path = Path(path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"缺少配置文件: {path}\n请先运行: ./run.sh setup")
    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    if not isinstance(raw, dict):
        raise ValueError("配置文件顶层必须是 YAML object")
    return raw


def validate_config(config: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    accounts = config.get("accounts")
    if not isinstance(accounts, dict) or not accounts:
        errors.append("accounts 至少需要配置一个账号")
        return errors

    for key, raw in accounts.items():
        if not _ALIAS_RE.fullmatch(str(key)):
            errors.append(
                f"账号键 {key!r} 不合法；请使用 2-40 位小写字母、数字、_ 或 -，且以字母开头"
            )
        account = raw or {}
        platform = str(account.get("platform") or "").strip()
        if platform not in SUPPORTED_PLATFORMS:
            errors.append(f"账号 {key}: platform 必须是 {', '.join(SUPPORTED_PLATFORMS)}")
        if not str(account.get("profile_dir") or "").strip():
            errors.append(f"账号 {key}: 缺少 profile_dir")
        if not str(account.get("home_url") or "").startswith("https://"):
            errors.append(f"账号 {key}: home_url 必须是 https URL")
        if not str(account.get("publish_url") or "").startswith("https://"):
            errors.append(f"账号 {key}: publish_url 必须是 https URL")

    try:
        validate_account_profiles(config)
    except ValueError as exc:
        errors.append(str(exc))

    schedules = config.get("schedules") or {}
    slots = schedules.get("default_slots") or []
    if not isinstance(slots, list) or not slots:
        errors.append("schedules.default_slots 至少需要一个 HH:MM 时间")
    else:
        for slot in slots:
            if not _SLOT_RE.fullmatch(str(slot)):
                errors.append(f"无效排期时间: {slot!r}，应为 HH:MM")

    safety = config.get("safety") or {}
    for key in (
        "max_posts_per_account_per_day",
        "max_posts_per_platform_per_day",
        "min_interval_minutes",
    ):
        try:
            if int(safety.get(key, 0)) < 0:
                errors.append(f"safety.{key} 不能为负数")
        except (TypeError, ValueError):
            errors.append(f"safety.{key} 必须是整数")
    return errors


def write_config(path: Path, config: Dict[str, Any]) -> None:
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def ensure_runtime_dirs(root: Path, config: Dict[str, Any]) -> None:
    root = Path(root).resolve()
    paths = config.get("paths") or {}
    for key in ("inbox", "published", "failed", "data"):
        value = str(paths.get(key) or "").strip()
        if not value:
            continue
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = root / path
        path.mkdir(parents=True, exist_ok=True)
    for account in (config.get("accounts") or {}).values():
        value = str((account or {}).get("profile_dir") or "").strip()
        if not value:
            continue
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = root / path
        path.mkdir(parents=True, exist_ok=True)


def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{prompt}{suffix}: ").strip()
    return value or default


def _ask_yes_no(prompt: str, default: bool = True) -> bool:
    marker = "Y/n" if default else "y/N"
    raw = input(f"{prompt} [{marker}]: ").strip().lower()
    if not raw:
        return default
    return raw in {"y", "yes", "是", "好", "true", "1"}


def _parse_platforms(raw: str) -> List[str]:
    aliases = {
        "小红书": "xhs",
        "抖音": "douyin",
        "视频号": "channels",
        "wechat": "channels",
    }
    out: List[str] = []
    for item in re.split(r"[,，\s]+", raw.strip()):
        platform = aliases.get(item, item.lower())
        if platform in SUPPORTED_PLATFORMS and platform not in out:
            out.append(platform)
    return out


def _parse_slots(raw: str) -> List[str]:
    slots = [x for x in re.split(r"[,，\s]+", raw.strip()) if x]
    bad = [x for x in slots if not _SLOT_RE.fullmatch(x)]
    if bad:
        raise ValueError(f"无效时间: {', '.join(bad)}；请使用 HH:MM")
    return slots


def build_interactive_config() -> Dict[str, Any]:
    print("\n首次配置不会复制任何现有浏览器数据。每个账号会创建独立本地档案。\n")
    project_name = _ask("项目名称", "my-social-publisher")
    timezone = _ask("时区", "Asia/Shanghai")
    platforms: List[str] = []
    while not platforms:
        platforms = _parse_platforms(
            _ask("启用平台（逗号分隔：xhs,douyin,channels）", "xhs,douyin,channels")
        )
        if not platforms:
            print("至少选择一个受支持的平台。")

    accounts: Dict[str, Dict[str, Any]] = {}
    for platform in platforms:
        label = PLATFORM_LABELS[platform]
        raw_count = _ask(f"{label}账号数量", "1")
        try:
            count = max(1, min(20, int(raw_count)))
        except ValueError as exc:
            raise ValueError(f"{label}账号数量必须是整数") from exc
        for index in range(1, count + 1):
            default_key = f"{platform}_{'main' if count == 1 else index}"
            key = _ask(f"{label}账号 {index} 的本地别名", default_key)
            if not _ALIAS_RE.fullmatch(key):
                raise ValueError(f"账号别名不合法: {key}")
            if key in accounts:
                raise ValueError(f"账号别名重复: {key}")
            account_label = _ask(f"{label}账号 {index} 的显示名称", f"{label}账号{index}")
            identity_hint = _ask(
                f"{label}账号 {index} 的身份校验文字（创作者页昵称/ID，可暂留空）",
                "",
            )
            accounts[key] = {
                "platform": platform,
                "label": account_label,
                "identity_hint": identity_hint,
                "profile_dir": f"storage/profiles/{key}",
                **PLATFORM_URLS[platform],
            }

    slots: List[str] = []
    while not slots:
        try:
            slots = _parse_slots(_ask("默认发布时间，可填多个", "10:30"))
        except ValueError as exc:
            print(exc)

    library = _ask("现有内容库目录（可留空，支持绝对路径）", "")
    manual = _ask_yes_no("首次发布是否保留人工确认", True)
    max_daily = int(_ask("每个账号每日最多发布数", "2"))
    min_interval = int(_ask("同账号两次发布最小间隔（分钟）", "60"))

    return {
        "version": 1,
        "project": {"name": project_name},
        "browser": {
            "headless": False,
            "slow_mo_ms": 80,
            "viewport": {"width": 1440, "height": 900},
            "locale": "zh-CN",
            "timezone_id": timezone,
            "mode": "profile",
            "channel": None,
            "launch_args": [],
            "navigation_cooldown_sec": 8,
            "max_refreshes_per_session": 2,
        },
        "human": {
            "type_delay_ms": [45, 120],
            "pre_click_ms": [200, 600],
            "step_pause_ms": [400, 1200],
            "after_upload_ms": [1500, 3500],
            "between_jobs_sec": [180, 600],
            "mouse_wander": True,
            "mouse_overshoot": True,
            "read_scroll": True,
            "text_input_mode": "type",
            "typo_rate": 0.0,
            "realism": 0.7,
            "randomness": 0.8,
        },
        "safety": {
            "require_manual_confirm": manual,
            "require_account_identity_match_for_auto": True,
            "manual_confirm_timeout_sec": 600,
            "publish_verification_timeout_sec": 900,
            "max_posts_per_day": max_daily,
            "max_posts_per_account_per_day": max_daily,
            "max_posts_per_platform_per_day": max_daily * max(1, len(accounts)),
            "min_interval_minutes": min_interval,
            "min_interval_between_accounts_minutes": 30,
            "dedupe_window_hours": 72,
            "quiet_hours_start": 0,
            "quiet_hours_end": 7,
        },
        "accounts": accounts,
        "schedules": {"timezone": timezone, "default_slots": slots},
        "ui": {"host": "127.0.0.1", "port": 8766},
        "paths": {
            "inbox": "inbox",
            "published": "outbox/published",
            "failed": "outbox/failed",
            "data": "storage/data",
            "library": library,
        },
        "content_dir": "content",
    }


def doctor(config_path: Path) -> Tuple[bool, List[Tuple[str, str]]]:
    checks: List[Tuple[str, str]] = []
    ok = True

    py_ok = sys.version_info >= (3, 10)
    checks.append(("ok" if py_ok else "error", f"Python {sys.version.split()[0]}（要求 >= 3.10）"))
    ok &= py_ok

    for module in ("yaml", "rich", "fastapi", "uvicorn", "playwright"):
        present = importlib.util.find_spec(module) is not None
        checks.append(("ok" if present else "error", f"依赖 {module}"))
        ok &= present

    try:
        cfg = load_config(config_path)
        errors = validate_config(cfg)
        if errors:
            ok = False
            checks.extend(("error", item) for item in errors)
        else:
            checks.append(("ok", f"配置有效: {Path(config_path).resolve()}"))
        manual = bool((cfg.get("safety") or {}).get("require_manual_confirm", True))
        checks.append(
            (
                "ok" if manual else "warn",
                "首次发布人工确认已开启" if manual else "自动点击最终发布已开启",
            )
        )
    except Exception as exc:
        ok = False
        checks.append(("error", str(exc)))
        cfg = {}

    if importlib.util.find_spec("playwright") is not None:
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                executable = Path(pw.chromium.executable_path)
            browser_ok = executable.exists()
            checks.append(
                (
                    "ok" if browser_ok else "error",
                    f"Chromium {'已安装' if browser_ok else '未安装'}",
                )
            )
            ok &= browser_ok
        except Exception as exc:
            ok = False
            checks.append(("error", f"Playwright 检查失败: {exc}"))

    return ok, checks


_TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".txt",
    ".yaml",
    ".yml",
    ".json",
    ".html",
    ".css",
    ".js",
    ".toml",
    ".sh",
}
_SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "storage",
    "inbox",
    "outbox",
    "logs",
}
_FORBIDDEN_NAMES = {
    "config.yaml",
    "config.local.yaml",
    "cookies",
    "login data",
}
_SECRET_PATTERNS = (
    ("macOS 用户绝对路径", re.compile("/" + r"Users/[^/\s\"']+")),
    ("Linux 用户绝对路径", re.compile("/" + r"home/[^/\s\"']+")),
    ("Windows 用户绝对路径", re.compile(r"[A-Za-z]:\\\\Users\\\\[^\\\\\s\"']+")),
    ("疑似 GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("疑似 API key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("疑似中国大陆手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
)


def sanitize_check(root: Path) -> List[str]:
    root = Path(root).resolve()
    issues: List[str] = []
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if any(part in _SKIP_DIRS for part in rel.parts):
            continue
        if path.is_dir():
            continue
        if path.name.lower() in _FORBIDDEN_NAMES:
            issues.append(f"禁止提交的文件: {rel}")
            continue
        if path.suffix.lower() not in _TEXT_SUFFIXES:
            if path.stat().st_size > 1024 * 1024:
                issues.append(f"未预期的大文件: {rel} ({path.stat().st_size} bytes)")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            issues.append(f"无法按文本检查: {rel}")
            continue
        for label, pattern in _SECRET_PATTERNS:
            if pattern.search(text):
                issues.append(f"{label}: {rel}")
    return sorted(set(issues))


def iter_account_summaries(config: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    for key, raw in (config.get("accounts") or {}).items():
        account = raw or {}
        yield {
            "key": str(key),
            "platform": str(account.get("platform") or ""),
            "label": str(account.get("label") or key),
            "identity_configured": bool(str(account.get("identity_hint") or "").strip()),
        }
