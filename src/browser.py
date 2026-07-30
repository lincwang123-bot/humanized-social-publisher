"""Browser sessions with isolated profiles and one-task-per-platform locking."""

from __future__ import annotations

import fcntl
import time
from pathlib import Path
from typing import IO, Any, Dict, Optional

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def ensure_dir(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


class BrowserSession:
    def __init__(self, account_key: str, config: Dict[str, Any]):
        self.account_key = account_key
        self.config = config
        self._pw: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self._cdp = False
        self._platform_lock: Optional[IO[str]] = None
        self._last_navigation_url = ""
        self._last_navigation_at = 0.0
        self._refreshes = 0

        acc = config["accounts"][account_key]
        self.platform = str(acc.get("platform") or account_key)
        root = project_root()
        raw_profile = Path(acc["profile_dir"]).expanduser()
        self.profile_dir = ensure_dir(
            raw_profile.resolve() if raw_profile.is_absolute() else (root / raw_profile).resolve()
        )
        self.home_url = acc["home_url"]
        self.publish_url = acc.get("publish_url") or self.home_url

        bcfg = config.get("browser", {})
        self.headless = bool(bcfg.get("headless", False))
        self.slow_mo = int(bcfg.get("slow_mo_ms", 80))
        vp = bcfg.get("viewport") or {"width": 1440, "height": 900}
        self.viewport = {"width": int(vp["width"]), "height": int(vp["height"])}
        self.locale = bcfg.get("locale", "zh-CN")
        self.timezone_id = bcfg.get("timezone_id", "Asia/Shanghai")
        # mode: profile（推荐，独立本地档案）| cdp（高级兼容模式）
        self.mode = (bcfg.get("mode") or "profile").lower()
        self.cdp_url = bcfg.get("cdp_url") or "http://127.0.0.1:9222"
        self.channel = bcfg.get("channel")  # e.g. "chrome" for system Chrome channel
        # 可选择系统 Chrome 渠道，但仍应使用本项目独立 profile_dir。
        self.use_system_chrome = bool(bcfg.get("use_system_chrome") or acc.get("use_system_chrome"))
        self.launch_args = list(bcfg.get("launch_args") or [])
        self.navigation_cooldown_sec = float(bcfg.get("navigation_cooldown_sec") or 8)
        self.max_refreshes_per_session = int(bcfg.get("max_refreshes_per_session") or 2)

    def __enter__(self) -> "BrowserSession":
        self._acquire_platform_lock()
        try:
            self._pw = sync_playwright().start()
            if self.mode == "cdp":
                self._connect_cdp()
            else:
                self._launch_profile()
            return self
        except Exception:
            if self.context:
                try:
                    self.context.close()
                except Exception:
                    pass
            if self._pw:
                try:
                    self._pw.stop()
                except Exception:
                    pass
            self._release_platform_lock()
            raise

    def _acquire_platform_lock(self) -> None:
        lock_dir = ensure_dir(project_root() / "storage" / "locks")
        lock_path = lock_dir / f"{self.platform}.lock"
        lock_file = lock_path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            lock_file.close()
            raise RuntimeError(
                f"{self.platform} 已有浏览器任务在运行；为避免两个账号同时操作，当前任务已停止"
            ) from exc
        lock_file.seek(0)
        lock_file.truncate()
        lock_file.write(self.account_key)
        lock_file.flush()
        self._platform_lock = lock_file

    def _release_platform_lock(self) -> None:
        if not self._platform_lock:
            return
        try:
            fcntl.flock(self._platform_lock.fileno(), fcntl.LOCK_UN)
        finally:
            self._platform_lock.close()
            self._platform_lock = None

    def _connect_cdp(self) -> None:
        assert self._pw is not None
        self._cdp = True
        try:
            self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
        except Exception as e:
            raise RuntimeError(
                f"无法附着 Chrome（{self.cdp_url}）。\n"
                "日常 Chrome 的登录态不会自动进自动化浏览器。\n"
                "请先运行:  ./scripts/start-chrome-debug.sh\n"
                f"原始错误: {e}"
            ) from e
        # CDP 模式使用目标浏览器的已有上下文；仅建议高级用户在本机使用。
        if self._browser.contexts:
            self.context = self._browser.contexts[0]
        else:
            self.context = self._browser.new_context(
                locale=self.locale,
                timezone_id=self.timezone_id,
                viewport=self.viewport,
            )
        self.page = self.context.new_page()

    def _launch_profile(self) -> None:
        assert self._pw is not None
        kwargs: Dict[str, Any] = dict(
            user_data_dir=str(self.profile_dir),
            headless=self.headless,
            slow_mo=self.slow_mo,
            viewport=self.viewport,
            locale=self.locale,
            timezone_id=self.timezone_id,
            accept_downloads=True,
            args=[
                "--no-first-run",
                "--no-default-browser-check",
                *self.launch_args,
            ],
        )
        # 使用系统 Chrome channel 仅改变浏览器二进制，不共享日常浏览器档案。
        if self.use_system_chrome or self.channel == "chrome":
            kwargs["channel"] = "chrome"
        elif self.channel:
            kwargs["channel"] = self.channel
        self.context = self._pw.chromium.launch_persistent_context(**kwargs)
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if self._cdp:
                # 只断开连接，尽量不关你的日常 Chrome
                if self.page:
                    try:
                        self.page.close()
                    except Exception:
                        pass
                if self._browser:
                    try:
                        self._browser.close()
                    except Exception:
                        pass
            else:
                if self.context:
                    self.context.close()
        finally:
            if self._pw:
                self._pw.stop()
            self._release_platform_lock()

    @staticmethod
    def _normalized_url(url: str) -> str:
        return str(url or "").split("#", 1)[0].rstrip("/")

    def open(self, url: str, *, force: bool = False) -> Page:
        assert self.page is not None
        target = self._normalized_url(url)
        current = self._normalized_url(self.page.url)
        if not force and current == target:
            return self.page
        now = time.monotonic()
        if (
            not force
            and target == self._last_navigation_url
            and now - self._last_navigation_at < self.navigation_cooldown_sec
            and current == target
        ):
            return self.page
        self.page.goto(url, wait_until="domcontentloaded", timeout=90000)
        self._last_navigation_url = target
        self._last_navigation_at = time.monotonic()
        return self.page

    def refresh(self, *, reason: str = "verification") -> Page:
        """Refresh with a strict per-session budget and exponential backoff."""
        assert self.page is not None
        if self._refreshes >= self.max_refreshes_per_session:
            raise RuntimeError(
                f"已达到单次任务刷新上限 {self.max_refreshes_per_session}，"
                f"停止继续刷新（reason={reason}）"
            )
        delay = min(8.0, 1.5 * (2**self._refreshes))
        time.sleep(delay)
        self._refreshes += 1
        self.page.reload(wait_until="domcontentloaded", timeout=90000)
        self._last_navigation_url = self._normalized_url(self.page.url)
        self._last_navigation_at = time.monotonic()
        return self.page

    def screenshot(self, name: str) -> Path:
        assert self.page is not None
        out = ensure_dir(project_root() / "storage" / "screenshots")
        path = out / f"{self.account_key}_{name}.png"
        self.page.screenshot(path=str(path), full_page=False)
        return path
