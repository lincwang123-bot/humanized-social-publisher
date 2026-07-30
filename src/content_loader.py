"""发布包：inbox 下每个子目录 = 一包。"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".m4v"}

PLATFORM_ALIASES = {
    "xhs": "xhs",
    "xiaohongshu": "xhs",
    "red": "xhs",
    "xhslink": "xhs",
    "小红书": "xhs",
    "douyin": "douyin",
    "dy": "douyin",
    "tiktok-cn": "douyin",
    "抖音": "douyin",
    "channels": "channels",
    "channel": "channels",
    "wechat": "channels",
    "weixin": "channels",
    "sph": "channels",
    "视频号": "channels",
    "微信视频号": "channels",
}


def _norm_platform(p: str) -> str:
    raw = (p or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in PLATFORM_ALIASES:
        return PLATFORM_ALIASES[low]
    if raw in PLATFORM_ALIASES:
        return PLATFORM_ALIASES[raw]
    # 中文/混合
    for k, v in PLATFORM_ALIASES.items():
        if k in raw:
            return v
    return low


def load_post(post_dir: Path) -> Dict[str, Any]:
    post_dir = post_dir.resolve()
    if not post_dir.is_dir():
        raise FileNotFoundError(f"内容目录不存在: {post_dir}")

    meta_path = post_dir / "post.json"
    if not meta_path.exists():
        raise FileNotFoundError(f"缺少 post.json: {meta_path}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    title = (meta.get("title") or "").strip()
    body = (meta.get("body") or meta.get("content") or "").strip()
    tags = meta.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.replace("，", ",").split(",") if t.strip()]

    media_dir = post_dir / "media"
    images: List[str] = []
    videos: List[str] = []
    if media_dir.is_dir():
        for p in sorted(media_dir.iterdir()):
            if not p.is_file() or p.name.startswith("."):
                continue
            ext = p.suffix.lower()
            if ext in IMAGE_EXT:
                images.append(str(p))
            elif ext in VIDEO_EXT:
                videos.append(str(p))

    for key, bucket, exts in (
        ("images", images, IMAGE_EXT),
        ("videos", videos, VIDEO_EXT),
    ):
        for rel in meta.get(key) or []:
            p = (post_dir / rel).resolve()
            if p.exists() and p.suffix.lower() in exts:
                sp = str(p)
                if sp not in bucket:
                    bucket.append(sp)

    # platform 可以是字符串或列表
    raw_plat = meta.get("platform") or meta.get("platforms") or ""
    if isinstance(raw_plat, list):
        platforms = [_norm_platform(x) for x in raw_plat if _norm_platform(x)]
    else:
        one = _norm_platform(str(raw_plat))
        platforms = [one] if one else []

    schedule_at = meta.get("schedule_at") or meta.get("scheduled_at")
    note = (meta.get("note") or meta.get("标注") or "").strip()
    cover = ""
    raw_cover = str(meta.get("cover") or "").strip()
    if raw_cover:
        cover_path = (post_dir / raw_cover).resolve()
        if cover_path.is_file() and cover_path.suffix.lower() in IMAGE_EXT:
            cover = str(cover_path)

    return {
        "id": post_dir.name,
        "dir": str(post_dir),
        "platform": platforms[0] if len(platforms) == 1 else "",
        "platforms": platforms,
        "account_key": meta.get("account_key"),
        "account_keys": meta.get("account_keys") or {},
        "title": title,
        "body": body,
        "tags": tags,
        "images": images,
        "videos": videos,
        "cover": cover,
        "schedule_at": schedule_at,
        "note": note,
        "raw": meta,
    }


def list_packages(inbox: Path) -> List[Dict[str, Any]]:
    inbox = inbox.resolve()
    inbox.mkdir(parents=True, exist_ok=True)
    out: List[Dict[str, Any]] = []
    for child in sorted(inbox.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if not (child / "post.json").exists():
            out.append(
                {
                    "id": child.name,
                    "dir": str(child),
                    "valid": False,
                    "error": "缺少 post.json",
                }
            )
            continue
        try:
            post = load_post(child)
            post["valid"] = True
            post["error"] = None
            post["mtime"] = datetime.fromtimestamp(child.stat().st_mtime).isoformat(
                timespec="seconds"
            )
            out.append(post)
        except Exception as e:
            out.append(
                {
                    "id": child.name,
                    "dir": str(child),
                    "valid": False,
                    "error": str(e),
                }
            )
    return out


def archive_package(post_dir: Path, dest_root: Path, ok: bool) -> Path:
    dest_root = dest_root.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = dest_root / f"{post_dir.name}_{stamp}"
    if target.exists():
        shutil.rmtree(target)
    shutil.move(str(post_dir), str(target))
    return target


def write_sample_package(inbox: Path, name: str = "sample-xhs", platform: str = "xhs") -> Path:
    d = inbox / name
    media = d / "media"
    media.mkdir(parents=True, exist_ok=True)
    plat = _norm_platform(platform) or "xhs"
    labels = {"xhs": "小红书", "douyin": "抖音", "channels": "视频号"}
    post = {
        "platform": plat,
        "title": f"示例标题（{labels.get(plat, plat)}，请改）",
        "body": "示例正文。\n\n你在这里写文案。",
        "tags": ["示例", "效率"],
        "note": f"标注：示例包 platform={plat}，可删",
        "schedule_at": None,
    }
    (d / "post.json").write_text(
        json.dumps(post, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    tip = {
        "xhs": "小红书：jpg/png 图文或视频。\n",
        "douyin": "抖音：请放 mp4/mov 视频。\n",
        "channels": "视频号：请放 mp4/mov 视频。\n",
    }.get(plat, "把图片/视频放这里。\n")
    (media / "README.txt").write_text(tip, encoding="utf-8")
    return d


def discover_packages(src: Path) -> List[Path]:
    """发现路径下的发布包：自身是包，或子目录含 post.json。"""
    src = Path(src).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"路径不存在: {src}")
    if src.is_file():
        # 若是 post.json，取其父目录
        if src.name == "post.json":
            return [src.parent]
        raise ValueError(f"需要目录或 post.json，收到文件: {src}")
    if (src / "post.json").exists():
        return [src]
    found = []
    for child in sorted(src.iterdir()):
        if child.is_dir() and not child.name.startswith(".") and (child / "post.json").exists():
            found.append(child)
    if not found:
        raise ValueError(f"未找到发布包（需要 post.json + media/）: {src}")
    return found


def import_packages_to_inbox(
    src: Path,
    inbox: Path,
    *,
    copy: bool = True,
) -> List[Dict[str, Any]]:
    """把外部路径的发布包导入 inbox，返回导入结果列表。"""
    inbox = inbox.resolve()
    inbox.mkdir(parents=True, exist_ok=True)
    packages = discover_packages(src)
    results = []
    for pkg in packages:
        # 若已在 inbox 内，直接用
        try:
            pkg.relative_to(inbox)
            already = True
        except ValueError:
            already = False

        if already:
            dest = pkg
            action = "inplace"
        else:
            dest_name = pkg.name
            dest = inbox / dest_name
            if dest.exists():
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                dest = inbox / f"{dest_name}_{stamp}"
            if copy:
                shutil.copytree(str(pkg), str(dest))
                action = "copied"
            else:
                shutil.move(str(pkg), str(dest))
                action = "moved"
        try:
            post = load_post(dest)
            results.append(
                {
                    "ok": True,
                    "id": post["id"],
                    "dir": str(dest),
                    "title": post.get("title"),
                    "platforms": post.get("platforms") or [],
                    "images": len(post.get("images") or []),
                    "videos": len(post.get("videos") or []),
                    "action": action,
                }
            )
        except Exception as e:
            results.append(
                {
                    "ok": False,
                    "id": dest.name,
                    "dir": str(dest),
                    "error": str(e),
                    "action": action,
                }
            )
    return results


def plan_sequential_dates(
    count: int,
    *,
    start_date: str,
    time_of_day: str = "10:30",
    interval_days: int = 1,
) -> List[str]:
    """生成 count 个本地时间 ISO 字符串，按日依次排布。

    start_date: YYYY-MM-DD
    time_of_day: HH:MM 或 HH:MM:SS
    """
    if count <= 0:
        return []
    day = datetime.strptime(start_date.strip()[:10], "%Y-%m-%d")
    t = time_of_day.strip()
    if len(t) == 5:
        t = t + ":00"
    th, tm, ts = [int(x) for x in t.split(":")[:3]]
    from datetime import timedelta

    out = []
    step = max(1, int(interval_days))
    for i in range(count):
        dt = (day + timedelta(days=i * step)).replace(hour=th, minute=tm, second=ts)
        out.append(dt.isoformat(timespec="seconds"))
    return out


def validate_media_for_platform(post: Dict[str, Any], platform: str) -> Tuple[bool, str]:
    platform = _norm_platform(platform)
    if platform == "xhs":
        if not (post.get("images") or post.get("videos")):
            return False, "小红书需要图片或视频"
    elif platform == "douyin":
        if not post.get("videos"):
            return False, "抖音需要视频文件"
    elif platform == "channels":
        if not (post.get("videos") or post.get("images")):
            return False, "视频号需要视频（推荐）或图片"
    else:
        return False, f"不支持的平台: {platform}"
    return True, "ok"


def _sample_file_digest(path: Path, chunk_size: int = 65536) -> str:
    """Hash a bounded sample plus file size to avoid loading large videos."""
    digest = hashlib.sha256()
    size = path.stat().st_size
    digest.update(str(size).encode("ascii"))
    with path.open("rb") as handle:
        digest.update(handle.read(chunk_size))
        if size > chunk_size:
            handle.seek(max(0, size - chunk_size))
            digest.update(handle.read(chunk_size))
    return digest.hexdigest()


def build_dedupe_key(
    post: Dict[str, Any],
    platform: str,
    account_key: str,
) -> str:
    """Build a stable key for the same content/platform/account combination."""
    media = []
    for raw in [*(post.get("images") or []), *(post.get("videos") or [])]:
        path = Path(raw)
        if path.is_file():
            media.append(
                {
                    "name": path.name,
                    "size": path.stat().st_size,
                    "sample_sha256": _sample_file_digest(path),
                }
            )
    payload = {
        "platform": _norm_platform(platform),
        "account_key": account_key,
        "title": post.get("title") or "",
        "body": post.get("body") or "",
        "tags": post.get("tags") or [],
        "media": media,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
