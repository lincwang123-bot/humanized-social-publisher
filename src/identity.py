"""Fail-closed account identity checks for creator pages."""

from __future__ import annotations

import time
from typing import Any, Dict, List

from playwright.sync_api import Page


def identity_hints(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def identity_matches(body_text: str, hints: List[str]) -> bool:
    return bool(hints) and all(hint in body_text for hint in hints)


def verify_creator_identity(
    page: Page,
    *,
    account: Dict[str, Any],
    auto_publish: bool,
    safety: Dict[str, Any],
    attempts: int = 5,
) -> str:
    """Check stable user-provided text on the creator page.

    If hints are configured, a mismatch always stops the task. If no hints are
    configured, automatic final submission is blocked when the safety policy
    requires identity checks.
    """

    hints = identity_hints(account.get("identity_hint"))
    require_for_auto = bool(safety.get("require_account_identity_match_for_auto", True))
    if not hints:
        if auto_publish and require_for_auto:
            raise RuntimeError(f"账号 {account['key']} 未配置 identity_hint，自动发布已拦截")
        return "manual_unverified"

    for _ in range(max(1, attempts)):
        try:
            body = page.inner_text("body")[:30000]
        except Exception:
            body = ""
        if identity_matches(body, hints):
            return "matched"
        time.sleep(0.8)
    raise RuntimeError(
        f"当前创作者页面与账号 {account['label']} 的 identity_hint 不一致，"
        "任务已停止，未进入上传步骤"
    )
