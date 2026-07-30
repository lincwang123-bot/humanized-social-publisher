"""Configurable interaction pacing for observable, less brittle browser flows.

This module does not hide automation signals or bypass platform verification.
"""

from __future__ import annotations

import math
import random
import time
from typing import Iterable, Optional, Sequence, Tuple

from playwright.sync_api import Locator, Page

Point = Tuple[float, float]


def _pick_range(rng: Sequence[float], *, skew: float = 0.0) -> float:
    """在区间内随机；skew>0 偏慢，<0 偏快。"""
    lo, hi = float(rng[0]), float(rng[1])
    if hi < lo:
        lo, hi = hi, lo
    # 三角分布更像人：多数在中间，偶尔极端
    if random.random() < 0.75:
        x = random.triangular(lo, hi, lo + (hi - lo) * (0.45 + skew * 0.2))
    else:
        x = random.uniform(lo, hi)
    return x


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _bezier(p0: Point, p1: Point, p2: Point, p3: Point, t: float) -> Point:
    u = 1 - t
    x = u**3 * p0[0] + 3 * u**2 * t * p1[0] + 3 * u * t**2 * p2[0] + t**3 * p3[0]
    y = u**3 * p0[1] + 3 * u**2 * t * p1[1] + 3 * u * t**2 * p2[1] + t**3 * p3[1]
    return (x, y)


def _rng_pair(cfg: dict, key: str, default: Sequence[float]) -> Tuple[float, float]:
    v = cfg.get(key) or default
    return float(v[0]), float(v[1])


