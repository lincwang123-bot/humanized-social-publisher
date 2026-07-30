"""SQLite 任务队列：待发 / 定时 / 历史。"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class DuplicateJobError(ValueError):
    def __init__(self, dedupe_key: str, existing_job_id: int):
        self.dedupe_key = dedupe_key
        self.existing_job_id = existing_job_id
        super().__init__(f"重复任务已拦截，现有任务 #{existing_job_id}")


class JobStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init()

    @contextmanager
    def _conn(self):
        con = sqlite3.connect(str(self.db_path), check_same_thread=False)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        finally:
            con.close()

    def _init(self) -> None:
        with self._conn() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    package_id TEXT NOT NULL,
                    package_dir TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    account_key TEXT,
                    title TEXT,
                    status TEXT NOT NULL,
                    auto_publish INTEGER NOT NULL DEFAULT 0,
                    schedule_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    result_json TEXT,
                    error TEXT,
                    dedupe_key TEXT
                )
                """
            )
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS publish_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    platform TEXT NOT NULL,
                    account_key TEXT,
                    package_id TEXT,
                    dedupe_key TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._ensure_column(con, "jobs", "account_key", "TEXT")
            self._ensure_column(con, "jobs", "dedupe_key", "TEXT")
            self._ensure_column(con, "publish_log", "account_key", "TEXT")
            self._ensure_column(con, "publish_log", "dedupe_key", "TEXT")
            con.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_active_dedupe
                ON jobs(dedupe_key)
                WHERE dedupe_key IS NOT NULL
                  AND status IN ('queued','scheduled','running')
                """
            )

    @staticmethod
    def _ensure_column(con: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        columns = {
            str(row["name"]) for row in con.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in columns:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def add_job(
        self,
        *,
        package_id: str,
        package_dir: str,
        platform: str,
        title: str,
        schedule_at: Optional[str],
        auto_publish: bool,
        account_key: Optional[str] = None,
        dedupe_key: Optional[str] = None,
    ) -> int:
        now = _now()
        status = "scheduled" if schedule_at else "queued"
        with self._lock, self._conn() as con:
            if dedupe_key:
                existing = con.execute(
                    """
                    SELECT id FROM jobs
                    WHERE dedupe_key=?
                      AND status IN ('queued','scheduled','running')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (dedupe_key,),
                ).fetchone()
                if existing:
                    raise DuplicateJobError(dedupe_key, int(existing["id"]))
            cur = con.execute(
                """
                INSERT INTO jobs
                (package_id, package_dir, platform, account_key, title, status, auto_publish,
                 schedule_at, created_at, updated_at, dedupe_key)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    package_id,
                    package_dir,
                    platform,
                    account_key,
                    title,
                    status,
                    1 if auto_publish else 0,
                    schedule_at,
                    now,
                    now,
                    dedupe_key,
                ),
            )
            return int(cur.lastrowid)

    def list_jobs(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock, self._conn() as con:
            rows = con.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def get_job(self, job_id: int) -> Optional[Dict[str, Any]]:
        with self._lock, self._conn() as con:
            row = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None

    def cancel_job(self, job_id: int) -> bool:
        with self._lock, self._conn() as con:
            cur = con.execute(
                """
                UPDATE jobs SET status='cancelled', updated_at=?
                WHERE id=? AND status IN ('queued','scheduled')
                """,
                (_now(), job_id),
            )
            return cur.rowcount > 0

    def retry_job(
        self,
        job_id: int,
        *,
        schedule_at: Optional[str] = None,
    ) -> bool:
        status = "scheduled" if schedule_at else "queued"
        with self._lock, self._conn() as con:
            cur = con.execute(
                """
                UPDATE jobs
                SET status=?, schedule_at=?, updated_at=?, started_at=NULL,
                    finished_at=NULL, result_json=NULL, error=NULL
                WHERE id=? AND status IN ('failed','cancelled','skipped')
                """,
                (status, schedule_at, _now(), job_id),
            )
            return cur.rowcount > 0

    def claim_due_jobs(self) -> List[Dict[str, Any]]:
        """取出到点任务；同一时间只执行一条，避免会话相互干扰。"""
        now = datetime.now()
        with self._lock, self._conn() as con:
            # 若已有 running，不再 claim
            running = con.execute(
                "SELECT COUNT(*) AS c FROM jobs WHERE status='running'"
            ).fetchone()["c"]
            if running:
                return []

            rows = con.execute(
                """
                SELECT * FROM jobs
                WHERE status='queued'
                   OR (status='scheduled' AND schedule_at IS NOT NULL AND schedule_at <= ?)
                ORDER BY
                  CASE WHEN status='queued' THEN 0 ELSE 1 END,
                  schedule_at IS NULL, schedule_at, id
                LIMIT 1
                """,
                (now.isoformat(timespec="seconds"),),
            ).fetchall()
            out = []
            for r in rows:
                con.execute(
                    """
                    UPDATE jobs SET status='running', started_at=?, updated_at=?
                    WHERE id=? AND status IN ('queued','scheduled')
                    """,
                    (_now(), _now(), r["id"]),
                )
                if con.execute("SELECT changes()").fetchone()[0]:
                    d = dict(r)
                    d["status"] = "running"
                    out.append(d)
            return out

    def finish_job(
        self,
        job_id: int,
        *,
        ok: bool,
        result: Optional[dict] = None,
        error: Optional[str] = None,
        platform: Optional[str] = None,
        account_key: Optional[str] = None,
        package_id: Optional[str] = None,
        dedupe_key: Optional[str] = None,
    ) -> None:
        with self._lock, self._conn() as con:
            if dedupe_key is None:
                row = con.execute("SELECT dedupe_key FROM jobs WHERE id=?", (job_id,)).fetchone()
                dedupe_key = row["dedupe_key"] if row else None
            con.execute(
                """
                UPDATE jobs SET status=?, finished_at=?, updated_at=?,
                  result_json=?, error=?
                WHERE id=?
                """,
                (
                    "done" if ok else "failed",
                    _now(),
                    _now(),
                    json.dumps(result or {}, ensure_ascii=False),
                    error,
                    job_id,
                ),
            )
            if ok and platform:
                con.execute(
                    """
                    INSERT INTO publish_log
                    (platform, account_key, package_id, dedupe_key, created_at)
                    VALUES (?,?,?,?,?)
                    """,
                    (
                        platform,
                        account_key,
                        package_id or "",
                        dedupe_key,
                        _now(),
                    ),
                )

    def skip_job(self, job_id: int, reason: str) -> None:
        with self._lock, self._conn() as con:
            con.execute(
                """
                UPDATE jobs SET status='skipped', finished_at=?, updated_at=?, error=?
                WHERE id=?
                """,
                (_now(), _now(), reason, job_id),
            )

    def was_published_recently(
        self,
        dedupe_key: Optional[str],
        *,
        hours: int = 72,
    ) -> bool:
        if not dedupe_key:
            return False
        cutoff = (datetime.now() - timedelta(hours=max(1, hours))).isoformat(timespec="seconds")
        with self._lock, self._conn() as con:
            row = con.execute(
                """
                SELECT id FROM publish_log
                WHERE dedupe_key=? AND created_at>=?
                ORDER BY id DESC LIMIT 1
                """,
                (dedupe_key, cutoff),
            ).fetchone()
        return row is not None

    def record_publish(
        self,
        *,
        platform: str,
        account_key: Optional[str],
        package_id: str,
        dedupe_key: Optional[str],
    ) -> None:
        with self._lock, self._conn() as con:
            con.execute(
                """
                INSERT INTO publish_log
                (platform, account_key, package_id, dedupe_key, created_at)
                VALUES (?,?,?,?,?)
                """,
                (platform, account_key, package_id, dedupe_key, _now()),
            )

    def count_today(
        self,
        platform: Optional[str] = None,
        account_key: Optional[str] = None,
    ) -> int:
        day = datetime.now().strftime("%Y-%m-%d")
        with self._lock, self._conn() as con:
            if platform and account_key:
                row = con.execute(
                    """
                    SELECT COUNT(*) AS c FROM publish_log
                    WHERE platform=? AND account_key=? AND created_at LIKE ?
                    """,
                    (platform, account_key, day + "%"),
                ).fetchone()
            elif platform:
                row = con.execute(
                    """
                    SELECT COUNT(*) AS c FROM publish_log
                    WHERE platform=? AND created_at LIKE ?
                    """,
                    (platform, day + "%"),
                ).fetchone()
            else:
                row = con.execute(
                    "SELECT COUNT(*) AS c FROM publish_log WHERE created_at LIKE ?",
                    (day + "%",),
                ).fetchone()
            return int(row["c"])

    def last_publish_at(
        self, platform: str, account_key: Optional[str] = None
    ) -> Optional[datetime]:
        with self._lock, self._conn() as con:
            if account_key:
                row = con.execute(
                    """
                    SELECT created_at FROM publish_log
                    WHERE platform=? AND account_key=?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (platform, account_key),
                ).fetchone()
            else:
                row = con.execute(
                    """
                    SELECT created_at FROM publish_log
                    WHERE platform=? ORDER BY id DESC LIMIT 1
                    """,
                    (platform,),
                ).fetchone()
        if not row:
            return None
        try:
            return datetime.fromisoformat(row["created_at"])
        except Exception:
            return None

    def can_publish_now(
        self,
        platform: str,
        safety: dict,
        account_key: Optional[str] = None,
    ) -> tuple[bool, str]:
        max_account_day = int(
            safety.get("max_posts_per_account_per_day") or safety.get("max_posts_per_day") or 1
        )
        if account_key and self.count_today(platform, account_key) >= max_account_day:
            return (
                False,
                f"今日 {account_key} 已达配置上限 {max_account_day} 条",
            )
        if not account_key and self.count_today(platform) >= max_account_day:
            return False, f"今日 {platform} 已达配置上限 {max_account_day} 条"

        max_platform_day = safety.get("max_posts_per_platform_per_day")
        if max_platform_day is not None:
            max_platform_day = int(max_platform_day)
            if self.count_today(platform) >= max_platform_day:
                return (
                    False,
                    f"今日 {platform} 总量已达配置上限 {max_platform_day} 条",
                )

        min_iv = int(safety.get("min_interval_minutes") or 180)
        last = self.last_publish_at(platform, account_key)
        if last:
            delta = datetime.now() - last
            if delta < timedelta(minutes=min_iv):
                left = int((timedelta(minutes=min_iv) - delta).total_seconds() // 60) + 1
                return False, f"距上次发布不足 {min_iv} 分钟，约还需 {left} 分钟"

        cross_iv = int(safety.get("min_interval_between_accounts_minutes") or 0)
        if account_key and cross_iv:
            last_any = self.last_publish_at(platform)
            if last_any:
                delta = datetime.now() - last_any
                if delta < timedelta(minutes=cross_iv):
                    left = int((timedelta(minutes=cross_iv) - delta).total_seconds() // 60) + 1
                    return (
                        False,
                        f"同平台账号切换间隔不足 {cross_iv} 分钟，约还需 {left} 分钟",
                    )

        q0 = safety.get("quiet_hours_start")
        q1 = safety.get("quiet_hours_end")
        if q0 is not None and q1 is not None:
            h = datetime.now().hour
            q0, q1 = int(q0), int(q1)
            in_quiet = (h >= q0 or h < q1) if q0 > q1 else (q0 <= h < q1)
            if in_quiet:
                return False, f"静默时段 {q0}:00–{q1}:00 不执行发布"

        return True, "ok"
