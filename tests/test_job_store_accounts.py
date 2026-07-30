from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.job_store import DuplicateJobError, JobStore


class JobStoreAccountTests(unittest.TestCase):
    def test_migrates_existing_database_and_persists_account_key(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "jobs.db"
            with sqlite3.connect(db) as con:
                con.execute(
                    """
                    CREATE TABLE jobs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        package_id TEXT NOT NULL,
                        package_dir TEXT NOT NULL,
                        platform TEXT NOT NULL,
                        title TEXT,
                        status TEXT NOT NULL,
                        auto_publish INTEGER NOT NULL DEFAULT 0,
                        schedule_at TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        started_at TEXT,
                        finished_at TEXT,
                        result_json TEXT,
                        error TEXT
                    )
                    """
                )
                con.execute(
                    """
                    CREATE TABLE publish_log (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        platform TEXT NOT NULL,
                        package_id TEXT,
                        created_at TEXT NOT NULL
                    )
                    """
                )

            store = JobStore(db)
            jid = store.add_job(
                package_id="p1",
                package_dir="/tmp/p1",
                platform="douyin",
                account_key="douyin_secondary",
                title="test",
                schedule_at=None,
                auto_publish=False,
            )

            job = store.get_job(jid)
            self.assertEqual(job["account_key"], "douyin_secondary")

            store.finish_job(
                jid,
                ok=True,
                platform="douyin",
                account_key="douyin_secondary",
                package_id="p1",
            )
            self.assertEqual(
                store.count_today("douyin", "douyin_secondary"),
                1,
            )
            self.assertEqual(store.count_today("douyin"), 1)

    def test_blocks_duplicate_active_job_and_recent_publish(self):
        with tempfile.TemporaryDirectory() as td:
            store = JobStore(Path(td) / "jobs.db")
            first = store.add_job(
                package_id="p1",
                package_dir="/tmp/p1",
                platform="douyin",
                account_key="douyin_main",
                title="test",
                schedule_at=None,
                auto_publish=True,
                dedupe_key="same-content",
            )
            with self.assertRaises(DuplicateJobError):
                store.add_job(
                    package_id="p1-copy",
                    package_dir="/tmp/p1-copy",
                    platform="douyin",
                    account_key="douyin_main",
                    title="test",
                    schedule_at=None,
                    auto_publish=True,
                    dedupe_key="same-content",
                )
            store.finish_job(
                first,
                ok=True,
                platform="douyin",
                account_key="douyin_main",
                package_id="p1",
                dedupe_key="same-content",
            )
            self.assertTrue(store.was_published_recently("same-content"))


if __name__ == "__main__":
    unittest.main()