class Human:
    """
    每次运行会生成不同的交互节奏，用于降低固定等待时间带来的脆弱性。
    类名为兼容旧调用保留；它不提供验证码、设备校验或风控绕过。
    """

    def __init__(self, page: Page, cfg: dict):
        self.page = page
        self.cfg = cfg or {}
        self.type_delay = _rng_pair(self.cfg, "type_delay_ms", (75, 170))
        self.pre_click = _rng_pair(self.cfg, "pre_click_ms", (450, 1400))
        self.step_pause = _rng_pair(self.cfg, "step_pause_ms", (800, 2200))
        self.after_upload = _rng_pair(self.cfg, "after_upload_ms", (2800, 6500))
        self.mouse_wander = bool(self.cfg.get("mouse_wander", True))
        self.text_input_mode = (self.cfg.get("text_input_mode") or "type").lower()
        self.realism = float(self.cfg.get("realism", 0.9))
        base_typo = float(self.cfg.get("typo_rate", 0.0))
        self.overshoot = bool(self.cfg.get("mouse_overshoot", True))
        self.read_scroll = bool(self.cfg.get("read_scroll", True))
        # 随机性总开关：越大越「飘」
        self.randomness = float(self.cfg.get("randomness", 1.0))

        # ----- 会话人设（每次运行不同）-----
        self._tempo = random.uniform(0.72, 1.35)  # 整体快慢
        self._patience = random.random()  # 高=爱停顿多看
        self._fidgety = random.random()  # 高=爱晃鼠标/乱滚
        self._careful = random.random()  # 高=点前多犹豫、少错字
        self._messy = random.random()  # 高=更多改错、过冲
        # 本场 typo 率随人设浮动
        self.typo_rate = _clamp(
            base_typo * (0.4 + 1.4 * self._messy) * (1.3 - 0.5 * self._careful) * self.randomness,
            0.0,
            0.08,
        )
        self._chars_typed = 0
        self._actions = 0
        w, h = 1440, 900
        try:
            vp = page.viewport_size
            if vp:
                w, h = int(vp["width"]), int(vp["height"])
        except Exception:
            pass
        self._last_mouse: Point = (
            random.uniform(w * 0.15, w * 0.55),
            random.uniform(h * 0.15, h * 0.55),
        )
        # 点击偏好：有人爱点左边，有人爱点中下
        self._click_bias = (
            random.gauss(0.5, 0.08),
            random.gauss(0.52 + 0.08 * self._messy, 0.1),
        )
        # 是否本场「爱滚动复查」
        self._likes_recheck = random.random() < (0.35 + 0.4 * self._patience)

        print(
            f"[interaction] tempo={self._tempo:.2f} patience={self._patience:.2f} "
            f"fidget={self._fidgety:.2f} careful={self._careful:.2f} "
            f"messy={self._messy:.2f} typo≈{self.typo_rate:.3f}",
            flush=True,
        )

    # ---------- time ----------
    def sleep_ms(self, ms_range: Sequence[float]) -> None:
        skew = (self._patience - 0.5) * 0.5  # 耐心高 → 略偏慢
        t = _pick_range(ms_range, skew=skew)
        t *= self._tempo
        t *= 0.65 + 0.7 * self.realism
        # 额外抖动，打破固定倍数
        t *= random.uniform(0.82, 1.28) * (0.7 + 0.3 * self.randomness)
        time.sleep(max(0.015, t / 1000.0))

    def pause(self, kind: str = "step") -> None:
        base = {
            "step": self.step_pause,
            "click": self.pre_click,
            "upload": self.after_upload,
            "read": (900, 3200),
            "think": (350, 1600),
            "nav": (1000, 3600),
            "hesitate": (180, 1100),
        }.get(kind, self.step_pause)

        # 耐心高：read/think 拉长；毛躁：hesitate 变短
        lo, hi = float(base[0]), float(base[1])
        if kind in ("read", "think", "nav"):
            hi *= 0.85 + 0.5 * self._patience
            lo *= 0.9 + 0.2 * self._patience
        if kind in ("hesitate", "click") and self._careful > 0.6:
            hi *= 1.15 + 0.3 * self._careful
        if kind == "hesitate" and self._fidgety > 0.7:
            lo *= 0.7
        self.sleep_ms((lo, hi))

        # 随机插入「走神 / 看手机」
        daydream_p = 0.06 * self.realism * self.randomness * (0.5 + self._patience)
        if random.random() < daydream_p:
            time.sleep(random.uniform(0.4, 2.2) * self._tempo)

        # 随机 fidget
        if random.random() < 0.1 * self._fidgety * self.randomness:
            self.maybe_fidget()

        self._actions += 1

    def maybe_fidget(self) -> None:
        """无意义小动作：晃鼠标、轻滚、短停 —— 真人常有。"""
        if not self.mouse_wander and not self.read_scroll:
            return
        roll = random.random()
        try:
            if roll < 0.4 and self.mouse_wander:
                self.wander()
            elif roll < 0.75 and self.read_scroll:
                self.scroll_a_bit(direction=random.choice(["down", "up", "down"]))
            else:
                time.sleep(random.uniform(0.15, 0.6))
        except Exception:
            pass

    def settle_page(self) -> None:
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=20000)
        except Exception:
            pass
        self.pause("nav")
        # 随机：是否滚、滚几次、方向序列
        if self.read_scroll and random.random() < (0.45 + 0.4 * self._patience):
            n = random.randint(1, 3 if self._fidgety > 0.5 else 2)
            for _ in range(n):
                self.scroll_a_bit(direction=random.choice(["down", "down", "up", "down"]))
                if random.random() < 0.5:
                    self.pause("read")
            if self._likes_recheck and random.random() < 0.5:
                self.scroll_a_bit(direction="up")
        if random.random() < 0.35 * self._fidgety:
            self.wander()

    # ---------- mouse ----------
    def _viewport(self) -> Tuple[int, int]:
        vp = self.page.viewport_size or {"width": 1280, "height": 800}
        return int(vp["width"]), int(vp["height"])

    def _move_curve(self, target: Point, *, steps: Optional[int] = None) -> None:
        w, h = self._viewport()
        x0, y0 = self._last_mouse
        x1 = _clamp(target[0], 2, w - 2)
        y1 = _clamp(target[1], 2, h - 2)
        dx, dy = x1 - x0, y1 - y0
        dist = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / dist, dx / dist
        # 弧度随机：有人画大弧，有人几乎直线
        arc = random.uniform(0.05, 0.55) * self.randomness * (0.5 + self._fidgety)
        bulge = random.choice([-1, 1]) * random.uniform(0.1, 0.45) * dist * arc
        c1 = (
            x0 + dx * random.uniform(0.12, 0.42) + nx * bulge * random.uniform(0.2, 1),
            y0 + dy * random.uniform(0.12, 0.42) + ny * bulge * random.uniform(0.2, 1),
        )
        c2 = (
            x0 + dx * random.uniform(0.52, 0.88) + nx * bulge * random.uniform(-1, 0.5),
            y0 + dy * random.uniform(0.52, 0.88) + ny * bulge * random.uniform(-1, 0.5),
        )
        n = steps or int(_clamp(dist / random.uniform(6, 18), 8, 48))
        # 速度：前慢后快或反过来（随机）
        ease_mode = random.choice(["inout", "in", "out", "linear"])
        for i in range(1, n + 1):
            t = i / n
            if ease_mode == "inout":
                te = t * t * (3 - 2 * t)
            elif ease_mode == "in":
                te = t * t
            elif ease_mode == "out":
                te = 1 - (1 - t) * (1 - t)
            else:
                te = t
            x, y = _bezier((x0, y0), c1, c2, (x1, y1), te)
            if self.realism > 0.25 and random.random() < 0.4 * self.randomness:
                x += random.uniform(-1.8, 1.8) * self._fidgety
                y += random.uniform(-1.8, 1.8) * self._fidgety
            self.page.mouse.move(x, y)
            # 步间延迟也随机
            time.sleep(random.uniform(0.003, 0.022) * self._tempo * (0.8 + 0.4 * random.random()))
        self._last_mouse = (x1, y1)

    def wander(self, near: Optional[Point] = None) -> None:
        if not self.mouse_wander:
            return
        try:
            w, h = self._viewport()
            if near:
                t = (
                    near[0] + random.uniform(-60, 60) * self.randomness,
                    near[1] + random.uniform(-50, 50) * self.randomness,
                )
            else:
                t = (
                    random.uniform(60, w * 0.92),
                    random.uniform(70, h * 0.88),
                )
            self._move_curve(t)
            time.sleep(random.uniform(0.04, 0.28))
        except Exception:
            pass

    def _target_in_box(self, box: dict) -> Point:
        bx, by = self._click_bias
        rx = _clamp(random.gauss(bx, 0.1 + 0.05 * self.randomness), 0.18, 0.82)
        ry = _clamp(random.gauss(by, 0.1 + 0.05 * self.randomness), 0.2, 0.85)
        return (box["x"] + box["width"] * rx, box["y"] + box["height"] * ry)

    def click(self, locator: Locator, *, force: bool = False) -> None:
        locator.wait_for(state="visible", timeout=30000)
        try:
            locator.scroll_into_view_if_needed(timeout=5000)
        except Exception:
            pass

        # 点前动作顺序随机：犹豫 / 晃 / 再犹豫
        acts = ["hesitate", "wander", "pause_click"]
        random.shuffle(acts)
        box = locator.bounding_box()
        tx = ty = None
        if box:
            tx, ty = self._target_in_box(box)

        for a in acts:
            if a == "hesitate" and random.random() < (0.5 + 0.4 * self._careful):
                self.pause("hesitate")
            elif (
                a == "wander"
                and self.mouse_wander
                and random.random() < (0.35 + 0.4 * self._fidgety)
            ):
                self.wander((tx, ty) if tx is not None else None)
            elif a == "pause_click":
                self.pause("click")

        if not box or tx is None:
            locator.click(force=force, delay=random.randint(35, 140))
            self.pause("think")
            return

        # 过冲概率随 messy / randomness
        do_overshoot = (
            self.overshoot
            and self.realism > 0.35
            and random.random() < (0.25 + 0.4 * self._messy) * self.randomness
        )
        if do_overshoot:
            self._move_curve(
                (tx + random.uniform(-18, 18), ty + random.uniform(-14, 14)),
                steps=random.randint(7, 18),
            )
            time.sleep(random.uniform(0.02, 0.12))
            self._move_curve((tx, ty), steps=random.randint(3, 11))
        else:
            self._move_curve((tx, ty), steps=random.randint(8, 28))

        time.sleep(random.uniform(0.03, 0.16))
        # 偶发双击误触再点一次（极低）
        try:
            self.page.mouse.down()
            time.sleep(random.uniform(0.035, 0.14) * (1.1 - 0.3 * self._fidgety))
            self.page.mouse.up()
            if random.random() < 0.015 * self._messy * self.randomness:
                time.sleep(random.uniform(0.08, 0.2))
                self.page.mouse.click(tx, ty, delay=random.randint(20, 60))
        except Exception:
            self.page.mouse.click(tx, ty, delay=random.randint(30, 100))
        self._last_mouse = (tx, ty)

        # 点后：有人立刻下一步，有人停一下确认
        if random.random() < (0.4 + 0.4 * self._careful):
            self.pause("think")
        else:
            time.sleep(random.uniform(0.08, 0.35))
        if random.random() < 0.12 * self._fidgety:
            self.maybe_fidget()

    # ---------- keyboard ----------
    def _clear_field(self) -> None:
        time.sleep(random.uniform(0.04, 0.18))
        # 清空方式随机：全选删除 / 多次 backspace（短内容）
        if random.random() < 0.85:
            self.page.keyboard.press("Meta+a")
            time.sleep(random.uniform(0.05, 0.18))
            self.page.keyboard.press("Backspace")
            if random.random() < 0.3:
                time.sleep(random.uniform(0.03, 0.1))
                self.page.keyboard.press("Backspace")
        else:
            for _ in range(random.randint(2, 6)):
                self.page.keyboard.press("Backspace")
                time.sleep(random.uniform(0.03, 0.08))
        time.sleep(random.uniform(0.08, 0.28))

    def _maybe_typo(self, ch: str) -> None:
        if random.random() > self.typo_rate:
            return
        if ch.isspace() or ch in "\n\t":
            return
        if "a" <= ch.lower() <= "z":
            self.page.keyboard.type(
                random.choice("asdfghjklqwertyuiopzxcvbnm"),
                delay=random.randint(25, 90),
            )
        else:
            self.page.keyboard.type(
                random.choice("的一是了我不在人有"),
                delay=random.randint(35, 110),
            )
        time.sleep(random.uniform(0.07, 0.35) * self._tempo)
        # 发现错误的时间也随机
        if random.random() < 0.15:
            time.sleep(random.uniform(0.2, 0.6))
        self.page.keyboard.press("Backspace")
        time.sleep(random.uniform(0.04, 0.2))

    def _type_chars(self, text: str) -> None:
        burst_left = random.randint(3, 16)
        # 本段打字局部速度
        local_tempo = self._tempo * random.uniform(0.88, 1.15)

        for i, ch in enumerate(text):
            if ch in "，。！？、；：\n…—）】」\"'”’" and random.random() < (
                0.3 + 0.35 * self._patience
            ):
                time.sleep(random.uniform(0.15, 0.85) * local_tempo)
            elif ch in " 　" and random.random() < 0.18:
                time.sleep(random.uniform(0.08, 0.45))
            elif burst_left <= 0:
                if random.random() < 0.4 * self.realism * self.randomness:
                    time.sleep(random.uniform(0.22, 1.1) * local_tempo)
                burst_left = random.randint(4, 18)
                if self.mouse_wander and random.random() < 0.1 + 0.15 * self._fidgety:
                    self.wander(self._last_mouse)

            self._maybe_typo(ch)

            delay = _pick_range(self.type_delay) * local_tempo
            if ord(ch) > 127:
                delay *= random.uniform(1.05, 1.5)
            delay *= 1.0 + min(0.4, self._chars_typed / 700.0)
            # 连打时忽快忽慢
            if burst_left > 6:
                delay *= random.uniform(0.7, 1.05)
            else:
                delay *= random.uniform(0.9, 1.25)
            delay *= random.uniform(0.9, 1.1)  # 每键微抖动

            self.page.keyboard.type(ch, delay=max(10, int(delay)))
            self._chars_typed += 1
            burst_left -= 1

        self.pause("think")
        if self._likes_recheck and random.random() < 0.55:
            self.pause("read")
            if self.read_scroll and random.random() < 0.4:
                self.scroll_a_bit(direction=random.choice(["down", "up"]))

    def type_text(self, locator: Locator, text: str, *, clear: bool = True) -> None:
        locator.wait_for(state="visible", timeout=30000)
        try:
            locator.scroll_into_view_if_needed(timeout=5000)
        except Exception:
            pass
        # 点输入框前有时先逛一下页面
        if random.random() < 0.2 * self._fidgety:
            self.maybe_fidget()
        self.click(locator)
        if clear:
            self._clear_field()
        if random.random() < 0.5 + 0.3 * self._careful:
            self.pause("hesitate")
        else:
            time.sleep(random.uniform(0.05, 0.25))
        self._type_chars(text)

    def type_append(self, locator: Locator, text: str) -> None:
        locator.wait_for(state="visible", timeout=30000)
        self.click(locator)
        try:
            # 到末尾方式随机
            if random.random() < 0.6:
                self.page.keyboard.press("Meta+ArrowDown")
            else:
                for _ in range(random.randint(1, 3)):
                    self.page.keyboard.press("End")
                    time.sleep(random.uniform(0.03, 0.08))
            time.sleep(random.uniform(0.05, 0.18))
        except Exception:
            pass
        if random.random() < 0.4:
            self.pause("hesitate")
        self._type_chars(text)
        self._verify_field_text(locator, text, append=True)

    def enter_text(self, locator: Locator, text: str, *, clear: bool = True) -> None:
        if self.text_input_mode == "paste":
            self.paste_text(locator, text, clear=clear)
        else:
            self.type_text(locator, text, clear=clear)
        self._verify_field_text(locator, text, append=not clear)

    @staticmethod
    def _normalized_field_text(value: str) -> str:
        return str(value or "").replace("\u200b", "").replace("\r\n", "\n").replace("\r", "\n")

    def _verify_field_text(
        self,
        locator: Locator,
        expected: str,
        *,
        append: bool,
    ) -> None:
        """Fail closed when the page did not retain the intended text."""
        try:
            tag = (locator.evaluate("element => element.tagName") or "").lower()
            if tag in {"input", "textarea"}:
                actual = locator.input_value()
            else:
                actual = locator.inner_text()
        except Exception as exc:
            raise RuntimeError(f"无法核对输入结果: {exc}") from exc
        actual = self._normalized_field_text(actual)
        expected = self._normalized_field_text(expected)
        matched = actual.endswith(expected) if append else actual == expected
        if not matched:
            raise RuntimeError("页面中的文字与预期不一致，已停止后续发布步骤")

    def paste_text(self, locator: Locator, text: str, *, clear: bool = True) -> None:
        locator.wait_for(state="visible", timeout=30000)
        self.click(locator)
        if clear:
            self._clear_field()
        self.pause("think")
        self.page.keyboard.insert_text(text)
        self.pause("read")

    def set_input_files(self, file_input: Locator, paths: Iterable[str]) -> None:
        paths = list(paths)
        if not paths:
            raise ValueError("没有可上传的文件")
        self.pause("step")
        if random.random() < 0.55:
            self.pause("hesitate")
        if random.random() < 0.3 * self._fidgety:
            self.maybe_fidget()
        file_input.set_input_files(paths)
        self.pause("upload")
        # 上传后随机：干等 / 晃鼠标 / 小滚
        r = random.random()
        if r < 0.35:
            self.wander()
            self.pause("read")
        elif r < 0.6:
            self.pause("read")
        elif self.read_scroll:
            self.scroll_a_bit(direction="down")

    def scroll_a_bit(self, direction: str = "down") -> None:
        amount = random.randint(60, 480)
        if direction == "up":
            amount = -amount
        # 有时一次滚完，有时拆段
        if random.random() < 0.55:
            chunks = [amount]
        else:
            chunks = []
            left = amount
            while abs(left) > 0:
                step = int(math.copysign(random.randint(30, 140), left))
                if abs(step) > abs(left):
                    step = left
                chunks.append(step)
                left -= step
        for step in chunks:
            self.page.mouse.wheel(0, step)
            time.sleep(random.uniform(0.04, 0.22) * self._tempo)
        time.sleep(random.uniform(0.1, 0.55))
