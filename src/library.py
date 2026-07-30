"""内容库（用户自媒体目录格式）适配。

标准结构：
```
YYYY-MM-DD/
  小红书|抖音|视频号/
    HH-MM-NNN-标题/
      成片.mp4          # 视频
      封面.png / 主视觉.png
      发布文案.md
      内容信息.json
      发布时间.txt       # 可选，如 12:00｜视频号
```

也兼容旧包名：`NNN-标题`（无时分前缀）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.content_loader import IMAGE_EXT, VIDEO_EXT, _norm_platform, validate_media_for_platform
from src.publishers import PLATFORM_LABELS, SUPPORTED_PLATFORMS

PLATFORM_CN = {
    "小红书": "xhs",
    "抖音": "douyin",
    "视频号": "channels",
    "微信视频号": "channels",
}

PLATFORM_TO_CN = {v: k for k, v in PLATFORM_CN.items()}

DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# 12-00-001-标题 或 001-标题
PKG_TIME_RE = re.compile(r"^(?P<hh>\d{2})-(?P<mm>\d{2})-(?P<rest>.+)$")


def is_library_root(path: Path) -> bool:
    """判断是否为内容库根（含 YYYY-MM-DD / 平台 结构）。"""
    path = Path(path).expanduser().resolve()
    if not path.is_dir():
        return False
    # 自身是日期夹
    if DATE_DIR_RE.match(path.name) and _has_platform_subdir(path):
        return True
    # 子级有日期夹
    for child in path.iterdir():
        if child.is_dir() and DATE_DIR_RE.match(child.name) and _has_platform_subdir(child):
            return True
    return False


def _has_platform_subdir(day_dir: Path) -> bool:
    for name in PLATFORM_CN:
        if (day_dir / name).is_dir():
            return True
    # 也认英文
    for name in ("xhs", "douyin", "channels"):
        if (day_dir / name).is_dir():
            return True
    return False


def parse_caption_md(text: str) -> Dict[str, Any]:
    """解析发布文案.md → title / body / tags。"""
    title_a = ""
    title_b = ""
    body = ""
    tags: List[str] = []
    section = None
    buf: List[str] = []

    def flush():
        nonlocal title_a, title_b, body, tags, buf, section
        content = "\n".join(buf).strip()
        buf = []
        if not section:
            return
        key = section.strip().lower()
        if key in ("标题 a", "标题a", "title a", "title"):
            title_a = content.splitlines()[0].strip() if content else ""
        elif key in ("标题 b", "标题b", "title b"):
            title_b = content.splitlines()[0].strip() if content else ""
        elif key in ("正文", "body", "描述", "文案"):
            body = content
        elif key in ("话题", "标签", "tags", "topics"):
            raw = content.replace("，", " ").replace(",", " ")
            found = re.findall(r"#([^\s#]+)", raw)
            if found:
                tags = [t.strip() for t in found if t.strip()]
            else:
                tags = [t.strip().lstrip("#") for t in raw.split() if t.strip()]

    for line in text.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            flush()
            section = m.group(1).strip()
            continue
        # 忽略一级标题
        if re.match(r"^#\s+", line):
            continue
        buf.append(line)
    flush()

    title = title_a or title_b
    return {"title": title, "title_b": title_b, "body": body, "tags": tags}


def _parse_time_token(tok: str) -> Optional[str]:
    tok = (tok or "").strip()
    if not tok:
        return None
    # 12:00 or 12：00 or 1200
    tok = tok.replace("：", ":")
    m = re.match(r"^(\d{1,2}):(\d{2})$", tok)
    if m:
        return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
    m = re.match(r"^(\d{2})(\d{2})$", tok)
    if m:
        return f"{m.group(1)}:{m.group(2)}"
    return None


def parse_publish_time_file(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8").strip().splitlines()[0].strip()
    # 12:00｜视频号  or 12:00
    part = re.split(r"[｜|]", text)[0].strip()
    return _parse_time_token(part)


def _folder_time_from_name(name: str) -> Tuple[Optional[str], str]:
    m = PKG_TIME_RE.match(name)
    if m:
        return f"{m.group('hh')}:{m.group('mm')}", m.group("rest")
    return None, name


def _collect_media(pkg: Path) -> Tuple[List[str], List[str]]:
    images: List[str] = []
    videos: List[str] = []
    # 优先标准文件名
    preferred_video = ["成片.mp4", "成片.mov", "video.mp4", "main.mp4"]
    preferred_image = ["封面.png", "封面.jpg", "封面.jpeg", "主视觉.png", "主视觉.jpg"]

    for name in preferred_video:
        p = pkg / name
        if p.is_file():
            videos.append(str(p.resolve()))
            break
    for name in preferred_image:
        p = pkg / name
        if p.is_file():
            images.append(str(p.resolve()))

    # 扫根目录其它媒体（不递归音频）
    for p in sorted(pkg.iterdir()):
        if not p.is_file() or p.name.startswith("."):
            continue
        ext = p.suffix.lower()
        sp = str(p.resolve())
        if ext in VIDEO_EXT and sp not in videos:
            # 跳过明显缓存
            if "transaction" in p.name.lower() or p.name.startswith("."):
                continue
            videos.append(sp)
        elif ext in IMAGE_EXT and sp not in images:
            images.append(sp)
    return images, videos


def load_library_item(pkg_dir: Path, *, day: str = "", platform_hint: str = "") -> Dict[str, Any]:
    """加载单个内容库发布包。"""
    pkg_dir = Path(pkg_dir).resolve()
    if not pkg_dir.is_dir():
        raise FileNotFoundError(f"包目录不存在: {pkg_dir}")

    # day / platform from parents if missing
    if not day:
        for parent in pkg_dir.parents:
            if DATE_DIR_RE.match(parent.name):
                day = parent.name
                break
    if not platform_hint:
        parent_name = pkg_dir.parent.name
        platform_hint = PLATFORM_CN.get(parent_name) or _norm_platform(parent_name)

    folder_time, rest_name = _folder_time_from_name(pkg_dir.name)

    meta: Dict[str, Any] = {}
    meta_path = pkg_dir / "内容信息.json"
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception as e:
            meta = {"_meta_error": str(e)}

    caption: Dict[str, Any] = {}
    cap_path = pkg_dir / "发布文案.md"
    if cap_path.exists():
        try:
            caption = parse_caption_md(cap_path.read_text(encoding="utf-8"))
        except Exception as e:
            caption = {"_caption_error": str(e)}

    # platform
    plat = _norm_platform(str(meta.get("platform") or platform_hint or ""))
    if not plat:
        plat = PLATFORM_CN.get(pkg_dir.parent.name, "")

    # schedule
    publish_date = str(meta.get("publishDate") or day or "").strip()[:10]
    publish_time = (
        _parse_time_token(str(meta.get("publishTime") or ""))
        or parse_publish_time_file(pkg_dir / "发布时间.txt")
        or folder_time
        or "12:00"
    )
    schedule_at = None
    if publish_date and DATE_DIR_RE.match(publish_date):
        t = publish_time if len(publish_time) == 5 else "12:00"
        schedule_at = f"{publish_date}T{t}:00"

    title = (
        (caption.get("title") or "").strip() or str(meta.get("title") or "").strip() or rest_name
    )
    short_title = ""
    for name in ("短标题.txt", "short_title.txt"):
        sp = pkg_dir / name
        if sp.exists():
            short_title = sp.read_text(encoding="utf-8").strip().splitlines()[0].strip()
            if short_title:
                break
    if not short_title:
        short_title = str(
            meta.get("shortTitle") or meta.get("short_title") or meta.get("短标题") or ""
        ).strip()
    if not short_title:
        short_title = (title or "")[:16]
    short_title = short_title[:16]

    # 小红书标题宜短；视频号可用 标题+副标题
    subtitle = str(meta.get("subtitle") or "").strip()
    if plat == "channels" and subtitle and subtitle not in title:
        # 发布文案标题 A 通常已含副标题信息；若 title 过短则拼
        if len(title) < 12:
            title = f"{title}：{subtitle}"

    body = (caption.get("body") or "").strip()
    if not body:
        msg = str(meta.get("message") or "").strip()
        narration = str(meta.get("narration") or "").strip()
        body = msg or narration

    tags = caption.get("tags") or []
    if not tags and isinstance(meta.get("keywords"), list):
        tags = [str(x).strip() for x in meta["keywords"] if str(x).strip()]

    images, videos = _collect_media(pkg_dir)

    item_id = f"{publish_date or 'nodate'}_{plat or 'na'}_{pkg_dir.name}"
    # 清理 id 里不适合路径的字符
    item_id = re.sub(r"[^\w\u4e00-\u9fff\-.]+", "-", item_id)

    post_like = {
        "id": item_id,
        "dir": str(pkg_dir),
        "source": "library",
        "platform": plat,
        "platforms": [plat] if plat else [],
        "title": title,
        "short_title": short_title,
        "body": body,
        "tags": tags,
        "images": images,
        "videos": videos,
        "schedule_at": schedule_at,
        "publish_date": publish_date,
        "publish_time": publish_time,
        "episode": str(meta.get("episode") or ""),
        "series": str(meta.get("series") or ""),
        "note": f"library:{pkg_dir}",
        "folder_name": pkg_dir.name,
        "raw_meta": meta,
        "raw_caption": caption,
    }

    # 可发校验
    if not plat:
        post_like["valid"] = False
        post_like["error"] = "无法识别平台"
    else:
        ok, reason = validate_media_for_platform(post_like, plat)
        # 小红书：无视频但有图也可
        if not ok and plat == "xhs" and images:
            ok, reason = True, "ok"
        post_like["valid"] = ok
        post_like["error"] = None if ok else reason

    return post_like


def scan_library(
    root: Path,
    *,
    platforms: Optional[List[str]] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    only_ready: bool = False,
) -> List[Dict[str, Any]]:
    """扫描内容库，返回条目列表（按 schedule_at / 路径排序）。"""
    root = Path(root).expanduser().resolve()
    if not root.exists():
        raise FileNotFoundError(f"路径不存在: {root}")

    want_plats = None
    if platforms:
        want_plats = {_norm_platform(p) for p in platforms if _norm_platform(p)}

    # 收集日期目录
    day_dirs: List[Path] = []
    if DATE_DIR_RE.match(root.name) and root.is_dir():
        day_dirs = [root]
    else:
        for child in sorted(root.iterdir()):
            if child.is_dir() and DATE_DIR_RE.match(child.name):
                day_dirs.append(child)

    if not day_dirs:
        raise ValueError(f"未识别为内容库（需要 YYYY-MM-DD/平台/包 结构）: {root}")

    items: List[Dict[str, Any]] = []
    for day_dir in day_dirs:
        day = day_dir.name
        if date_from and day < date_from:
            continue
        if date_to and day > date_to:
            continue

        # 平台子目录
        plat_dirs: List[Tuple[str, Path]] = []
        for cn, code in PLATFORM_CN.items():
            p = day_dir / cn
            if p.is_dir():
                plat_dirs.append((code, p))
        for code in SUPPORTED_PLATFORMS:
            p = day_dir / code
            if p.is_dir() and (code, p) not in plat_dirs:
                plat_dirs.append((code, p))

        for code, pdir in plat_dirs:
            if want_plats is not None and code not in want_plats:
                continue
            for pkg in sorted(pdir.iterdir()):
                if not pkg.is_dir() or pkg.name.startswith("."):
                    continue
                # 跳过空壳
                if not any(pkg.iterdir()):
                    continue
                try:
                    item = load_library_item(pkg, day=day, platform_hint=code)
                except Exception as e:
                    items.append(
                        {
                            "id": f"{day}_{code}_{pkg.name}",
                            "dir": str(pkg),
                            "valid": False,
                            "error": str(e),
                            "platform": code,
                            "platforms": [code],
                            "title": pkg.name,
                            "publish_date": day,
                        }
                    )
                    continue
                if only_ready and not item.get("valid"):
                    continue
                items.append(item)

    def sort_key(it: Dict[str, Any]):
        return (
            it.get("schedule_at") or f"{it.get('publish_date') or ''}T99:99:99",
            it.get("platform") or "",
            it.get("folder_name") or it.get("id") or "",
        )

    items.sort(key=sort_key)
    return items


def _link_or_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    try:
        os.symlink(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def materialize_to_inbox(
    item: Dict[str, Any],
    inbox: Path,
    *,
    force: bool = False,
) -> Path:
    """把内容库条目物化为 inbox 标准包（media 用软链，省空间）。"""
    inbox = Path(inbox).resolve()
    inbox.mkdir(parents=True, exist_ok=True)
    pkg_id = item["id"]
    dest = inbox / pkg_id
    if dest.exists():
        if not force:
            # 已存在则刷新 post.json
            _write_post_json(dest, item)
            return dest
        shutil.rmtree(dest)

    media = dest / "media"
    media.mkdir(parents=True, exist_ok=True)

    # 视频
    for i, v in enumerate(item.get("videos") or []):
        src = Path(v)
        if not src.exists():
            continue
        name = "main.mp4" if i == 0 else src.name
        if i == 0 and src.suffix.lower() != ".mp4":
            name = f"main{src.suffix.lower()}"
        _link_or_copy(src, media / name)

    # 图片（封面优先）
    for i, im in enumerate(item.get("images") or []):
        src = Path(im)
        if not src.exists():
            continue
        # 保留可读名
        name = src.name
        _link_or_copy(src, media / name)

    _write_post_json(dest, item)
    return dest


def _write_post_json(dest: Path, item: Dict[str, Any]) -> None:
    plat = item.get("platform") or (item.get("platforms") or [""])[0]
    post = {
        "platform": plat,
        "title": item.get("title") or "",
        "short_title": item.get("short_title") or "",
        "body": item.get("body") or "",
        "tags": item.get("tags") or [],
        "schedule_at": item.get("schedule_at"),
        "note": item.get("note") or "",
        "source_dir": item.get("dir"),
        "series": item.get("series"),
        "episode": item.get("episode"),
        "publish_date": item.get("publish_date"),
        "publish_time": item.get("publish_time"),
    }
    (dest / "post.json").write_text(
        json.dumps(post, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def materialize_many(
    items: List[Dict[str, Any]],
    inbox: Path,
    *,
    only_ready: bool = True,
) -> List[Dict[str, Any]]:
    out = []
    for it in items:
        if only_ready and not it.get("valid", True):
            out.append({**it, "materialized": False, "skip_reason": it.get("error") or "not ready"})
            continue
        try:
            dest = materialize_to_inbox(it, inbox)
            out.append(
                {
                    **{
                        k: it.get(k)
                        for k in (
                            "id",
                            "title",
                            "platform",
                            "platforms",
                            "schedule_at",
                            "publish_date",
                            "publish_time",
                            "valid",
                            "error",
                            "dir",
                            "images",
                            "videos",
                            "tags",
                            "body",
                            "series",
                            "episode",
                        )
                    },
                    "materialized": True,
                    "inbox_dir": str(dest),
                    "package_id": dest.name,
                    # 重新 load 后的媒体数量
                    "images": len(it.get("images") or []),
                    "videos": len(it.get("videos") or []),
                }
            )
        except Exception as e:
            out.append({**it, "materialized": False, "error": str(e)})
    return out


def library_summary(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_plat: Dict[str, Dict[str, int]] = {}
    for it in items:
        p = it.get("platform") or "unknown"
        slot = by_plat.setdefault(p, {"total": 0, "ready": 0, "missing": 0})
        slot["total"] += 1
        if it.get("valid"):
            slot["ready"] += 1
        else:
            slot["missing"] += 1
    dates = sorted({it.get("publish_date") for it in items if it.get("publish_date")})
    return {
        "count": len(items),
        "ready": sum(1 for it in items if it.get("valid")),
        "missing": sum(1 for it in items if not it.get("valid")),
        "dates": dates,
        "by_platform": {k: {**v, "label": PLATFORM_LABELS.get(k, k)} for k, v in by_plat.items()},
    }
