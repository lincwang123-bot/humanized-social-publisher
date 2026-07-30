#!/usr/bin/env python3
"""Agent-friendly local publisher for 小红书、抖音 and 视频号."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from src.accounts import resolve_account
from src.browser import BrowserSession
from src.configuration import (
    PLATFORM_LABELS,
    SUPPORTED_PLATFORMS,
    build_interactive_config,
    doctor,
    ensure_runtime_dirs,
    iter_account_summaries,
    load_config,
    sanitize_check,
    validate_config,
    write_config,
)
from src.content_loader import (
    _norm_platform,
    build_dedupe_key,
    load_post,
    validate_media_for_platform,
)
from src.human import Human
from src.job_store import DuplicateJobError, JobStore
from src.publishers.channels import publish_channels
from src.publishers.douyin import publish_douyin
from src.publishers.xhs import publish_xhs

ROOT = Path(__file__).resolve().parent
console = Console()
PLATFORMS = tuple(SUPPORTED_PLATFORMS)


def _config(args: argparse.Namespace) -> Dict[str, Any]:
    path = Path(args.config)
    try:
        cfg = load_config(path)
    except (FileNotFoundError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    errors = validate_config(cfg)
    if errors:
        raise SystemExit("配置无效：\n- " + "\n- ".join(errors))
    return cfg


def _data_path(cfg: Dict[str, Any]) -> Path:
    raw = str((cfg.get("paths") or {}).get("data") or "storage/data")
    path = Path(raw).expanduser()
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def _post_dir(value: str) -> Path:
    path = Path(value).expanduser()
    path = path.resolve() if path.is_absolute() else (ROOT / path).resolve()
    if not path.is_dir():
        raise SystemExit(f"内容目录不存在: {path}")
    return path


def _resolve_platforms(args_platform: str | None, post: Dict[str, Any]) -> List[str]:
    if args_platform:
        return [_norm_platform(args_platform)]
    platforms = post.get("platforms") or []
    if platforms:
        return [_norm_platform(x) for x in platforms if _norm_platform(x)]
    one = _norm_platform(post.get("platform") or "")
    return [one] if one else []


def _requested_account(
    args: argparse.Namespace,
    post: Dict[str, Any],
    platform: str,
) -> str | None:
    return (
        getattr(args, "account", None)
        or post.get("account_key")
        or (post.get("account_keys") or {}).get(platform)
    )


def cmd_setup(args: argparse.Namespace) -> None:
    path = Path(args.config).expanduser().resolve()
    if path.exists() and not args.force:
        raise SystemExit(f"配置已存在: {path}\n如需覆盖，请先备份并使用 ./run.sh setup --force")
    cfg = build_interactive_config()
    errors = validate_config(cfg)
    if errors:
        raise SystemExit("配置未写入：\n- " + "\n- ".join(errors))
    write_config(path, cfg)
    ensure_runtime_dirs(ROOT, cfg)
    console.print(
        Panel.fit(
            f"本地配置已创建：{path}\n"
            "配置文件和 storage/ 已被 Git 忽略。\n\n"
            "下一步：\n"
            "1. ./run.sh doctor\n"
            "2. ./run.sh accounts\n"
            "3. ./run.sh login 平台 --account 账号键",
            title="首次配置完成",
        )
    )


def cmd_doctor(args: argparse.Namespace) -> None:
    ok, checks = doctor(Path(args.config))
    table = Table(title="环境体检")
    table.add_column("状态", width=8)
    table.add_column("检查项")
    styles = {"ok": "green", "warn": "yellow", "error": "red"}
    labels = {"ok": "OK", "warn": "WARN", "error": "ERROR"}
    for status, message in checks:
        table.add_row(f"[{styles[status]}]{labels[status]}[/]", message)
    console.print(table)
    if not ok:
        raise SystemExit(1)


def cmd_sanitize_check(args: argparse.Namespace) -> None:
    issues = sanitize_check(ROOT)
    if issues:
        console.print("[red]脱敏检查未通过：[/red]")
        for issue in issues:
            console.print(f"- {issue}")
        raise SystemExit(1)
    console.print("[green]脱敏检查通过：未发现登录态、用户绝对路径或常见密钥模式。[/green]")


def cmd_accounts(args: argparse.Namespace) -> None:
    cfg = _config(args)
    table = Table(title="本地账号配置（不显示档案路径）")
    table.add_column("账号键")
    table.add_column("平台")
    table.add_column("显示名称")
    table.add_column("身份校验")
    for account in iter_account_summaries(cfg):
        table.add_row(
            account["key"],
            PLATFORM_LABELS.get(account["platform"], account["platform"]),
            account["label"],
            "已配置" if account["identity_configured"] else "未配置",
        )
    console.print(table)


def cmd_login(args: argparse.Namespace) -> None:
    cfg = _config(args)
    platform = _norm_platform(args.platform)
    try:
        account = resolve_account(cfg, platform, args.account)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    console.print(
        Panel.fit(
            f"平台：{PLATFORM_LABELS.get(platform, platform)}\n"
            f"目标账号：{account['label']} ({account['key']})\n\n"
            "请在打开的独立浏览器窗口中扫码或完成平台要求的验证。\n"
            "本项目不会读取或上传 Cookie，也不会绕过验证码。",
            title="建立本地登录态",
        )
    )
    if platform == "xhs":
        from src.publishers.xhs import wait_for_login_if_needed
    elif platform == "douyin":
        from src.publishers.douyin import wait_for_login_if_needed
    else:
        from src.publishers.channels import wait_for_login_if_needed

    with BrowserSession(account["key"], cfg) as session:
        page = session.open(session.home_url)
        interaction = Human(page, cfg.get("human") or {})
        interaction.pause("read")
        wait_for_login_if_needed(page, interaction, timeout_sec=args.timeout)
        session.open(session.home_url)
        interaction.pause("read")
        screenshot = session.screenshot("login_done")
        console.print(f"[green]本地登录会话已保存。[/green] 诊断截图：{screenshot}")


def _inspect_post(
    post_dir: Path,
    args_platform: str | None = None,
) -> tuple[Dict[str, Any], List[str]]:
    post = load_post(post_dir)
    platforms = _resolve_platforms(args_platform, post)
    if not platforms:
        raise SystemExit("未指定平台：请使用 --platform，或在 post.json 写 platform/platforms")
    errors = []
    for platform in platforms:
        ok, reason = validate_media_for_platform(post, platform)
        if not ok:
            errors.append(f"{platform}: {reason}")
    return post, errors


def cmd_inspect(args: argparse.Namespace) -> None:
    post_dir = _post_dir(args.post)
    post, errors = _inspect_post(post_dir, args.platform)
    payload = {
        "id": post.get("id"),
        "title": post.get("title"),
        "platforms": _resolve_platforms(args.platform, post),
        "account_key": post.get("account_key"),
        "account_keys": post.get("account_keys"),
        "images": [Path(x).name for x in post.get("images") or []],
        "videos": [Path(x).name for x in post.get("videos") or []],
        "cover": Path(post["cover"]).name if post.get("cover") else None,
        "schedule_at": post.get("schedule_at"),
        "errors": errors,
    }
    console.print_json(json.dumps(payload, ensure_ascii=False))
    if errors:
        raise SystemExit(1)


def cmd_publish(args: argparse.Namespace) -> None:
    cfg = _config(args)
    post_dir = _post_dir(args.post)
    post, errors = _inspect_post(post_dir, args.platform)
    if errors:
        raise SystemExit("发布包校验失败：\n- " + "\n- ".join(errors))
    platforms = _resolve_platforms(args.platform, post)

    if args.auto_confirm:
        if not args.acknowledge_risk:
            raise SystemExit(
                "--auto-confirm 必须同时提供 --acknowledge-risk；首次账号接入请保持人工确认"
            )
        cfg.setdefault("safety", {})["require_manual_confirm"] = False

    results = []
    store = JobStore(_data_path(cfg) / "jobs.db")
    for platform in platforms:
        requested = _requested_account(args, post, platform)
        try:
            account = resolve_account(cfg, platform, requested)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        if args.auto_confirm and (cfg.get("safety") or {}).get(
            "require_account_identity_match_for_auto", True
        ):
            if not str(account.get("identity_hint") or "").strip():
                raise SystemExit(f"账号 {account['key']} 未配置 identity_hint，自动发布已拦截")
        dedupe_key = build_dedupe_key(post, platform, account["key"])
        if args.auto_confirm and store.was_published_recently(
            dedupe_key,
            hours=int((cfg.get("safety") or {}).get("dedupe_window_hours") or 72),
        ):
            raise SystemExit(
                f"{platform}/{account['key']} 在去重窗口内已有相同内容发布记录，本次已停止"
            )

        console.print(
            Panel.fit(
                f"平台：{PLATFORM_LABELS.get(platform, platform)}\n"
                f"账号：{account['label']} ({account['key']})\n"
                f"标题：{post.get('title')}\n"
                f"图片：{len(post.get('images') or [])}，"
                f"视频：{len(post.get('videos') or [])}\n"
                f"目录：{post_dir}",
                title="准备发布",
            )
        )
        one = dict(post)
        one["platform"] = platform
        if platform == "xhs":
            result = publish_xhs(cfg, one, account_key=account["key"])
        elif platform == "douyin":
            result = publish_douyin(cfg, one, account_key=account["key"])
        elif platform == "channels":
            result = publish_channels(cfg, one, account_key=account["key"])
        else:
            raise SystemExit(f"不支持的平台: {platform}")
        results.append(result)
        console.print(result)
        if args.auto_confirm and result.get("ok"):
            store.record_publish(
                platform=platform,
                account_key=account["key"],
                package_id=post.get("id") or post_dir.name,
                dedupe_key=dedupe_key,
            )

    if not all(result.get("ok") for result in results):
        raise SystemExit(1)


def _parse_schedule_at(value: str) -> str:
    raw = value.strip().replace(" ", "T")
    try:
        when = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise SystemExit("--at 请使用本地时间 YYYY-MM-DDTHH:MM") from exc
    if when <= datetime.now():
        raise SystemExit("--at 必须是未来时间")
    return when.isoformat(timespec="seconds")


def cmd_schedule(args: argparse.Namespace) -> None:
    cfg = _config(args)
    post_dir = _post_dir(args.post)
    post, errors = _inspect_post(post_dir, args.platform)
    if errors:
        raise SystemExit("发布包校验失败：\n- " + "\n- ".join(errors))
    schedule_at = _parse_schedule_at(args.at)
    store = JobStore(_data_path(cfg) / "jobs.db")
    jobs = []
    for platform in _resolve_platforms(args.platform, post):
        requested = _requested_account(args, post, platform)
        try:
            account = resolve_account(cfg, platform, requested)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        if args.auto_publish and not args.acknowledge_risk:
            raise SystemExit("--auto-publish 必须同时提供 --acknowledge-risk")
        if args.auto_publish and not str(account.get("identity_hint") or "").strip():
            raise SystemExit(f"账号 {account['key']} 未配置 identity_hint，自动发布已拦截")
        dedupe_key = build_dedupe_key(post, platform, account["key"])
        try:
            job_id = store.add_job(
                package_id=post.get("id") or post_dir.name,
                package_dir=str(post_dir),
                platform=platform,
                account_key=account["key"],
                title=post.get("title") or "",
                schedule_at=schedule_at,
                auto_publish=args.auto_publish,
                dedupe_key=dedupe_key,
            )
        except DuplicateJobError as exc:
            raise SystemExit(str(exc)) from exc
        jobs.append(
            {
                "job_id": job_id,
                "platform": platform,
                "account": account["key"],
                "schedule_at": schedule_at,
                "auto_publish": args.auto_publish,
            }
        )
    console.print_json(json.dumps({"queued": jobs}, ensure_ascii=False))
    console.print("启动 ./run-ui.sh 后，后台调度器会执行到点任务。")


def cmd_jobs(args: argparse.Namespace) -> None:
    cfg = _config(args)
    store = JobStore(_data_path(cfg) / "jobs.db")
    console.print_json(
        json.dumps(store.list_jobs(limit=args.limit), ensure_ascii=False, default=str)
    )


def cmd_cancel(args: argparse.Namespace) -> None:
    cfg = _config(args)
    store = JobStore(_data_path(cfg) / "jobs.db")
    if not store.cancel_job(args.job_id):
        raise SystemExit("只能取消 queued 或 scheduled 状态的任务")
    console.print(f"[green]已取消任务 #{args.job_id}[/green]")


def cmd_retry(args: argparse.Namespace) -> None:
    cfg = _config(args)
    store = JobStore(_data_path(cfg) / "jobs.db")
    schedule_at = _parse_schedule_at(args.at) if args.at else None
    if not store.retry_job(args.job_id, schedule_at=schedule_at):
        raise SystemExit("只能重试 failed、cancelled 或 skipped 状态的任务")
    console.print(f"[green]任务 #{args.job_id} 已重新入队[/green]")


def cmd_serve(args: argparse.Namespace) -> None:
    cfg = _config(args)
    import uvicorn

    ui = cfg.get("ui") or {}
    host = args.host or str(ui.get("host") or "127.0.0.1")
    port = args.port or int(ui.get("port") or 8766)
    uvicorn.run("src.server:app", host=host, port=port, reload=False)


def cmd_go(args: argparse.Namespace) -> None:
    from src.library import is_library_root, materialize_to_inbox, scan_library

    path = Path(args.path).expanduser().resolve()
    if path.exists() and is_library_root(path):
        cfg = _config(args)
        platforms = [_norm_platform(args.platform)] if args.platform else None
        items = scan_library(path, platforms=platforms, only_ready=True)
        if not items:
            raise SystemExit("内容库中没有通过校验的可发条目")
        inbox_value = str((cfg.get("paths") or {}).get("inbox") or "inbox")
        inbox = Path(inbox_value).expanduser()
        if not inbox.is_absolute():
            inbox = ROOT / inbox
        if len(items) > 1 and not args.all:
            console.print(
                f"[yellow]发现 {len(items)} 条，默认只处理第一条；"
                "批量任务请在面板排期，或明确使用 --all。[/yellow]"
            )
            items = items[:1]
        for item in items:
            destination = materialize_to_inbox(item, inbox)
            args.post = str(destination)
            if not args.platform:
                args.platform = item.get("platform")
            cmd_publish(args)
        return
    args.post = args.path
    cmd_publish(args)


def cmd_new(args: argparse.Namespace) -> None:
    base = ROOT / "content" / args.name
    media = base / "media"
    if base.exists():
        raise SystemExit(f"目录已存在: {base}")
    media.mkdir(parents=True)
    post = {
        "platform": _norm_platform(args.platform),
        "title": "请替换成你的标题",
        "body": "请替换成对应平台的发布文案。",
        "tags": ["示例", "效率工具"],
        "account_key": args.account,
        "schedule_at": None,
    }
    (base / "post.json").write_text(
        json.dumps(post, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (media / "README.txt").write_text(
        "把自己的图片或视频放在这里；不要提交真实媒体到公开仓库。\n",
        encoding="utf-8",
    )
    console.print(f"[green]已创建发布包：[/green] {base}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="小红书 / 抖音 / 视频号：本地浏览器辅助内容分发")
    parser.add_argument(
        "--config",
        default=str(ROOT / "config.yaml"),
        help="本地配置文件（默认 ./config.yaml）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    setup = sub.add_parser("setup", help="首次配置向导")
    setup.add_argument("--force", action="store_true", help="覆盖已有本地配置")
    setup.set_defaults(func=cmd_setup)

    check = sub.add_parser("doctor", help="检查依赖、浏览器和配置")
    check.set_defaults(func=cmd_doctor)

    sanitize = sub.add_parser("sanitize-check", help="提交前脱敏检查")
    sanitize.set_defaults(func=cmd_sanitize_check)

    accounts = sub.add_parser("accounts", help="列出账号（不显示登录档案路径）")
    accounts.set_defaults(func=cmd_accounts)

    login = sub.add_parser("login", help="为一个账号建立本地登录态")
    login.add_argument("platform", choices=list(PLATFORMS))
    login.add_argument("--account", required=True, help="账号键")
    login.add_argument("--timeout", type=int, default=600, help="等待登录秒数")
    login.set_defaults(func=cmd_login)

    inspect = sub.add_parser("inspect", help="只读检查发布包")
    inspect.add_argument("--post", required=True)
    inspect.add_argument("--platform", choices=list(PLATFORMS))
    inspect.set_defaults(func=cmd_inspect)

    publish = sub.add_parser("publish", help="上传并填写发布页")
    publish.add_argument("--post", required=True)
    publish.add_argument("--platform", choices=list(PLATFORMS))
    publish.add_argument("--account", help="目标账号键")
    publish.add_argument("--auto-confirm", action="store_true")
    publish.add_argument("--acknowledge-risk", action="store_true")
    publish.set_defaults(func=cmd_publish)

    go = sub.add_parser("go", help="直接处理发布包或内容库")
    go.add_argument("path")
    go.add_argument("--platform", choices=list(PLATFORMS))
    go.add_argument("--account")
    go.add_argument("--all", action="store_true")
    go.add_argument("--auto-confirm", action="store_true")
    go.add_argument("--acknowledge-risk", action="store_true")
    go.set_defaults(func=cmd_go)

    schedule = sub.add_parser("schedule", help="按自定义本地时间加入队列")
    schedule.add_argument("--post", required=True)
    schedule.add_argument("--platform", choices=list(PLATFORMS))
    schedule.add_argument("--account")
    schedule.add_argument("--at", required=True, help="YYYY-MM-DDTHH:MM")
    schedule.add_argument("--auto-publish", action="store_true")
    schedule.add_argument("--acknowledge-risk", action="store_true")
    schedule.set_defaults(func=cmd_schedule)

    jobs = sub.add_parser("jobs", help="查看待发、定时和历史任务")
    jobs.add_argument("--limit", type=int, default=100)
    jobs.set_defaults(func=cmd_jobs)

    cancel = sub.add_parser("cancel", help="取消待发或定时任务")
    cancel.add_argument("job_id", type=int)
    cancel.set_defaults(func=cmd_cancel)

    retry = sub.add_parser("retry", help="重试失败、取消或跳过的任务")
    retry.add_argument("job_id", type=int)
    retry.add_argument("--at", help="可选的新时间 YYYY-MM-DDTHH:MM")
    retry.set_defaults(func=cmd_retry)

    serve = sub.add_parser("serve", help="启动本地面板和调度器")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    serve.set_defaults(func=cmd_serve)

    new = sub.add_parser("new", help="创建发布包模板")
    new.add_argument("name")
    new.add_argument("--platform", choices=list(PLATFORMS), default="xhs")
    new.add_argument("--account")
    new.set_defaults(func=cmd_new)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
