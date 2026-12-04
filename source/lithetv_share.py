#!/usr/bin/env python3
"""LitheTV 局域网共享源管理。

共享源文件 shared-sources.json 位于 lithetv 根目录，被 /api/status 实时读取，
局域网所有终端打开页面即可自动加载这里的源，无需各自添加。
本模块提供命令行与供托盘调用的 API，写入采用原子替换，避免半途损坏文件。
"""
import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

# FHS 布局：共享源实体在可写数据目录（XDG），由 wrapper 首次运行时初始化。
BASE = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "lithetv"
try:
    BASE.mkdir(parents=True, exist_ok=True)
except OSError:
    pass
SHARED_FILE = BASE / "shared-sources.json"
MAX_SOURCES = 100

URL_RE = re.compile(r"^https?://", re.IGNORECASE)


def load_sources() -> list[dict]:
    """读取共享源列表；文件缺失或损坏时返回空列表，绝不抛异常。"""
    try:
        data = json.loads(SHARED_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return []
        result = []
        for item in data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            url = str(item.get("url", "")).strip()
            if not name or not URL_RE.match(url):
                continue
            entry = {"name": name, "url": url.rstrip("/")}
            detail = item.get("detail")
            if isinstance(detail, str) and detail.strip():
                entry["detail"] = detail.strip()
            if item.get("isAdult") is True:
                entry["isAdult"] = True
            result.append(entry)
        return result
    except (OSError, ValueError):
        return []


def save_sources(sources: list[dict]) -> bool:
    """原子写入共享源列表，成功返回 True。"""
    try:
        fd, tmp = tempfile.mkstemp(prefix=".shared-", suffix=".json", dir=str(BASE))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(sources, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, SHARED_FILE)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return True
    except OSError:
        return False


def normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not URL_RE.match(url):
        raise ValueError("URL 必须以 http:// 或 https:// 开头")
    parsed = urlparse(url)
    if not parsed.netloc:
        raise ValueError("URL 缺少域名")
    return url


def add_source(name: str, url: str, detail: str = "", is_adult: bool = False) -> tuple[bool, str]:
    """新增一个共享源，返回 (是否成功, 说明)。"""
    name = (name or "").strip()
    if not name:
        return False, "名称不能为空"
    try:
        url = normalize_url(url)
    except ValueError as exc:
        return False, str(exc)
    sources = load_sources()
    if any(s["url"].rstrip("/") == url for s in sources):
        return False, "该地址已在共享源中"
    if len(sources) >= MAX_SOURCES:
        return False, "共享源数量已达上限（%d）" % MAX_SOURCES
    entry = {"name": name, "url": url}
    if detail.strip():
        entry["detail"] = detail.strip()
    if is_adult:
        entry["isAdult"] = True
    sources.append(entry)
    if not save_sources(sources):
        return False, "写入共享源文件失败"
    return True, "已添加：%s（局域网终端刷新页面即可看到）" % name


def remove_source(index: int) -> tuple[bool, str]:
    """按 1 开始的序号删除共享源。"""
    sources = load_sources()
    if index < 1 or index > len(sources):
        return False, "序号超出范围（当前共 %d 个）" % len(sources)
    removed = sources.pop(index - 1)
    if not save_sources(sources):
        return False, "写入共享源文件失败"
    return True, "已移除：%s" % removed["name"]


def clear_sources() -> tuple[bool, str]:
    if not save_sources([]):
        return False, "写入共享源文件失败"
    return True, "已清空所有共享源"


def format_list() -> str:
    sources = load_sources()
    if not sources:
        return "当前没有共享源"
    lines = ["当前共享源（共 %d 个）：" % len(sources)]
    for i, s in enumerate(sources, 1):
        lines.append("%2d. %s  %s" % (i, s["name"], s["url"]))
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="LitheTV 共享源管理")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="列出共享源")
    p_add = sub.add_parser("add", help="添加共享源")
    p_add.add_argument("name")
    p_add.add_argument("url")
    p_add.add_argument("--detail", default="")
    p_add.add_argument("--adult", action="store_true")
    p_rm = sub.add_parser("remove", help="按序号删除共享源")
    p_rm.add_argument("index", type=int)
    sub.add_parser("clear", help="清空共享源")
    args = parser.parse_args()

    if args.action == "list":
        print(format_list())
        return 0
    if args.action == "add":
        ok, msg = add_source(args.name, args.url, args.detail, args.adult)
    elif args.action == "remove":
        ok, msg = remove_source(args.index)
    else:
        ok, msg = clear_sources()
    print(("OK: " if ok else "ERROR: ") + msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
