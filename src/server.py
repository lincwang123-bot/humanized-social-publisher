"""可视化面板：内容库（日期/平台/时分-期数）+ inbox + 三平台按日排期。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.accounts import list_accounts, resolve_account
from src.content_loader import (
    _norm_platform,
    build_dedupe_key,
    import_packages_to_inbox,
    list_packages,
    load_post,
    plan_sequential_dates,
    validate_media_for_platform,
    write_sample_package,
)
from src.job_store import DuplicateJobError, JobStore
from src.library import (
    is_library_root,
    library_summary,
    materialize_many,
    scan_library,
)
from src.publishers import PLATFORM_LABELS, SUPPORTED_PLATFORMS
from src.scheduler import Scheduler

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"


def load_config() -> dict:
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def inbox_path(cfg: dict) -> Path:
    rel = (cfg.get("paths") or {}).get("inbox") or "inbox"
    p = Path(rel)
    return p if p.is_absolute() else (ROOT / p)


def data_path(cfg: dict) -> Path:
    rel = (cfg.get("paths") or {}).get("data") or "storage/data"
    p = Path(rel)
    return p if p.is_absolute() else (ROOT / p)


def library_path(cfg: dict) -> Optional[Path]:
    rel = (cfg.get("paths") or {}).get("library")
    if not rel:
        return None
    p = Path(rel).expanduser()
    return p if p.is_absolute() else (ROOT / p)


cfg0 = load_config()
store = JobStore(data_path(cfg0) / "jobs.db")
scheduler = Scheduler(root=ROOT, config=cfg0, store=store, config_loader=load_config)

app = FastAPI(title="auto-distribute", version="0.5.0")


@app.on_event("startup")
def _startup():
    scheduler.start()


@app.on_event("shutdown")
def _shutdown():
    scheduler.stop()


ui_dir = ROOT / "ui"
ui_dir.mkdir(exist_ok=True)
if (ui_dir / "static").exists():
    app.mount("/static", StaticFiles(directory=str(ui_dir / "static")), name="static")


class EnqueueBody(BaseModel):
    package_id: str
    platforms: Optional[List[str]] = None
    account_key: Optional[str] = Field(None, description="抖音具体账号配置键；双账号时必填")
    schedule_at: Optional[str] = Field(None, description="ISO 本地时间；空=尽快排队")
    auto_publish: bool = False


class SampleBody(BaseModel):
    name: str = "sample-xhs"
    platform: str = "xhs"


class ImportPathBody(BaseModel):
    path: str = Field(..., description="内容库根 / 发布包 / post.json")
    copy_files: bool = Field(True, alias="copy")
    platforms: Optional[List[str]] = None
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    only_ready: bool = True

    model_config = {"populate_by_name": True}


class ScheduleBatchBody(BaseModel):
    package_ids: Optional[List[str]] = None
    path: Optional[str] = None
    copy_files: bool = Field(True, alias="copy")
    platforms: Optional[List[str]] = None
    account_key: Optional[str] = Field(None, description="抖音具体账号配置键；双账号时必填")
    start_date: Optional[str] = Field(None, description="顺序排期起始日；内容库默认用包内日期")
    time_of_day: str = "10:30"
    interval_days: int = Field(1, ge=1, le=30)
    auto_publish: bool = False
    sort: str = "name"
    # 内容库专用
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    only_ready: bool = True
    use_native_schedule: bool = Field(
        True,
        description="内容库：True=用 publishDate+publishTime；False=按 start_date 重排",
    )

    model_config = {"populate_by_name": True}


class LibraryScheduleBody(BaseModel):
    path: Optional[str] = Field(None, description="内容库根；空则用 config.paths.library")
    platforms: Optional[List[str]] = None
    account_key: Optional[str] = Field(None, description="抖音具体账号配置键；双账号时必填")
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    only_ready: bool = True
    auto_publish: bool = False
    use_native_schedule: bool = True
    start_date: Optional[str] = None
    time_of_day: str = "12:00"
    interval_days: int = 1


def _normalize_platforms(plats: List[str]) -> List[str]:
    out = []
    for p in plats:
        n = _norm_platform(p)
        if n and n not in out:
            out.append(n)
    return out


def _enqueue_one(
    *,
    config: dict,
    package_id: str,
    package_dir: Path,
    post: dict,
    platforms: List[str],
    schedule_at: Optional[str],
    auto_publish: bool,
    account_key: Optional[str] = None,
) -> List[Dict[str, Any]]:
    job_ids = []
    for plat in platforms:
        requested_account = (
            account_key or post.get("account_key") or (post.get("account_keys") or {}).get(plat)
        )
        ok_m, reason = validate_media_for_platform(post, plat)
        if not ok_m:
            # 小红书有图也可
            if not (plat == "xhs" and (post.get("images") or [])):
                raise HTTPException(400, f"[{package_id}/{plat}] {reason}")
        if plat not in SUPPORTED_PLATFORMS:
            raise HTTPException(400, f"不支持的平台: {plat}")
        try:
            account = resolve_account(
                config,
                plat,
                requested_account,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        dedupe_key = build_dedupe_key(post, plat, account["key"])
        try:
            jid = store.add_job(
                package_id=post.get("id") or package_id,
                package_dir=str(package_dir),
                platform=plat,
                account_key=account["key"],
                title=post.get("title") or "",
                schedule_at=schedule_at,
                auto_publish=auto_publish,
                dedupe_key=dedupe_key,
            )
        except DuplicateJobError as exc:
            raise HTTPException(409, str(exc)) from exc
        job_ids.append(
            {
                "job_id": jid,
                "platform": plat,
                "label": PLATFORM_LABELS.get(plat, plat),
                "account_key": account["key"],
                "account_label": account["label"],
                "package_id": package_id,
                "schedule_at": schedule_at,
            }
        )
    return job_ids


def _slim_package(p: dict) -> dict:
    return {
        "id": p.get("id"),
        "dir": p.get("dir"),
        "valid": p.get("valid", True),
        "error": p.get("error"),
        "title": p.get("title"),
        "body_preview": (p.get("body") or "")[:160],
        "tags": p.get("tags") or [],
        "platforms": p.get("platforms") or ([p["platform"]] if p.get("platform") else []),
        "platform": p.get("platform"),
        "images": len(p.get("images") or [])
        if not isinstance(p.get("images"), int)
        else p.get("images"),
        "videos": len(p.get("videos") or [])
        if not isinstance(p.get("videos"), int)
        else p.get("videos"),
        "image_names": [Path(x).name for x in (p.get("images") or [])[:8]]
        if p.get("images") and isinstance(p.get("images"), list)
        else [],
        "video_names": [Path(x).name for x in (p.get("videos") or [])[:4]]
        if p.get("videos") and isinstance(p.get("videos"), list)
        else [],
        "schedule_at": p.get("schedule_at"),
        "publish_date": p.get("publish_date"),
        "publish_time": p.get("publish_time"),
        "note": p.get("note"),
        "mtime": p.get("mtime"),
        "source": p.get("source"),
        "series": p.get("series"),
        "episode": p.get("episode"),
        "folder_name": p.get("folder_name"),
    }


def _resolve_library_root(path: Optional[str], cfg: dict) -> Path:
    if path:
        p = Path(path).expanduser().resolve()
    else:
        lib = library_path(cfg)
        if not lib:
            raise HTTPException(
                400,
                "请提供 path，或在 config.yaml paths.library 配置内容库根目录",
            )
        p = lib.resolve()
    if not p.exists():
        raise HTTPException(404, f"路径不存在: {p}")
    return p


def _schedule_library_items(
    items: List[dict],
    inbox: Path,
    *,
    config: dict,
    auto_publish: bool,
    account_key: Optional[str],
    use_native_schedule: bool,
    start_date: Optional[str],
    time_of_day: str,
    interval_days: int,
) -> dict:
    ready = [it for it in items if it.get("valid")]
    if not ready:
        raise HTTPException(400, "没有可发条目（缺成片/素材或校验失败）")

    materialized = materialize_many(ready, inbox, only_ready=True)
    ok_mat = [m for m in materialized if m.get("materialized")]
    if not ok_mat:
        raise HTTPException(400, "物化到 inbox 失败")

    # 排期时间
    if use_native_schedule:
        whens = [m.get("schedule_at") for m in ok_mat]
        # 缺省补
        if start_date:
            fallbacks = plan_sequential_dates(
                len(ok_mat),
                start_date=start_date,
                time_of_day=time_of_day,
                interval_days=interval_days,
            )
        else:
            fallbacks = [None] * len(ok_mat)
        for i, w in enumerate(whens):
            if not w:
                whens[i] = fallbacks[i]
    else:
        if not start_date:
            raise HTTPException(400, "use_native_schedule=false 时需要 start_date")
        whens = plan_sequential_dates(
            len(ok_mat),
            start_date=start_date,
            time_of_day=time_of_day,
            interval_days=interval_days,
        )

    all_jobs = []
    plan = []
    for m, when in zip(ok_mat, whens):
        d = Path(m["inbox_dir"])
        post = load_post(d)
        plat = m.get("platform") or post.get("platform")
        plats = [plat] if plat else (post.get("platforms") or [])
        plats = _normalize_platforms([str(x) for x in plats])
        if not plats:
            raise HTTPException(400, f"包 {m.get('id')} 无平台")
        # 单平台条目：只发自己的平台
        jobs = _enqueue_one(
            config=config,
            package_id=post["id"],
            package_dir=d,
            post=post,
            platforms=plats,
            schedule_at=when,
            auto_publish=auto_publish,
            account_key=account_key,
        )
        all_jobs.extend(jobs)
        plan.append(
            {
                "package_id": post["id"],
                "title": post.get("title"),
                "schedule_at": when,
                "platforms": plats,
                "account_key": (jobs[0].get("account_key") if len(jobs) == 1 else account_key),
                "source_dir": m.get("dir"),
                "jobs": jobs,
            }
        )

    return {
        "ok": True,
        "format": "library",
        "materialized": ok_mat,
        "skipped": [m for m in materialized if not m.get("materialized")],
        "plan": plan,
        "jobs": all_jobs,
        "count_packages": len(ok_mat),
        "count_jobs": len(all_jobs),
        "auto_publish": auto_publish,
        "account_key": account_key,
        "tip": (
            f"内容库已按日期排期 {len(ok_mat)} 个包 → {len(all_jobs)} 条任务"
            + ("（自动点发布）" if auto_publish else "（安全模式：只填表）")
        ),
    }


@app.get("/", response_class=HTMLResponse)
def index():
    index_file = ui_dir / "index.html"
    if not index_file.exists():
        return HTMLResponse("<h1>ui/index.html missing</h1>", status_code=500)
    return HTMLResponse(index_file.read_text(encoding="utf-8"))


@app.get("/api/health")
def health():
    cfg = load_config()
    lib = library_path(cfg)
    return {
        "ok": True,
        "version": "0.5.0",
        "inbox": str(inbox_path(cfg)),
        "library": str(lib) if lib else None,
        "scheduler": scheduler.status(),
        "safety": cfg.get("safety"),
        "human": cfg.get("human"),
        "browser_mode": (cfg.get("browser") or {}).get("mode"),
        "platforms": [{"id": p, "label": PLATFORM_LABELS.get(p, p)} for p in SUPPORTED_PLATFORMS],
        "accounts": list_accounts(cfg),
        "today_counts": {p: store.count_today(p) for p in SUPPORTED_PLATFORMS},
        "today_counts_by_account": {
            a["key"]: store.count_today(a["platform"], a["key"]) for a in list_accounts(cfg)
        },
        "content_format": "library: YYYY-MM-DD/平台/HH-MM-NNN-标题/",
    }


@app.get("/api/library")
def api_library(
    path: Optional[str] = None,
    platforms: Optional[str] = Query(None, description="逗号分隔: xhs,douyin,channels"),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    only_ready: bool = False,
):
    """扫描内容库（你的自媒体目录格式）。"""
    cfg = load_config()
    root = _resolve_library_root(path, cfg)
    plats = None
    if platforms:
        plats = _normalize_platforms([x.strip() for x in platforms.split(",") if x.strip()])
    try:
        items = scan_library(
            root,
            platforms=plats,
            date_from=date_from,
            date_to=date_to,
            only_ready=only_ready,
        )
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    summary = library_summary(items)
    return {
        "ok": True,
        "root": str(root),
        "summary": summary,
        "items": [_slim_package(it) for it in items],
    }


@app.post("/api/library/schedule")
def api_library_schedule(body: LibraryScheduleBody):
    """内容库：扫描 → 物化 inbox → 按包内日期时间入队。"""
    cfg = load_config()
    root = _resolve_library_root(body.path, cfg)
    if not is_library_root(root):
        raise HTTPException(
            400,
            f"路径不是内容库格式（需要 YYYY-MM-DD/小红书|抖音|视频号/...）: {root}",
        )
    plats = _normalize_platforms(body.platforms) if body.platforms else None
    try:
        items = scan_library(
            root,
            platforms=plats,
            date_from=body.date_from,
            date_to=body.date_to,
            only_ready=body.only_ready,
        )
    except Exception as e:
        raise HTTPException(400, str(e))
    return _schedule_library_items(
        items,
        inbox_path(cfg),
        config=cfg,
        auto_publish=body.auto_publish,
        account_key=body.account_key,
        use_native_schedule=body.use_native_schedule,
        start_date=body.start_date,
        time_of_day=body.time_of_day,
        interval_days=body.interval_days,
    )


@app.get("/api/packages")
def packages():
    cfg = load_config()
    items = list_packages(inbox_path(cfg))
    return {"inbox": str(inbox_path(cfg)), "packages": [_slim_package(p) for p in items]}


@app.get("/api/packages/{package_id}")
def package_detail(package_id: str):
    cfg = load_config()
    d = inbox_path(cfg) / package_id
    if not d.is_dir():
        raise HTTPException(404, "package not found")
    try:
        post = load_post(d)
    except Exception as e:
        raise HTTPException(400, str(e))
    post["images"] = [Path(x).name for x in post.get("images") or []]
    post["videos"] = [Path(x).name for x in post.get("videos") or []]
    return post


@app.post("/api/import-path")
def import_path(body: ImportPathBody):
    """导入路径：自动识别内容库 or 旧版 post.json 包。"""
    cfg = load_config()
    src = Path(body.path).expanduser().resolve()
    if not src.exists():
        raise HTTPException(404, f"路径不存在: {src}")

    # 内容库格式
    if is_library_root(src):
        plats = _normalize_platforms(body.platforms) if body.platforms else None
        try:
            items = scan_library(
                src,
                platforms=plats,
                date_from=body.date_from,
                date_to=body.date_to,
                only_ready=body.only_ready,
            )
        except Exception as e:
            raise HTTPException(400, str(e))
        results = materialize_many(items, inbox_path(cfg), only_ready=body.only_ready)
        ok_n = sum(1 for r in results if r.get("materialized"))
        return {
            "ok": True,
            "format": "library",
            "imported": results,
            "summary": library_summary(items),
            "count": len(results),
            "ok_count": ok_n,
            "tip": f"内容库已导入 {ok_n}/{len(results)} 个可发包装入 inbox",
        }

    # 旧版单包 / 多包
    try:
        results = import_packages_to_inbox(src, inbox_path(cfg), copy=body.copy_files)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))
    ok_n = sum(1 for r in results if r.get("ok"))
    return {
        "ok": True,
        "format": "package",
        "imported": results,
        "count": len(results),
        "ok_count": ok_n,
        "tip": f"已处理 {len(results)} 个包，成功 {ok_n} 个 → inbox",
    }


@app.post("/api/enqueue")
def enqueue(body: EnqueueBody):
    cfg = load_config()
    d = inbox_path(cfg) / body.package_id
    if not d.is_dir():
        raise HTTPException(404, f"inbox 中没有包: {body.package_id}")
    try:
        post = load_post(d)
    except Exception as e:
        raise HTTPException(400, str(e))

    plats = body.platforms or post.get("platforms") or []
    if not plats and post.get("platform"):
        plats = [post["platform"]]
    plats = _normalize_platforms([str(x) for x in plats])
    if not plats:
        raise HTTPException(400, "请指定 platform：xhs / douyin / channels（视频号）")

    schedule = body.schedule_at or post.get("schedule_at")
    try:
        job_ids = _enqueue_one(
            config=cfg,
            package_id=post["id"],
            package_dir=d,
            post=post,
            platforms=plats,
            schedule_at=schedule,
            auto_publish=body.auto_publish,
            account_key=body.account_key,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, str(e))

    return {
        "ok": True,
        "jobs": job_ids,
        "schedule_at": schedule,
        "auto_publish": body.auto_publish,
        "account_key": body.account_key,
        "tip": (
            "已勾选自动点发布：到点后台会尝试最终提交（受配置日限额约束）"
            if body.auto_publish
            else "安全模式：到点只自动填表，最终提交需人工确认"
        ),
    }


@app.post("/api/schedule-batch")
def schedule_batch(body: ScheduleBatchBody):
    """路径/包列表排期；内容库自动按包内日期时间。"""
    cfg = load_config()
    inbox = inbox_path(cfg)

    # 路径是内容库 → 走 library 流程
    if body.path:
        src = Path(body.path).expanduser().resolve()
        if src.exists() and is_library_root(src):
            plats = _normalize_platforms(body.platforms) if body.platforms else None
            try:
                items = scan_library(
                    src,
                    platforms=plats,
                    date_from=body.date_from,
                    date_to=body.date_to,
                    only_ready=body.only_ready,
                )
            except Exception as e:
                raise HTTPException(400, str(e))
            return _schedule_library_items(
                items,
                inbox,
                config=cfg,
                auto_publish=body.auto_publish,
                account_key=body.account_key,
                use_native_schedule=body.use_native_schedule,
                start_date=body.start_date,
                time_of_day=body.time_of_day or "12:00",
                interval_days=body.interval_days,
            )

    package_ids: List[str] = list(body.package_ids or [])
    imported = []

    if body.path:
        try:
            imported = import_packages_to_inbox(
                Path(body.path).expanduser(), inbox, copy=body.copy_files
            )
        except FileNotFoundError as e:
            raise HTTPException(404, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        for r in imported:
            if r.get("ok") and r.get("id") and r["id"] not in package_ids:
                package_ids.append(r["id"])

    if not package_ids:
        raise HTTPException(400, "请提供 package_ids 或 path")

    posts = []
    for pid in package_ids:
        d = inbox / pid
        if not d.is_dir():
            raise HTTPException(404, f"inbox 中没有包: {pid}")
        try:
            post = load_post(d)
        except Exception as e:
            raise HTTPException(400, f"{pid}: {e}")
        posts.append((d, post))

    # 若包内自带 schedule_at 且 use_native
    native = body.use_native_schedule and all(p.get("schedule_at") for _, p in posts)
    if native:
        posts.sort(key=lambda x: x[1].get("schedule_at") or "")
        whens = [p.get("schedule_at") for _, p in posts]
    else:
        if body.sort == "mtime":
            posts.sort(key=lambda x: Path(x[0]).stat().st_mtime)
        elif body.sort == "title":
            posts.sort(key=lambda x: x[1].get("title") or x[1]["id"])
        else:
            posts.sort(key=lambda x: x[1]["id"])
        if not body.start_date:
            raise HTTPException(400, "需要 start_date（或包内带 schedule_at）")
        try:
            whens = plan_sequential_dates(
                len(posts),
                start_date=body.start_date,
                time_of_day=body.time_of_day,
                interval_days=body.interval_days,
            )
        except Exception as e:
            raise HTTPException(400, f"日期参数无效: {e}")

    all_jobs = []
    plan = []
    for (d, post), when in zip(posts, whens):
        if body.platforms:
            plats = _normalize_platforms(body.platforms)
        else:
            plats = post.get("platforms") or []
            if not plats and post.get("platform"):
                plats = [post["platform"]]
            plats = _normalize_platforms([str(x) for x in plats])
        if not plats:
            raise HTTPException(
                400,
                f"包 {post['id']} 未指定平台，请在面板勾选平台或写进 post.json",
            )
        jobs = _enqueue_one(
            config=cfg,
            package_id=post["id"],
            package_dir=d,
            post=post,
            platforms=plats,
            schedule_at=when,
            auto_publish=body.auto_publish,
            account_key=body.account_key,
        )
        all_jobs.extend(jobs)
        plan.append(
            {
                "package_id": post["id"],
                "title": post.get("title"),
                "schedule_at": when,
                "platforms": plats,
                "account_key": (jobs[0].get("account_key") if len(jobs) == 1 else body.account_key),
                "jobs": jobs,
            }
        )

    return {
        "ok": True,
        "format": "package",
        "imported": imported,
        "plan": plan,
        "jobs": all_jobs,
        "count_packages": len(posts),
        "count_jobs": len(all_jobs),
        "auto_publish": body.auto_publish,
        "account_key": body.account_key,
        "tip": (
            f"已按日期排期 {len(posts)} 个包 → {len(all_jobs)} 条任务"
            + ("（自动点发布）" if body.auto_publish else "（安全模式：只填表）")
        ),
    }


@app.get("/api/jobs")
def jobs():
    return {"jobs": store.list_jobs(200), "scheduler": scheduler.status()}


@app.post("/api/jobs/{job_id}/cancel")
def cancel(job_id: int):
    if not store.cancel_job(job_id):
        raise HTTPException(400, "无法取消（可能已在运行或已结束）")
    return {"ok": True}


@app.post("/api/sample")
def sample(body: SampleBody):
    cfg = load_config()
    plat = _norm_platform(body.platform) or "xhs"
    path = write_sample_package(inbox_path(cfg), body.name, platform=plat)
    return {"ok": True, "dir": str(path), "platform": plat}


def main():
    import uvicorn

    cfg = load_config()
    ui = cfg.get("ui") or {}
    host = ui.get("host") or "127.0.0.1"
    port = int(ui.get("port") or 8765)
    print(f"Dashboard: http://{host}:{port}")
    print(f"Inbox: {inbox_path(cfg)}")
    lib = library_path(cfg)
    if lib:
        print(f"Library: {lib}")
    print(f"Platforms: {', '.join(SUPPORTED_PLATFORMS)}")
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
