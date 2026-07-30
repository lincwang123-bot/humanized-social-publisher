"""微信视频号：模拟在视频号助手网页上传视频并填写标题/描述。

入口：https://channels.weixin.qq.com/
支持：
- 安全模式：填完后不自动点发表
- 定时模式：post.schedule_at / publish_date+time → 尝试点「定时」并确认
DOM 改版时靠多候选选择器 + 截图兜底。
"""

from __future__ import annotations

import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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


def _first_file_input(page: Page, timeout: float = 15000) -> Optional[Locator]:
    """file input 常 hidden，不要求 is_visible。"""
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
            is_image_only = any(
                x in accept for x in (".jpg", ".jpeg", ".png", ".webp", "image")
            ) and not any(x in accept for x in (".mp4", ".mov", "video", ".m4v"))
            if is_image_only and accept:
                continue
            return el
        time.sleep(0.35)
    return None


def _maybe_click_text(page: Page, human: Human, texts: List[str]) -> bool:
    for t in texts:
        candidates = [
            page.get_by_role("button", name=re.compile(t)),
            page.get_by_role("radio", name=re.compile(t)),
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
    """视频号助手需登录；落地页不算已登录。"""
    logged_in_hints = [
        "发表视频",
        "发表动态",
        "视频管理",
        "草稿箱",
        "数据中心",
        "内容管理",
        "带货中心",
        "封面预览",
        "短标题",
        "保存草稿",
    ]
    end_t = time.time() + timeout_sec
    while time.time() < end_t:
        url = page.url
        try:
            body = page.inner_text("body")[:4000]
        except Exception:
            body = ""
        on_login = any(x in url.lower() for x in ("login", "passport", "auth"))
        on_marketing = (
            ("让创作更简单" in body) and ("短标题" not in body) and ("发表动态" not in body)
        )
        # 真后台
        backend = (
            "channels.weixin.qq.com/platform" in url or any(h in body for h in logged_in_hints)
        ) and not on_marketing
        if backend and not on_login:
            print("✅ 已检测到视频号创作者后台", flush=True)
            return
        print("⏳ 未进入创作者后台：请扫码登录或等待跳转…", flush=True)
        # 尝试点进助手
        try:
            if "视频号助手" in body:
                human.click(page.get_by_text("视频号助手", exact=False).first)
        except Exception:
            pass
        time.sleep(3)
    print("⚠️ 登录/进后台等待超时，继续尝试", flush=True)


def _go_publish_page(page: Page, human: Human, publish_url: str) -> None:
    """强制进入发表页 platform/post/create。"""
    target = publish_url or "https://channels.weixin.qq.com/platform/post/create"
    # 若在官网壳，先跳 platform
    for _ in range(3):
        try:
            body = page.inner_text("body")[:2000]
        except Exception:
            body = ""
        url = page.url
        if "platform/post" in url or "发表动态" in body or "封面预览" in body or "短标题" in body:
            print(f"✅ 已在发表页: {url}", flush=True)
            return
        print(f"↪️ 跳转发表页: {target}", flush=True)
        try:
            page.goto(target, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"⚠️ goto 失败: {e}", flush=True)
        human.pause("step")
        human.settle_page()
        # 侧栏
        for name in ("发表", "发表视频", "发表动态", "视频", "内容管理"):
            try:
                el = page.get_by_text(name, exact=True)
                if el.count() and el.first.is_visible():
                    human.click(el.first)
                    human.pause("step")
                    break
            except Exception:
                continue
        try:
            body = page.inner_text("body")[:2000]
            if "短标题" in body or "封面预览" in body or "保存草稿" in body:
                return
        except Exception:
            pass
    print("⚠️ 未能确认进入发表页，后续可能找不到上传控件", flush=True)


def _parse_schedule(post: Dict[str, Any]) -> Optional[datetime]:
    raw = post.get("schedule_at") or ""
    if not raw:
        d = (post.get("publish_date") or "").strip()
        t = (post.get("publish_time") or "12:00").strip()
        if d:
            raw = f"{d}T{t if len(t) == 5 else t}:00" if "T" not in d else d
    if not raw:
        return None
    raw = str(raw).strip().replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(raw[:19], fmt)
        except Exception:
            continue
    try:
        return datetime.fromisoformat(raw.replace("Z", ""))
    except Exception:
        return None


def _try_set_schedule(page: Page, human: Human, when: datetime) -> Tuple[bool, str]:
    """视频号助手：定时发表 = 单选「定时」+ 日期时间。

    真实 UI（weui）：
      定时发表  ○ 不定时  ● 定时
    选「定时」后才出现日期/时间。
    """
    human.scroll_a_bit()
    try:
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    except Exception:
        pass
    human.pause("step")

    opened = False
    # 优先点精确文案「定时」（排除不定时）
    try:
        labels = page.locator("label")
        n = labels.count()
        for i in range(n):
            el = labels.nth(i)
            try:
                if not el.is_visible():
                    continue
                txt = (el.inner_text() or "").strip().replace("\n", "")
                if txt == "定时":
                    human.click(el)
                    opened = True
                    print("✅ 已选择 label「定时」", flush=True)
                    break
            except Exception:
                continue
    except Exception as e:
        print(f"⚠️ 扫 label 失败: {e}", flush=True)

    if not opened:
        try:
            # 第二个 radio 常为定时
            radios = page.locator("input.weui-desktop-form__radio")
            if radios.count() >= 2:
                # 仍走真实鼠标轨迹点击可见的父控件，不使用 JS 直接改选中态。
                human.click(radios.nth(1).locator("xpath=.."))
                opened = True
                print("✅ 已点击第 2 个 radio 的可见父控件（定时）", flush=True)
        except Exception as e:
            print(f"⚠️ radio 兜底失败: {e}", flush=True)

    if not opened:
        # 最后：get_by_text exact 定时
        try:
            t = page.get_by_text("定时", exact=True)
            for i in range(min(t.count(), 5)):
                el = t.nth(i)
                if el.is_visible():
                    box = el.bounding_box()
                    if box and box.get("y", 0) > 200:
                        human.click(el)
                        opened = True
                        print("✅ 已点 text「定时」", flush=True)
                        break
        except Exception:
            pass

    if not opened:
        return False, "未找到「定时」单选"

    human.pause("step")
    human.sleep_ms([1000, 2000])

    date_s = when.strftime("%Y-%m-%d")
    time_s = when.strftime("%H:%M")
    filled_date = False
    filled_time = False

    # 所有可见 input（非 radio）里找日期/时间
    try:
        inputs = page.locator("input:not([type='radio']):not([type='checkbox']):not([type='file'])")
        for i in range(min(inputs.count(), 30)):
            inp = inputs.nth(i)
            try:
                if not inp.is_visible():
                    continue
                ph = (
                    (inp.get_attribute("placeholder") or "")
                    + " "
                    + (inp.get_attribute("class") or "")
                )
            except Exception:
                continue
            if (not filled_date) and any(k in ph for k in ("日期", "年", "月", "日", "date")):
                try:
                    human.enter_text(inp, date_s)
                    page.keyboard.press("Enter")
                    filled_date = True
                    print(f"✅ 已填日期: {date_s}", flush=True)
                except Exception as e:
                    print(f"⚠️ 日期 input 失败: {e}", flush=True)
            elif (not filled_time) and any(k in ph for k in ("时间", "时", "分", "time")):
                try:
                    human.enter_text(inp, time_s)
                    page.keyboard.press("Enter")
                    filled_time = True
                    print(f"✅ 已填时间: {time_s}", flush=True)
                except Exception as e:
                    print(f"⚠️ 时间 input 失败: {e}", flush=True)
    except Exception as e:
        print(f"⚠️ 扫描 input 失败: {e}", flush=True)

    # 日历兜底
    if not filled_date:
        try:
            day = str(int(when.day))
            # weui calendar cell
            cells = page.locator(f'.weui-desktop-picker__calendar-table td >> text="{day}"')
            if cells.count() == 0:
                cells = page.get_by_role("gridcell", name=day)
            if cells.count():
                human.click(cells.first)
                filled_date = True
                print(f"✅ 日历点选日 {day}", flush=True)
        except Exception as e:
            print(f"⚠️ 日历失败: {e}", flush=True)

    note = (
        f"schedule_set target={when.isoformat(timespec='minutes')} "
        f"date={filled_date} time={filled_time}"
    )
    # 至少要选中定时；日期时间尽量有
    if not (filled_date or filled_time):
        print("⚠️ 已点定时，但日期/时间可能未写入，请截图核对", flush=True)
    return True, note


def _assert_schedule_selected(page: Page) -> bool:
    """确认不是停在「不定时」。"""
    try:
        # 若不定时 radio 仍 checked，失败
        for sel in (
            'label:has-text("不定时") input:checked',
            "input.weui-desktop-form__radio:checked",
        ):
            loc = page.locator(sel)
            if not loc.count():
                continue
            # 看 checked radio 的父级文字
            for i in range(min(loc.count(), 5)):
                el = loc.nth(i)
                try:
                    parent_txt = el.evaluate(
                        "el => (el.closest('label')||el.parentElement||el).innerText||''"
                    )
                except Exception:
                    parent_txt = ""
                if "不定时" in parent_txt:
                    return False
                if parent_txt.strip() == "定时" or (
                    "定时" in parent_txt and "不定时" not in parent_txt
                ):
                    return True
    except Exception:
        pass
    return True


def _clear_location(page: Page, human: Human) -> bool:
    """默认不展示位置：清空页面自动带出的城市。"""
    try:
        # 滚到可能含位置的区域
        human.scroll_a_bit()
        # 找到带「位置」文案附近的控件
        loc_row = page.locator("text=位置").first
        if not loc_row.count():
            print("ℹ️ 未看到位置字段，跳过", flush=True)
            return True

        # 1) 若有清除/关闭按钮
        for sel in (
            'text=位置 >> xpath=..//*[contains(@class,"close") or contains(@class,"clear") or contains(@class,"delete")]',
            'text=位置 >> xpath=..//*[@aria-label="清除" or @aria-label="关闭" or @aria-label="清除位置"]',
            '[class*="location"] [class*="close"]',
            '[class*="location"] [class*="clear"]',
            'text=位置 >> xpath=following::*[contains(text(),"×") or contains(text(),"✕")][1]',
        ):
            try:
                btn = page.locator(sel).first
                if btn.count() and btn.is_visible():
                    human.click(btn)
                    human.pause("step")
                    print("✅ 已点清除位置", flush=True)
                    return True
            except Exception:
                continue

        # 2) 点开位置下拉，选「不显示位置」类选项
        clicked_field = False
        for sel in (
            'text=位置 >> xpath=following::*[contains(@class,"select") or contains(@class,"picker") or self::input or self::div][1]',
            '[class*="location"]',
            "text=位置 >> xpath=..",
        ):
            try:
                el = page.locator(sel).first
                if el.count() and el.is_visible():
                    human.click(el)
                    clicked_field = True
                    human.pause("step")
                    break
            except Exception:
                continue

        if not clicked_field:
            # 直接点当前城市名
            try:
                city = page.get_by_text(re.compile(r"市$|区$|县$")).first
                if city.count() and city.is_visible():
                    human.click(city)
                    clicked_field = True
                    human.pause("step")
            except Exception:
                pass

        if clicked_field:
            for opt in (
                "不显示位置",
                "不显示",
                "无位置",
                "清除位置",
                "不展示位置",
                "取消位置",
            ):
                try:
                    o = page.get_by_text(opt, exact=False).first
                    if o.count() and o.is_visible():
                        human.click(o)
                        human.pause("step")
                        print(f"✅ 位置已设为: {opt}", flush=True)
                        return True
                except Exception:
                    continue
            # 键盘清空
            try:
                page.keyboard.press("Backspace")
                page.keyboard.press("Delete")
                page.keyboard.press("Escape")
            except Exception:
                pass

        print("✅ 已处理位置（默认不展示）", flush=True)
        return True
    except Exception as e:
        print(f"⚠️ 清除位置跳过: {e}", flush=True)
        return False


def _wait_upload_ready(page: Page, human: Human, timeout_sec: int = 180) -> None:
    """等视频处理/封面出现。"""
    end = time.time() + timeout_sec
    while time.time() < end:
        try:
            body = page.inner_text("body")[:2500]
        except Exception:
            body = ""
        if any(x in body for x in ("上传成功", "重新上传", "封面", "标题", "描述", "发表")):
            # 仍在「上传中」则继续等
            if "上传中" in body or "处理中" in body or "转码" in body:
                print("⏳ 视频处理中…", flush=True)
                human.sleep_ms([2000, 4000])
                continue
            return
        human.sleep_ms([1500, 3000])
    print("⚠️ 等待上传就绪超时，继续填表", flush=True)


def _check_declare_original(page: Page, human: Human) -> bool:
    """勾选「声明原创」。"""
    try:
        human.scroll_a_bit()
        # 常见：checkbox + 文案
        candidates = [
            page.get_by_text(re.compile(r"声明原创")),
            page.locator("label").filter(has_text=re.compile(r"声明原创")),
            page.locator("text=声明后，作品将展示原创标记"),
            page.locator('input[type="checkbox"]').filter(
                has=page.locator("xpath=..//*[contains(.,'原创')]")
            ),
        ]
        for loc in candidates:
            try:
                if not loc.count():
                    continue
                el = loc.first
                if not el.is_visible():
                    continue
                # 若已是 checkbox 祖先
                try:
                    checked = el.evaluate(
                        """(el) => {
                          const inp = el.matches('input') ? el : el.querySelector('input[type=checkbox]');
                          const lab = el.closest('label') || el;
                          const i2 = lab && lab.querySelector ? lab.querySelector('input[type=checkbox]') : null;
                          const box = inp || i2;
                          return box ? !!box.checked : false;
                        }"""
                    )
                except Exception:
                    checked = False
                if checked:
                    print("✅ 声明原创已勾选", flush=True)
                    return True
                human.click(el)
                human.pause("step")
                print("✅ 已勾选声明原创", flush=True)
                return True
            except Exception:
                continue
        # 兜底：页面上所有 checkbox 旁带原创
        boxes = page.locator('label:has(input[type="checkbox"])')
        for i in range(min(boxes.count(), 20)):
            lab = boxes.nth(i)
            try:
                txt = lab.inner_text() or ""
                if "原创" in txt:
                    inp = lab.locator('input[type="checkbox"]')
                    if inp.count() and not inp.is_checked():
                        human.click(lab)
                        human.pause("step")
                        print("✅ 已勾选声明原创(label)", flush=True)
                        return True
                    if inp.count() and inp.is_checked():
                        print("✅ 声明原创已勾选(label)", flush=True)
                        return True
            except Exception:
                continue
        print("⚠️ 未找到声明原创勾选框", flush=True)
        return False
    except Exception as e:
        print(f"⚠️ 声明原创跳过: {e}", flush=True)
        return False


def _set_cover(page: Page, human: Human, cover_path: str) -> bool:
    """设置自定义封面：点「封面预览」旁的编辑，再上传 封面.png。"""
    from pathlib import Path as _P

    cover = _P(cover_path)
    if not cover.exists():
        print(f"⚠️ 封面文件不存在: {cover}", flush=True)
        return False

    # 1) 点封面预览区域的「编辑」
    clicked = False
    try:
        # 封面预览标题附近
        area = page.locator("text=封面预览").first
        if area.count() and area.is_visible():
            # 同级/后续的 编辑
            edit = page.locator("text=封面预览").locator("xpath=..").get_by_text("编辑", exact=True)
            if edit.count() == 0:
                edit = page.locator("text=封面预览").locator(
                    "xpath=following::*[contains(text(),'编辑')][1]"
                )
            if edit.count() and edit.first.is_visible():
                human.click(edit.first)
                clicked = True
                print("✅ 已点封面预览-编辑", flush=True)
    except Exception as e:
        print(f"⚠️ 封面预览编辑: {e}", flush=True)

    if not clicked:
        # 封面缩略图上的编辑按钮
        for sel in (
            "text=编辑",
            '[class*="cover"] >> text=编辑',
            '[class*="Cover"] >> text=编辑',
        ):
            try:
                el = page.locator(sel).first
                if el.count() and el.is_visible():
                    # 避免点到别的编辑（如描述）
                    box = el.bounding_box() or {}
                    # 封面一般在右上区域
                    if box.get("y", 9999) < 500:
                        human.click(el)
                        clicked = True
                        print("✅ 已点编辑(封面区)", flush=True)
                        break
            except Exception:
                continue

    if not clicked:
        clicked = _maybe_click_text(
            page, human, ["更换封面", "修改封面", "设置封面", "上传封面", "自定义封面"]
        )
        if clicked:
            print("✅ 已点更换/设置封面", flush=True)

    if not clicked:
        print("⚠️ 未找到封面编辑入口", flush=True)
        return False

    human.pause("step")
    human.sleep_ms([800, 1600])

    # 2) 弹层里可能有：上传封面 / 从手机上传 / 本地上传
    _maybe_click_text(
        page,
        human,
        ["上传封面", "本地上传", "从电脑上传", "上传图片", "点击上传", "选择图片"],
    )
    human.pause("step")

    # 3) 找图片 file input（accept 含 image）
    file_el = None
    deadline = time.time() + 12
    while time.time() < deadline and file_el is None:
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
            # 跳过纯视频
            if any(x in accept for x in (".mp4", ".mov", "video")) and not any(
                x in accept for x in (".png", ".jpg", "image")
            ):
                continue
            if (
                ("image" in accept)
                or any(x in accept for x in (".png", ".jpg", ".jpeg", ".webp"))
                or not accept
            ):
                file_el = el
                break
        if file_el is None:
            time.sleep(0.3)

    if file_el is not None:
        try:
            human.set_input_files(file_el, [str(cover)])
            print(f"✅ 已上传封面文件: {cover.name}", flush=True)
        except Exception as e:
            print(f"⚠️ set_input_files 封面失败: {e}", flush=True)
            file_el = None

    if file_el is None:
        try:
            with page.expect_file_chooser(timeout=8000) as fc:
                _maybe_click_text(
                    page,
                    human,
                    ["上传封面", "本地上传", "上传图片", "点击上传", "选择图片", "编辑"],
                )
            fc.value.set_files(str(cover))
            print(f"✅ chooser 上传封面: {cover.name}", flush=True)
        except Exception as e:
            print(f"⚠️ 封面 file chooser 失败: {e}", flush=True)
            return False

    human.pause("upload")
    human.sleep_ms([1500, 3000])

    # 4) 确认裁剪/完成
    confirmed = _maybe_click_text(
        page,
        human,
        ["完成", "确定", "确认", "使用", "保存", "下一步", "应用"],
    )
    if confirmed:
        print("✅ 已确认封面裁剪/完成", flush=True)
        human.pause("step")
    else:
        # 可能无裁剪层
        print("ℹ️ 未点到封面确认按钮（可能无需确认）", flush=True)

    try:
        page.keyboard.press("Escape")
    except Exception:
        pass
    return True


def publish_channels(
    config: Dict[str, Any],
    post: Dict[str, Any],
    account_key: Optional[str] = None,
) -> Dict[str, Any]:
    videos = post.get("videos") or []
    images = post.get("images") or []
    if not videos and not images:
        raise ValueError("视频号至少需要 1 个视频（推荐）或图片，请放到 media/")

    safety = config.get("safety") or {}
    manual = bool(safety.get("require_manual_confirm", True))
    manual_timeout = int(safety.get("manual_confirm_timeout_sec", 600))
    # action: publish | draft（保存草稿，用户最后自己发）
    action = (post.get("action") or safety.get("channels_action") or "publish").lower()
    save_draft = action in ("draft", "save_draft", "草稿", "保存草稿")
    # schedule_mode: none | prefer | force（草稿模式默认 none）
    default_sched = "none" if save_draft else "prefer"
    schedule_mode = (
        post.get("schedule_mode") or safety.get("schedule_mode") or default_sched
    ).lower()
    when = _parse_schedule(post)
    want_schedule = (not save_draft) and schedule_mode in ("prefer", "force") and when is not None
    account = resolve_account(config, "channels", account_key)

    result: Dict[str, Any] = {
        "platform": "channels",
        "account_key": account["key"],
        "account_label": account["label"],
        "ok": False,
        "mode": ("draft" if save_draft else ("manual_confirm" if manual else "auto")),
        "action": "draft" if save_draft else "publish",
        "schedule_at": when.isoformat(timespec="seconds") if when else None,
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

        _go_publish_page(page, human, session.publish_url)
        human.settle_page()
        session.screenshot("ch_before_upload")

        files = videos if videos else images
        file_input = _first_file_input(page, timeout=12000)
        if file_input is None:
            _maybe_click_text(
                page,
                human,
                ["上传视频", "点击上传", "选择视频", "上传", "添加视频", "发表视频"],
            )
            human.pause("step")
            file_input = _first_file_input(page, timeout=10000)

        if file_input is None:
            try:
                with page.expect_file_chooser(timeout=12000) as fc_info:
                    _maybe_click_text(
                        page,
                        human,
                        ["上传视频", "点击上传", "选择视频", "上传", "发表视频"],
                    )
                chooser = fc_info.value
                chooser.set_files(files[0])
                human.pause("upload")
                print(f"✅ 通过 file chooser 上传: {files[0]}", flush=True)
            except Exception as e:
                session.screenshot("ch_no_file_input")
                raise RuntimeError(f"找不到视频号上传控件: {e}") from e
        else:
            human.set_input_files(file_input, [files[0]])
            print(f"✅ 已选择文件: {files[0]}", flush=True)

        _wait_upload_ready(page, human, timeout_sec=200)
        session.screenshot("ch_after_upload")

        title = (post.get("title") or "").strip()
        body = (post.get("body") or "").strip()
        tags = post.get("tags") or []
        if tags:
            tag_str = " ".join(
                f"#{str(t).replace('#', '').strip()}" for t in tags if str(t).strip()
            )
            if tag_str:
                body = (body + "\n" + tag_str).strip() if body else tag_str

        # 视频描述优先（长文案）；短标题 ≤16 字（平台硬限制）
        short_title = (post.get("short_title") or "").strip()
        if not short_title and title:
            # 去掉书名号外赘余，截断 16
            short_title = title
            for a, b in (("：", ""), (":", ""), ("——", ""), ("—", "")):
                if a in short_title:
                    # 保留冒号前主标题
                    short_title = short_title.split(a)[0]
            short_title = short_title.strip()[:16]
        # 描述里带上完整标题，避免信息丢失
        if title and body and title not in body:
            desc_text = f"{title}\n\n{body}"
        else:
            desc_text = body or title

        # 先填描述
        desc_box = None
        for _ in range(40):
            desc_box = _first_visible(
                page,
                [
                    'div[contenteditable="true"]',
                    'textarea[placeholder*="描述"]',
                    'textarea[placeholder*="说点什么"]',
                    'textarea[placeholder*="添加描述"]',
                    'textarea[placeholder*="正文"]',
                    'div[data-placeholder*="描述"]',
                    'div[data-placeholder*="说点什么"]',
                    '[class*="editor"] [contenteditable="true"]',
                    '[class*="desc"] [contenteditable="true"]',
                ],
                timeout=1000,
            )
            if desc_box:
                break
            time.sleep(0.7)

        if desc_box and desc_text:
            human.enter_text(desc_box, desc_text)
            print(f"✅ 已逐字填写描述 ({len(desc_text)} 字)", flush=True)
        elif desc_text:
            print("⚠️ 未找到描述框，请手动补全文案", flush=True)

        # 短标题（16 字）
        short_box = _first_visible(
            page,
            [
                'input[placeholder*="短标题"]',
                'input[placeholder*="有机会获得更多流量"]',
                'textarea[placeholder*="短标题"]',
            ],
            timeout=5000,
        )
        if short_box and short_title:
            human.type_text(short_box, short_title[:16])
            print(f"✅ 已填短标题(≤16): {short_title[:16]}", flush=True)
        else:
            # 兼容旧「标题」框
            title_box = _first_visible(
                page,
                [
                    'input[placeholder*="标题"]',
                    'textarea[placeholder*="标题"]',
                    'input[placeholder*="填写标题"]',
                ],
                timeout=3000,
            )
            if title_box and short_title:
                human.type_text(title_box, short_title[:16])
                print(f"✅ 已填标题框(≤16): {short_title[:16]}", flush=True)
            else:
                print("⚠️ 未找到短标题框（可忽略）", flush=True)

        # 默认不展示位置（清掉页面自动带出的城市）
        hide_location = post.get("hide_location")
        if hide_location is None:
            hide_location = (config.get("channels") or {}).get("hide_location", True)
        if hide_location:
            _clear_location(page, human)
            result["hide_location"] = True

        # 封面：优先 封面.png，其次其它图片（主视觉）
        cover_path = None
        for img in images:
            name = Path(img).name
            if name.startswith("封面") or name.lower().startswith("cover"):
                cover_path = img
                break
        if not cover_path and images:
            # 若列表里只有主视觉也用
            cover_path = images[0]
        if cover_path:
            try:
                ok_c = _set_cover(page, human, cover_path)
                result["cover_set"] = ok_c
                if not ok_c:
                    print(f"⚠️ 封面未设置成功: {cover_path}", flush=True)
            except Exception as e:
                print(f"⚠️ 封面设置异常: {e}", flush=True)
                result["cover_set"] = False
        else:
            print("⚠️ 无封面图片可上传", flush=True)

        human.scroll_a_bit()
        # 再清一次位置（封面操作可能把位置带回来）
        if hide_location:
            _clear_location(page, human)

        schedule_ok = False
        schedule_note = ""
        if want_schedule and when:
            print(f"⏰ 尝试设定时发表: {when.isoformat(timespec='minutes')}", flush=True)
            schedule_ok, schedule_note = _try_set_schedule(page, human, when)
            result["schedule_note"] = schedule_note
            if schedule_ok:
                schedule_ok = _assert_schedule_selected(page)
                if not schedule_ok:
                    schedule_note += " | still_on_immediate"
                    result["schedule_note"] = schedule_note
                    print("⚠️ 校验失败：仍像选中「不定时」", flush=True)
            if not schedule_ok and schedule_mode == "force":
                session.screenshot("ch_schedule_fail")
                raise RuntimeError(f"定时设置失败: {schedule_note}")
            if not schedule_ok:
                print(f"⚠️ 定时 UI 未命中，改为人工/立即路径: {schedule_note}", flush=True)

        # 默认声明原创
        declare = post.get("declare_original")
        if declare is None:
            declare = (config.get("channels") or {}).get("declare_original", True)
        if declare:
            _check_declare_original(page, human)
            result["declare_original"] = True

        # 封面/原创操作后位置常被刷回城市，存草稿前再清一次
        if hide_location:
            _clear_location(page, human)
            # 直接点下拉选「不显示位置」
            try:
                loc = page.locator("text=位置").first
                if loc.count():
                    # 点位置值区域
                    human.click(page.get_by_text("位置", exact=True).first)
                human.click(page.get_by_text("不显示位置", exact=True).first)
                print("✅ 存草稿前再次确认不显示位置", flush=True)
            except Exception as e:
                print(f"⚠️ 最终位置确认: {e}", flush=True)

        session.screenshot("ch_filled")

        # ---------- 草稿箱模式：点「保存草稿」，不发表 ----------
        if save_draft:
            print("📝 草稿模式：保存到草稿箱（不点发表）", flush=True)
            clicked = _maybe_click_text(page, human, ["保存草稿", "存草稿", "保存为草稿"])
            if not clicked:
                session.screenshot("ch_no_draft_btn")
                raise RuntimeError("找不到「保存草稿」按钮")
            human.pause("upload")
            human.sleep_ms([1500, 3000])
            session.screenshot("ch_draft_saved")
            result["ok"] = True
            result["note"] = "saved_draft"
            print("✅ 已点击保存草稿", flush=True)
            return result

        if manual:
            print("\n" + "=" * 50, flush=True)
            if want_schedule and when:
                print(
                    "🛑 安全模式：已填表"
                    + ("+尝试定时 " if schedule_ok else "（定时入口未点到，请你手动设定时） ")
                    + f"目标 {when.strftime('%Y-%m-%d %H:%M')}",
                    flush=True,
                )
                print("   请检查后点「定时发表/发表」", flush=True)
            else:
                print("🛑 安全模式：视频号内容已尽量填好，请检查后手动点「发表」", flush=True)
            print(f"   等待最多 {manual_timeout} 秒（你点完可提前不管，脚本到时结束）", flush=True)
            print("=" * 50 + "\n", flush=True)
            try:
                page.wait_for_timeout(manual_timeout * 1000)
            except Exception:
                pass
            result["ok"] = True
            result["note"] = "manual_confirm_wait_finished"
            result["schedule_ui"] = schedule_ok
            session.screenshot("ch_end")
            return result

        # 自动确认：优先定时发表
        if want_schedule and schedule_ok:
            clicked = _maybe_click_text(
                page, human, ["定时发表", "定时发布", "确认定时", "确认发表", "发表", "发布"]
            )
        else:
            clicked = _maybe_click_text(page, human, ["发表", "发布", "确认发表", "确认发布"])
        if not clicked:
            session.screenshot("ch_no_publish_btn")
            raise RuntimeError("找不到视频号发表按钮")
        human.pause("upload")
        session.screenshot("ch_published")
        result["ok"] = True
        result["note"] = "auto_timed" if (want_schedule and schedule_ok) else "auto_publish_clicked"
        result["schedule_ui"] = schedule_ok
        return result
