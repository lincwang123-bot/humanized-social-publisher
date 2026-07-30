"""Background scheduler: execute due jobs serially with configured limits."""

from __future__ import annotations

import random
import threading
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from src.accounts import resolve_account
from src.content_loader import archive_package, load_post
from src.job_store import JobStore
from src.publishers.channels import publish_channels
from src.publishers.douyin import publish_douyin
from src.publishers.xhs import publish_xhs


class Scheduler:
    def __init__(
        self,
        *,
        root: Path,
        config: Dict[str, Any],
        store: JobStore,
        config_loader: Callable[[], Dict[str, Any]],
    ):
        self.root = root
        self.config = config
        self.store = store
        self.config_loader = config_loader
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._busy = False
        self.last_error: Optional[str] = None
        self.last_message: str = "idle"

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="publisher-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def busy(self) -> bool:
        return self._busy

    def status(self) -> Dict[str, Any]:
        return {
            "busy": self._busy,
            "message": self.last_message,
            "last_error": self.last_error,
            "alive": bool(self._thread and self._thread.is_alive()),
        }

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.config = self.config_loader()
                jobs = self.store.claim_due_jobs()
                if not jobs:
                    self.last_message = "idle"
                    self._stop.wait(5)
                    continue
                self._run_job(jobs[0])
                human = self.config.get("human") or {}
                lo, hi = (human.get("between_jobs_sec") or [180, 600])[:2]
                wait = random.uniform(float(lo), float(hi))
                self.last_message = f"任务间隔 {int(wait)}s"
                self._stop.wait(wait)
            except Exception as e:
                self.last_error = str(e)
                self.last_message = f"scheduler error: {e}"
                self._stop.wait(10)

    def _defer_job(self, job_id: int, minutes: int, reason: str) -> None:
        when = (datetime.now() + timedelta(minutes=minutes)).isoformat(timespec="seconds")
        with self.store._lock, self.store._conn() as con:
            con.execute(
                """
                UPDATE jobs SET status='scheduled', schedule_at=?, updated_at=?,
                  started_at=NULL, error=?
                WHERE id=?
                """,
                (when, datetime.now().isoformat(timespec="seconds"), reason, job_id),
            )
        self.last_message = f"延期 {minutes} 分钟: {reason}"

    def _run_job(self, job: Dict[str, Any]) -> None:
        self._busy = True
        job_id = int(job["id"])
        platform = job["platform"]
        account_key = job.get("account_key")
        package_dir = Path(job["package_dir"])
        package_id = job["package_id"]
        dedupe_key = job.get("dedupe_key")
        auto_publish = bool(job["auto_publish"])
        self.last_message = f"running job #{job_id} {platform}/{account_key or '-'} {package_id}"

        try:
            cfg = self.config_loader()
            account = resolve_account(cfg, platform, account_key)
            account_key = account["key"]
            safety = cfg.get("safety") or {}
            if self.store.was_published_recently(
                dedupe_key,
                hours=int(safety.get("dedupe_window_hours") or 72),
            ):
                self.store.skip_job(
                    job_id,
                    "同一内容、平台和账号已在去重窗口内发布，任务已跳过",
                )
                self.last_message = f"job #{job_id} skipped: duplicate"
                return
            ok_gate, reason = self.store.can_publish_now(platform, safety, account_key)
            if not ok_gate:
                self._defer_job(job_id, 30, f"安全策略拦截: {reason}")
                return

            if not package_dir.is_dir():
                self.store.finish_job(job_id, ok=False, error=f"包目录不存在: {package_dir}")
                return

            post = load_post(package_dir)
            post["platform"] = platform
            post["account_key"] = account_key

            cfg = dict(cfg)
            cfg["safety"] = dict(cfg.get("safety") or {})
            if auto_publish:
                cfg["safety"]["require_manual_confirm"] = False
            else:
                cfg["safety"]["require_manual_confirm"] = True
                cfg["safety"]["manual_confirm_timeout_sec"] = int(
                    safety.get("manual_confirm_timeout_sec") or 120
                )

            if platform == "xhs":
                result = publish_xhs(cfg, post, account_key=account_key)
            elif platform == "douyin":
                result = publish_douyin(cfg, post, account_key=account_key)
            elif platform == "channels":
                result = publish_channels(cfg, post, account_key=account_key)
            else:
                raise ValueError(f"未知平台: {platform}")

            ok = bool(result.get("ok"))
            paths = cfg.get("paths") or {}
            published = self.root / (paths.get("published") or "outbox/published")
            failed = self.root / (paths.get("failed") or "outbox/failed")
            platforms = post.get("platforms") or [platform]

            if len(platforms) <= 1:
                try:
                    archive_package(package_dir, published if ok else failed, ok)
                    result["archived"] = True
                except Exception as e:
                    result["archive_error"] = str(e)

            # 仅「自动点发布成功」计入今日配额
            self.store.finish_job(
                job_id,
                ok=ok,
                result=result,
                error=None if ok else str(result.get("note") or "failed"),
                platform=platform if (ok and auto_publish) else None,
                account_key=account_key if (ok and auto_publish) else None,
                package_id=package_id,
                dedupe_key=dedupe_key,
            )
            self.last_message = f"job #{job_id} {account_key} done ok={ok} auto={auto_publish}"
        except Exception as e:
            self.last_error = traceback.format_exc()
            self.store.finish_job(job_id, ok=False, error=str(e))
            self.last_message = f"job #{job_id} failed: {e}"
        finally:
            self._busy = False
