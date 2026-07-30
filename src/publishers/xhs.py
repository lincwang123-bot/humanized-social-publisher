"""小红书：模拟在创作者中心上传图文并填写标题/正文。

说明：
- 创作者后台 DOM 经常改版，选择器用「多候选 + 文本」兜底。
- 默认 safety.require_manual_confirm=true：填完后不自动点最终发布。
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

from playwright.sync_api import Locator, Page

from src.accounts import resolve_account
from src.browser import BrowserSession
from src.human import Human
from src.identity import verify_creator_identity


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
        # 精确/模糊按钮文案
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
    """若出现登录/扫码/短信登录，停住等你登录完成。"""
    markers = [
        "扫码登录",
        "短信登录",
        "手机号登录",
        "发送验证码",
        "登录后更精彩",
        "请登录",
        "登录即同意",
        "加入我们",
        "解锁创作者专属功能",
    ]
    logged_in_hints = ["发布笔记", "内容管理", "数据看板", "上传图文", "作品管理", "首页"]
    end = time.time() + timeout_sec
    while time.time() < end:
        url = page.url
        body = ""
        try:
            body = page.inner_text("body")[:3000]
        except Exception:
            pass
        on_login_url = any(x in url.lower() for x in ("login", "passport", "signin"))
        need_login = on_login_url or any(m in body for m in markers)
        # 已登录：不在登录页，且出现后台文案
        if not need_login and "creator.xiaohongshu.com" in url:
            if any(h in body for h in logged_in_hints) or "/publish" in url:
                print("✅ 已检测到登录态")
                return
            # 发布页可能还在加载
            if "publish" in url and "登录" not in body[:200]:
                return
        print(
            "⏳ 未登录：请在弹出的「Chrome for Testing」窗口完成小红书登录（短信/扫码均可）…",
            flush=True,
        )
        time.sleep(3)
    print("⚠️ 登录等待超时，继续尝试（若未登录后续会失败）", flush=True)


def _first_file_input(
    page: Page, *, want_images: bool, timeout: float = 15000
) -> Optional[Locator]:
    """按图文/视频匹配 file input；隐藏也可。"""
    deadline = time.time() + timeout / 1000.0
    while time.time() < deadline:
        loc = page.locator('input[type="file"]')
        try:
            n = loc.count()
        except Exception:
            n = 0
        for i in range(n):
            el = loc.nth(i)
            try:
                accept = (el.get_attribute("accept") or "").lower()
            except Exception:
                accept = ""
            is_video = any(
                x in accept
                for x in (".mp4", ".mov", "video", ".flv", ".mkv", ".m4v", ".mpeg", ".mpg")
            )
            is_image = any(
                x in accept for x in (".jpg", ".jpeg", ".png", ".webp", ".gif", "image", "heic")
            )
            if want_images:
                # 明确视频 only 的跳过；其余当图文候选
                if is_video and not is_image:
                    continue
                return el
            else:
                if is_image and not is_video:
                    continue
                if is_video or not accept:
                    return el
        time.sleep(0.35)
    return None


def _switch_publish_tab(page: Page, human: Human, want_images: bool) -> None:
    """创作者中心顶部：上传视频 / 上传图文 / 写长文 / 发播客"""
    if want_images:
        targets = ["上传图文", "图文"]
    else:
        targets = ["上传视频", "视频"]
    for t in targets:
        try:
            tab = page.get_by_text(t, exact=True)
            if tab.count() and tab.first.is_visible():
                human.click(tab.first)
                human.pause("step")
                print(f"✅ 已切换到 Tab: {t}", flush=True)
                return
        except Exception:
            continue
    # 兜底：role=tab
    for t in targets:
        try:
            tab = page.get_by_role("tab", name=re.compile(t))
            if tab.count():
                human.click(tab.first)
                human.pause("step")
                return
        except Exception:
            continue
    print("⚠️ 未点到上传 Tab，继续尝试当前页", flush=True)


def publish_xhs(
    config: Dict[str, Any],
    post: Dict[str, Any],
    account_key: Optional[str] = None,
) -> Dict[str, Any]:
    if not post.get("images") and not post.get("videos"):
        raise ValueError("小红书发布至少需要 1 张图或 1 个视频（放在 media/）")

    safety = config.get("safety") or {}
    manual = bool(safety.get("require_manual_confirm", True))
    manual_timeout = int(safety.get("manual_confirm_timeout_sec", 600))
    want_images = bool(post.get("images"))
    account = resolve_account(config, "xhs", account_key)

    result = {
        "platform": "xhs",
        "account_key": account["key"],
        "account_label": account["label"],
        "ok": False,
        "mode": "manual_confirm" if manual else "auto",
    }

    with BrowserSession(account["key"], config) as session:
        page = session.open(session.home_url)
        human = Human(page, config.get("human") or {})
        human.settle_page()
        wait_for_login_if_needed(page, human, timeout_sec=300)
        result["identity_check"] = verify_creator_identity(
            page,
            account=account,
            auto_publish=not manual,
            safety=safety,
        )
        page = session.open(session.publish_url)
        human.settle_page()

        # 有时落在首页
        if "publish" not in page.url:
            _maybe_click_text(page, human, ["发布笔记", "发布", "上传图文"])
            human.pause("step")
            try:
                page.goto(session.publish_url, wait_until="domcontentloaded", timeout=60000)
            except Exception:
                pass

        human.pause("read")
        # 关键：图文包要切到「上传图文」，否则停在默认「上传视频」
        _switch_publish_tab(page, human, want_images=want_images)
        time.sleep(1.2)
        session.screenshot("xhs_before_upload")

        files = post["images"] if want_images else post["videos"]
        # 最多重试 2 次切换 tab + 找 input
        file_input = None
        for attempt in range(3):
            file_input = _first_file_input(page, want_images=want_images, timeout=6000)
            if file_input is not None:
                break
            print(f"⏳ 第 {attempt + 1} 次未找到匹配的上传控件，重切 Tab…", flush=True)
            _switch_publish_tab(page, human, want_images=want_images)
            time.sleep(1.0)
            # 点上传区文案
            for t in (
                ["上传图文", "拖拽图片", "点击上传"]
                if want_images
                else ["上传视频", "拖拽视频", "点击上传"]
            ):
                try:
                    el = page.get_by_text(t, exact=False)
                    if el.count() and el.first.is_visible():
                        human.click(el.first)
                        human.pause("step")
                        break
                except Exception:
                    pass

        if file_input is None:
            try:
                with page.expect_file_chooser(timeout=10000) as fc_info:
                    label = "上传图文" if want_images else "上传视频"
                    _maybe_click_text(page, human, [label, "上传", "点击上传"])
                    area = page.locator("text=拖拽").first
                    if area.count():
                        human.click(area)
                chooser = fc_info.value
                # 非 multiple 控件一次只能一个文件
                chooser.set_files(files[0] if files else files)
                print(f"✅ 通过 file chooser 上传: {files[0]}", flush=True)
                human.pause("upload")
                # 追加剩余图片
                for extra in files[1:]:
                    more = _first_file_input(page, want_images=want_images, timeout=8000)
                    if more is not None:
                        try:
                            human.set_input_files(more, [extra])
                            print(f"✅ 追加: {extra}", flush=True)
                            continue
                        except Exception:
                            pass
                    try:
                        with page.expect_file_chooser(timeout=6000) as fc2:
                            human.click(page.get_by_text("上传", exact=False).first)
                        fc2.value.set_files(extra)
                        human.pause("upload")
                        print(f"✅ chooser 追加: {extra}", flush=True)
                    except Exception as e2:
                        print(f"⚠️ 追加失败 {extra}: {e2}", flush=True)
                        break
                session.screenshot("xhs_after_upload")
            except Exception as e:
                session.screenshot("xhs_no_file_input")
                raise RuntimeError(f"找不到匹配的上传控件（图文/视频）: {e}") from e
        else:
            human.pause("step")
            try:
                accept = (file_input.get_attribute("accept") or "").lower()
                multiple = file_input.get_attribute("multiple")
                print(f"📎 input accept={accept!r} multiple={multiple!r}", flush=True)
            except Exception:
                pass
            # 非 multiple 时一次只能一个文件
            try:
                if len(files) > 1 and not file_input.get_attribute("multiple"):
                    human.set_input_files(file_input, [files[0]])
                    # 尝试再找 input 追加
                    for extra in files[1:]:
                        more = _first_file_input(page, want_images=want_images, timeout=5000)
                        if more is None:
                            print(f"⚠️ 无法追加文件: {extra}", flush=True)
                            break
                        human.set_input_files(more, [extra])
                else:
                    human.set_input_files(file_input, files)
            except Exception as e:
                # 回退单文件
                print(f"⚠️ 批量上传失败 ({e})，改传第一张", flush=True)
                human.set_input_files(file_input, [files[0]])
            print(f"✅ 已选择文件上传（共规划 {len(files)} 个）", flush=True)
            session.screenshot("xhs_after_upload")

        # ---- 标题 ----
        title = post.get("title") or ""
        title_box = _first_visible(
            page,
            [
                'input[placeholder*="标题"]',
                'textarea[placeholder*="标题"]',
                'input[placeholder*="填写标题"]',
                '[class*="title"] input',
                '[class*="title"] textarea',
            ],
            timeout=25000,
        )
        if title_box and title:
            human.type_text(title_box, title[:20])
            print(f"✅ 已填写标题: {title[:20]}", flush=True)
        else:
            print("⚠️ 未找到标题框或标题为空，跳过", flush=True)

        # ---- 正文 ----
        body = post.get("body") or ""
        body_box = _first_visible(
            page,
            [
                'div[contenteditable="true"]',
                'textarea[placeholder*="正文"]',
                'textarea[placeholder*="添加正文"]',
                'div[data-placeholder*="正文"]',
                '[class*="editor"] [contenteditable="true"]',
                "div.ql-editor",
            ],
            timeout=15000,
        )
        if body_box and body:
            # 正文：默认逐字输入（像人打字），不用 insert_text 整段塞入
            human.enter_text(body_box, body)
            print(f"✅ 已逐字填写正文 ({len(body)} 字)", flush=True)
        else:
            print("⚠️ 未找到正文框或正文为空，跳过", flush=True)

        # ---- 话题/标签：正文末尾继续逐字敲 ----
        tags = post.get("tags") or []
        if tags and body_box:
            tag_str = " ".join(
                f"#{str(t).replace('#', '').strip()}" for t in tags if str(t).strip()
            )
            if tag_str:
                human.pause("think")
                try:
                    human.type_append(body_box, "\n" + tag_str)
                    print(f"✅ 已逐字追加标签: {tag_str}", flush=True)
                except Exception as e:
                    print(f"⚠️ 标签追加失败: {e}", flush=True)

        human.scroll_a_bit()
        session.screenshot("xhs_filled")

        if manual:
            print("\n" + "=" * 50, flush=True)
            print("🛑 安全模式：内容已填好，请你在浏览器里检查后手动点「发布」", flush=True)
            print(f"   等待最多 {manual_timeout} 秒", flush=True)
            print("=" * 50 + "\n", flush=True)
            try:
                page.wait_for_timeout(manual_timeout * 1000)
            except Exception:
                pass
            result["ok"] = True
            result["note"] = "manual_confirm_wait_finished"
            session.screenshot("xhs_end")
            return result

        clicked = _maybe_click_text(page, human, ["发布", "发表", "定时发布"])
        if not clicked:
            session.screenshot("xhs_no_publish_btn")
            raise RuntimeError("找不到发布按钮")
        human.pause("upload")
        session.screenshot("xhs_published")
        result["ok"] = True
        result["note"] = "auto_publish_clicked"
        return result
