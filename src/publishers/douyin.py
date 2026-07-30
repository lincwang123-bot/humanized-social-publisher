"""抖音：模拟在创作者中心上传视频并填写文案。

默认安全模式：上传+填文案后等你手动点发布。
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from playwright.sync_api import Locator, Page

from src.accounts import resolve_account
from src.browser import BrowserSession
from src.human import Human

PUBLISH_VERIFICATION_MARKERS = (
    "接收短信验证码",
    "请输入验证码",
    "获取验证码",
    "选择其他验证方式",
    "身份验证",
)
PUBLISH_SUCCESS_STATES = ("已发布", "审核中", "定时发布中")
MANAGE_URL = "https://creator.douyin.com/creator-micro/content/manage"


def _body_text(page: Page, limit: int = 30000) -> str:
    try:
        return page.inner_text("body")[:limit]
    except Exception:
        return ""


def _needs_publish_verification(body_text: str) -> bool:
    return any(marker in body_text for marker in PUBLISH_VERIFICATION_MARKERS)


def _is_verified_manage_context(context: str) -> bool:
    return any(state in context for state in PUBLISH_SUCCESS_STATES)


def _find_verified_post_on_manage(
    page: Page,
    *,
    title: str,
    body_hint: str = "",
    reload: bool = False,
    session: Optional[BrowserSession] = None,
) -> Optional[str]:
    if "creator-micro/content/manage" not in page.url:
        page.goto(MANAGE_URL, wait_until="domcontentloaded", timeout=90000)
    page.wait_for_timeout(3000)
    if reload:
        if session is None:
            raise RuntimeError("刷新作品管理页必须通过 BrowserSession 限流")
        session.refresh(reason="verify_douyin_manage")
        page.wait_for_timeout(2500)
    body = _body_text(page)
    start = body.find(title)
    if start < 0:
        return None
    context = body[start : start + 1200]
    hint = re.sub(r"\s+", "", body_hint)[:16]
    compact_context = re.sub(r"\s+", "", context)
    if hint and hint not in compact_context:
        return None
    return context if _is_verified_manage_context(context) else None


def _resume_matching_draft(
    page: Page,
    human: Human,
    session: BrowserSession,
    *,
    title: str,
    body_hint: str,
) -> bool:
    """只续接与当前发布包完全匹配的未发布草稿，避免重复上传或串稿。"""
    resume_buttons = page.get_by_role("button", name="继续编辑", exact=True)
    visible = None
    for index in range(resume_buttons.count()):
        candidate = resume_buttons.nth(index)
        try:
            if candidate.is_visible() and candidate.is_enabled():
                visible = candidate
                break
        except Exception:
            continue
    if visible is None:
        return False

    human.click(visible)
    human.pause("nav")

    title_box = _first_visible(
        page,
        [
            'input[placeholder*="填写作品标题"]',
            'input[placeholder*="作品标题"]',
        ],
        timeout=20000,
    )
    if title_box is None:
        session.screenshot("dy_draft_resume_no_title")
        raise RuntimeError("已进入未发布草稿，但没有找到作品标题，已停止")

    actual_title = (title_box.input_value() or "").strip()
    compact_hint = re.sub(r"\s+", "", body_hint)[:16]
    page_body = re.sub(r"\s+", "", _body_text(page))
    if actual_title != title or (compact_hint and compact_hint not in page_body):
        session.screenshot("dy_draft_resume_mismatch")
        raise RuntimeError(
            "检测到未发布草稿，但标题或正文与当前发布包不一致；为避免覆盖其他草稿，已停止"
        )

    session.screenshot("dy_draft_resumed_matched")
    print("✅ 已续接与当前发布包匹配的未发布草稿，跳过重复上传", flush=True)
    return True


def _wait_for_publish_verification(
    page: Page,
    session: BrowserSession,
    *,
    title: str,
    body_hint: str,
    timeout_sec: int,
) -> Dict[str, Any]:
    """等待短信/身份验证完成，并在作品管理中确认作品真实存在。"""
    detection_deadline = time.time() + 12
    verification_deadline = time.time() + timeout_sec
    saw_verification = False

    while time.time() < verification_deadline:
        body = _body_text(page)
        needs_verification = _needs_publish_verification(body)
        if needs_verification:
            if not saw_verification:
                saw_verification = True
                session.screenshot("dy_publish_verification_required")
                print(
                    "ACTION_REQUIRED: 抖音要求短信/身份验证。"
                    "请在保持打开的浏览器窗口中完成验证；程序会继续等待。",
                    flush=True,
                )
            page.wait_for_timeout(1500)
            continue
        if saw_verification:
            print("✅ 抖音身份验证窗口已关闭，开始核验作品管理", flush=True)
            break
        if time.time() >= detection_deadline:
            break
        page.wait_for_timeout(1000)
    else:
        session.screenshot("dy_publish_verification_timeout")
        raise RuntimeError("等待抖音短信/身份验证超时，作品未确认发布")

    page.wait_for_timeout(5000)
    context = _find_verified_post_on_manage(
        page,
        title=title,
        body_hint=body_hint,
        reload=False,
        session=session,
    )
    if context:
        session.screenshot("dy_publish_platform_verified")
        return {
            "verification_required": saw_verification,
            "manage_context": context[:600],
        }

    session.screenshot("dy_publish_not_found_on_manage")
    raise RuntimeError("已点击发布，但作品管理未找到目标作品，不能标记成功")


def _select_cover_paths(images: List[str]) -> Optional[Dict[str, Path]]:
    """从发布包图片中识别抖音竖封面与 4:3 横封面。"""
    if not images:
        return None
    paths = [Path(value) for value in images]
    vertical = next(
        (
            path
            for path in paths
            if any(token in path.name.lower() for token in ("vertical", "竖封面"))
        ),
        None,
    )
    horizontal = next(
        (
            path
            for path in paths
            if any(token in path.name.lower() for token in ("horizontal", "横封面"))
        ),
        None,
    )
    if not vertical or not horizontal:
        raise ValueError("抖音视频发布包包含封面图片时，必须同时提供竖封面与横封面")
    return {
        "vertical_cover": vertical,
        "horizontal_cover": horizontal,
    }


def _wait_video_ready(page: Page, timeout_sec: int = 1200) -> None:
    end = time.time() + timeout_sec
    while time.time() < end:
        body = _body_text(page)
        if "上传失败" in body:
            raise RuntimeError("视频上传失败")
        uploading = "取消上传" in body or "上传过程中请不要删除" in body
        if "重新上传" in body and not uploading:
            page.wait_for_timeout(1500)
            return
        page.wait_for_timeout(3000)
    raise RuntimeError("视频上传或处理超时")


def _dismiss_preview_tip(page: Page, human: Human) -> None:
    buttons = page.get_by_role("button", name="我知道了", exact=True)
    for index in range(buttons.count()):
        try:
            if buttons.nth(index).is_visible():
                human.click(buttons.nth(index))
                page.wait_for_timeout(200)
                return
        except Exception:
            continue


def _active_cover_input(page: Page) -> Locator:
    inputs = page.locator('input[type="file"][accept*="image"].semi-upload-hidden-input')
    end = time.time() + 15
    while time.time() < end:
        for index in range(inputs.count()):
            candidate = inputs.nth(index)
            try:
                active = candidate.evaluate(
                    """element => {
                      const box = element.closest('.upload-ZOJTUA');
                      return !!(box && box.offsetParent);
                    }"""
                )
                if active:
                    return candidate
            except Exception:
                continue
        page.wait_for_timeout(250)
    raise RuntimeError("封面弹窗里没有可用的上传控件")


def _set_covers(
    page: Page,
    covers: Dict[str, Path],
    human: Human,
) -> None:
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    choices = page.get_by_text("选择封面", exact=True)
    if choices.count() < 2:
        raise RuntimeError(f"封面入口数量异常: {choices.count()}")

    human.click(choices.nth(0).locator("xpath=.."), force=True)
    page.get_by_text("设置竖封面", exact=True).wait_for(state="visible", timeout=10000)
    human.set_input_files(
        _active_cover_input(page),
        [str(covers["vertical_cover"])],
    )

    human.click(page.get_by_role("button", name="设置横封面", exact=True))
    human.set_input_files(
        _active_cover_input(page),
        [str(covers["horizontal_cover"])],
    )

    done = page.get_by_role("button", name="完成", exact=True)
    human.click(done)
    end = time.time() + 120
    while time.time() < end:
        try:
            if not done.count() or not done.is_visible():
                break
            if done.is_enabled(timeout=1000):
                human.click(done, force=True)
        except Exception:
            pass
        page.wait_for_timeout(1000)
    else:
        raise RuntimeError("封面弹窗没有关闭")

    end = time.time() + 120
    while time.time() < end:
        body = _body_text(page)
        if "选择封面" in body:
            raise RuntimeError("封面设置后仍显示缺失")
        if any(marker in body for marker in ("封面检测通过", "封面效果检测通过")):
            return
        if any(marker in body for marker in ("封面诊断失败", "封面检测失败")):
            raise RuntimeError("平台封面检测失败")
        page.wait_for_timeout(1200)
    raise RuntimeError("等待封面检测通过超时")


def _first_visible(page: Page, selectors: List[str], timeout: float = 8000) -> Optional[Locator]:
    deadline = time.time() + timeout / 1000.0
    while time.time() < deadline:
        for sel in selectors:
            loc = page.locator(sel).first
            try:
                if loc.count() and loc.is_visible():
                    return loc
            except Exception:
                continue
        time.sleep(0.25)
    return None


def _maybe_click_text(page: Page, human: Human, texts: List[str]) -> bool:
    for t in texts:
        candidates = [
            page.get_by_role("button", name=re.compile(t)),
            page.get_by_text(t, exact=True),
            page.get_by_text(re.compile(t)),
        ]
        for c in candidates:
            try:
                if c.count() and c.first.is_visible():
                    human.click(c.first)
                    return True
            except Exception:
                continue
    return False


def wait_for_login_if_needed(page: Page, human: Human, timeout_sec: int = 300) -> None:
    markers = [
        "扫码登录",
        "验证码登录",
        "短信登录",
        "登录后免费畅享",
        "请登录",
        "抖音登录",
        "手机号登录",
        "发送验证码",
    ]
    logged_in_hints = ["发布视频", "内容管理", "数据中心", "上传视频", "高清发布", "作品管理"]
    end = time.time() + timeout_sec
    while time.time() < end:
        url = page.url
        try:
            body = page.inner_text("body")[:3000]
        except Exception:
            body = ""
        on_login_url = any(x in url.lower() for x in ("login", "passport", "sso"))
        need = on_login_url or any(m in body for m in markers)
        if not need and "creator.douyin.com" in url:
            if any(h in body for h in logged_in_hints) or "upload" in url:
                print("✅ 已检测到登录态", flush=True)
                return
            if "login" not in url.lower() and "登录" not in body[:120]:
                return
        print("⏳ 未登录：请在弹出的「Chrome for Testing」窗口完成抖音扫码/短信登录…", flush=True)
        time.sleep(3)
    print("⚠️ 登录等待超时，继续尝试", flush=True)


def _identity_hints(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(x).strip() for x in value if str(x).strip()]
    return []


def _identity_matches(body_text: str, hints: List[str]) -> bool:
    return bool(hints) and all(hint in body_text for hint in hints)


def _verify_account_identity(
    page: Page,
    *,
    account: Dict[str, Any],
    auto_publish: bool,
    safety: Dict[str, Any],
) -> str:
    hints = _identity_hints(account.get("identity_hint"))
    require_for_auto = bool(safety.get("require_account_identity_match_for_auto", True))
    if not hints:
        if auto_publish and require_for_auto:
            raise RuntimeError(
                f"账号 {account['key']} 未配置 identity_hint，为避免发错号，自动发布已拦截"
            )
        print(
            f"⚠️ 账号 {account['label']} 未配置 identity_hint；本次仅允许人工确认身份",
            flush=True,
        )
        return "manual_unverified"

    body = ""
    for _ in range(5):
        try:
            body = page.inner_text("body")[:20000]
        except Exception:
            body = ""
        if _identity_matches(body, hints):
            print(
                f"✅ 账号身份已核对: {account['label']} ({account['key']})",
                flush=True,
            )
            return "matched"
        page.wait_for_timeout(1000)

    raise RuntimeError(
        f"当前创作者中心身份与账号 {account['label']} 的 identity_hint 不一致，已停止上传"
    )


def publish_douyin(
    config: Dict[str, Any],
    post: Dict[str, Any],
    account_key: Optional[str] = None,
) -> Dict[str, Any]:
    videos = post.get("videos") or []
    if not videos:
        raise ValueError("抖音发布需要视频文件，请放到 media/ 下（mp4/mov）")

    account = resolve_account(config, "douyin", account_key)
    safety = config.get("safety") or {}
    manual = bool(safety.get("require_manual_confirm", True))
    manual_timeout = int(safety.get("manual_confirm_timeout_sec", 600))
    verification_timeout = int(safety.get("publish_verification_timeout_sec", 900))

    result = {
        "platform": "douyin",
        "account_key": account["key"],
        "account_label": account["label"],
        "ok": False,
        "mode": "manual_confirm" if manual else "auto",
    }

    with BrowserSession(account["key"], config) as session:
        # 发布页通常只显示头像，不展示账号昵称。先在创作者中心首页完成
        # 身份核验，再进入上传页，避免把“页面不展示昵称”误判为串号。
        page = session.open(session.home_url)
        human = Human(page, config.get("human") or {})
        human.settle_page()
        wait_for_login_if_needed(page, human)
        try:
            result["identity_check"] = _verify_account_identity(
                page,
                account=account,
                auto_publish=not manual,
                safety=safety,
            )
        except Exception:
            session.screenshot("dy_identity_mismatch")
            raise

        title = post.get("title") or ""
        body_hint = post.get("body") or ""
        existing = _find_verified_post_on_manage(
            page,
            title=title,
            body_hint=body_hint,
            reload=False,
            session=session,
        )
        if existing:
            session.screenshot("dy_publish_already_verified")
            result["ok"] = True
            result["note"] = "already_present_on_manage"
            result["manage_context"] = existing[:600]
            print("✅ 作品管理已存在同一目标作品，本次跳过重复上传", flush=True)
            return result

        page.goto(
            session.publish_url,
            wait_until="domcontentloaded",
            timeout=90000,
        )
        human.settle_page()
        if "upload" not in page.url and "publish" not in page.url:
            _maybe_click_text(page, human, ["发布视频", "高清发布", "上传视频", "发布"])
            human.pause("step")
            try:
                page.goto(session.publish_url, wait_until="domcontentloaded", timeout=60000)
            except Exception:
                pass

        resumed_draft = _resume_matching_draft(
            page,
            human,
            session,
            title=title,
            body_hint=body_hint,
        )
        result["draft_resumed"] = resumed_draft

        if not resumed_draft:
            human.pause("read")
            session.screenshot("dy_before_upload")

            file_input = _first_visible(
                page,
                [
                    'input[type="file"]',
                    'input[type="file"][accept*="video"]',
                    'input[type="file"][accept*="*"]',
                ],
                timeout=20000,
            )
            if file_input is None:
                _maybe_click_text(page, human, ["点击上传", "上传", "选择视频"])
                file_input = _first_visible(page, ['input[type="file"]'], timeout=10000)
            if file_input is None:
                session.screenshot("dy_no_file_input")
                raise RuntimeError("找不到抖音上传控件，见 storage/screenshots")

            human.set_input_files(file_input, [videos[0]])
            print(f"✅ 已选择视频: {videos[0]}")
            session.screenshot("dy_after_upload")

            # 等待描述框出现（上传转码中）
            desc = post.get("body") or post.get("title") or ""
            tags = post.get("tags") or []
            if tags:
                desc = (desc + "\n" + " ".join(f"#{t.replace('#', '')}" for t in tags)).strip()

            desc_box = None
            for _ in range(40):  # 最长约 ~40*0.8s
                desc_box = _first_visible(
                    page,
                    [
                        'div[contenteditable="true"]',
                        'textarea[placeholder*="作品描述"]',
                        'textarea[placeholder*="添加作品描述"]',
                        'textarea[placeholder*="描述"]',
                        '[class*="editor"] [contenteditable="true"]',
                        'div.zone-container [contenteditable="true"]',
                    ],
                    timeout=1000,
                )
                if desc_box:
                    break
                time.sleep(0.8)

            if desc_box and desc:
                human.enter_text(desc_box, desc)
                print(f"✅ 已逐字填写描述 ({len(desc)} 字)", flush=True)
            else:
                print(
                    "⚠️ 未找到描述框（视频可能仍在处理），请手动补全文案",
                    flush=True,
                )

            title_box = _first_visible(
                page,
                [
                    'input[placeholder*="填写作品标题"]',
                    'input[placeholder*="作品标题"]',
                ],
                timeout=5000,
            )
            if title_box and title:
                human.enter_text(title_box, title)
                print(f"✅ 已填写作品标题: {title}", flush=True)

        covers = _select_cover_paths(post.get("images") or [])
        if covers:
            _wait_video_ready(page)
            _dismiss_preview_tip(page, human)
            if resumed_draft and "选择封面" not in _body_text(page):
                print("✅ 草稿中的竖封面与横封面已保留", flush=True)
            else:
                _set_covers(page, covers, human)
            result["cover_set"] = True
            print("✅ 抖音竖封面与 4:3 横封面均已设置", flush=True)

        session.screenshot("dy_filled")

        if manual:
            print("\n" + "=" * 50)
            print("🛑 安全模式：视频与文案已尽量填好，请你检查后手动点「发布」")
            print(f"   等待最多 {manual_timeout} 秒")
            print("=" * 50 + "\n")
            try:
                page.wait_for_timeout(manual_timeout * 1000)
            except Exception:
                pass
            result["ok"] = True
            result["note"] = "manual_confirm_wait_finished"
            session.screenshot("dy_end")
            return result

        publish_buttons = page.get_by_role("button", name="发布", exact=True)
        publish_button = None
        for index in range(publish_buttons.count()):
            candidate = publish_buttons.nth(index)
            try:
                if candidate.is_visible() and candidate.is_enabled():
                    publish_button = candidate
                    break
            except Exception:
                continue
        if publish_button is None:
            session.screenshot("dy_no_publish_btn")
            raise RuntimeError("找不到可用的底部精确“发布”按钮")
        human.click(publish_button)
        page.wait_for_timeout(2000)
        session.screenshot("dy_publish_clicked")
        verified = _wait_for_publish_verification(
            page,
            session,
            title=title,
            body_hint=body_hint,
            timeout_sec=verification_timeout,
        )
        result["ok"] = True
        result["note"] = "auto_publish_platform_verified"
        result.update(verified)
        return result
