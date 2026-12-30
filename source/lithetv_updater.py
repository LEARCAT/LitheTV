#!/usr/bin/env python3
"""LitheTV 更新器（提醒机制参考短剧猫，两条通道都走 dpkg 事务入口）。

两条独立更新通道：
  · 服务器（程序本体，上游 LibreTV）：读 LibreSpark/LibreTV 的 GitHub releases
    （+ghfast 镜像），下载 standalone.tar.gz + SHA256SUMS 校验，在临时目录打
    共享源补丁，封成独立包 lithetv-app 装到 /usr/share/lithetv-server/app
    （与桌面主包 /usr/share/lithetv/app 零重叠），再用
    `deepin-immutable-ctl admin exec -- dpkg -i` 安装（普通发行版直接 dpkg -i）。
    这一步与短剧猫/轻格壁纸走的是同一事务入口——deepin immutable 的 admin exec
    只支持 dpkg/apt、file-op 只支持单文件，旧版用 cp -r 替换整个 app/ 目录
    会被只读 overlay 拒绝（2026-12-10 更新失败的根因）。
  · 桌面封装（我们自己的）：读 learcar/lithetv 的 Gitee / GitHub releases，
    双源取高，从 assets 里找 .deb（缺则拼标准路径），下载后提权 dpkg -i
    安装（sudo -n → pkexec → xdg-open 兜底）。

双版本号：桌面端版本（VERSION 文件，如 0.1.04）与服务器版本（上游 app
的 package.json，如 2.24.3）分开显示，通知里两个都写出来。

设计要点：
  · 多源取高：任一源 403/限流/不可达一律静默跳过，不算错误。
  · 失败静默：网络不通、版本解析失败不弹烦人报错，只写日志。
  · 简洁通知：更新全程只在开始和结束各弹一条，不做进度条、不原地刷新
    （旧版逐字节读 curl stderr 并同步弹 gdbus，会堵管道导致下载卡死）。
  · 顺序：点「软件更新」一次走完两个通道——先装桌面端 deb，再检查并
    更新服务器 app；服务器装在独立目录，桌面 deb 覆盖主包内嵌 app 不影响它。
    托盘已无单独「更新服务」入口；--update-server 仅作内部/手动备用。
  · 补丁强校验：status/source_test/前端三处标记缺一不可，缺任一处即中止
    更新，绝不把无补丁的上游原版装进系统（2026-12-02 事故教训）。

用法：
  lithetv_updater.py --startup        启动静默检查（托盘启动时调用）
  lithetv_updater.py --check          手动检查两个通道（明确告知结果）
  lithetv_updater.py --update         桌面端 + 服务器一起更新（菜单「软件更新」，默认）
  lithetv_updater.py --update-server  仅服务器原子替换（内部/手动备用，无菜单项）
"""

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import lithetv_tray as ctl

# FHS 布局：SRC_DIR 是只读程序目录（脚本自身所在），BASE 是可写数据目录（XDG）。
SRC_DIR = Path(__file__).resolve().parent
BASE = Path(__import__("os").environ.get(
    "XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "lithetv"
try:
    BASE.mkdir(parents=True, exist_ok=True)
except OSError:
    pass
APP_DIR = SRC_DIR / "app"          # 主包内嵌的初始 app（只读程序：Next.js standalone）
# 服务器更新包 lithetv-app 装在独立目录，与主包 /usr/share/lithetv/app 文件清单
# 彻底分离；否则 dpkg -i 会报“正试图覆盖…它同时被包含于软件包 lithetv”（2026-12-30 事故）。
LIVE_APP_DIR = Path("/usr/share/lithetv-server/app")
LOCK_FILE = BASE / "updater.lock"


def active_app_dir():
    """当前实际生效的 app 目录：装了服务器更新包就用独立目录，否则用主包内嵌。"""
    return LIVE_APP_DIR if (LIVE_APP_DIR / "package.json").exists() else APP_DIR

# ---- 服务器通道：上游 LibreTV（只有 GitHub，无 Gitee 仓库）----
REPO = "LibreSpark/LibreTV"
API_URL = "https://api.github.com/repos/%s/releases?per_page=100" % REPO
RAW_URL = "https://raw.githubusercontent.com/%s/main/package.json" % REPO
RELEASE_TPL = "https://github.com/%s/releases/download/v{ver}/{asset}" % REPO
MIRRORS = ["", "https://ghfast.top/"]  # 空串=官方直连，失败后走镜像

# ---- 桌面通道：我们自己的 lithetv（Gitee + GitHub 双源取高）----
DESKTOP_REPO = "learcat/lithetv"
DESKTOP_GH_API = "https://api.github.com/repos/%s/releases/latest" % DESKTOP_REPO
DESKTOP_GITEE_API = "https://gitee.com/api/v5/repos/%s/releases/latest" % DESKTOP_REPO
DESKTOP_GH_DL = "https://github.com/%s/releases/download" % DESKTOP_REPO
DESKTOP_GITEE_DL = "https://gitee.com/%s/releases/download" % DESKTOP_REPO

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"

_lock_handle = None


def log(msg):
    ctl.log("[更新] " + str(msg))


def notify(title, body):
    """普通一次性通知（带 LitheTV 图标）。"""
    ctl.notify(title, body)


def acquire_lock():
    """防止并发更新。"""
    global _lock_handle
    try:
        h = open(LOCK_FILE, "w")
        fcntl.flock(h.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _lock_handle = h
        return True
    except (OSError, BlockingIOError):
        log("已有更新任务在运行，本次退出")
        return False


def http_get(url, timeout=15):
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(req, timeout=timeout)


def desktop_version():
    """桌面端版本（如 0.1.04）：优先读 VERSION 文件，读不到退回 dpkg 查询。

    VERSION 是普通数据文件，打包时曾因 umask 077 被装成 600（nobody 所有），
    普通用户的更新器读不到 → 通知里显示“桌面端 v?”。打包脚本已修正为 644，
    这里再用 dpkg-query 兜底，已安装的旧包无需重装也能显示正确版本。
    """
    for candidate in (SRC_DIR / "VERSION", Path("/usr/share/lithetv/VERSION")):
        try:
            v = candidate.read_text(encoding="utf-8").strip().lstrip("v")
            if v:
                return v
        except OSError:
            continue
    try:
        r = subprocess.run(
            ["dpkg-query", "-W", "-f=${Version}", "lithetv"],
            capture_output=True, text=True, timeout=5)
        v = r.stdout.strip().lstrip("v")
        if r.returncode == 0 and v and v.lower() not in ("unknown", "none"):
            log("VERSION 文件不可读，改用 dpkg 版本: %s" % v)
            return v
    except Exception as exc:
        log("dpkg-query 读取桌面端版本失败: %s" % exc)
    return ""


def current_version():
    """服务器版本（上游 app 版本，如 2.24.3），用于比对是否更新。"""
    try:
        data = json.loads((active_app_dir() / "package.json").read_text(encoding="utf-8"))
        return str(data.get("version", "")).lstrip("v").strip()
    except Exception as exc:
        log("读取当前版本失败: %s" % exc)
        return ""


def version_label():
    """双版本展示文案：桌面端版本 + 服务器版本。"""
    return "桌面端 v%s · 服务器 v%s" % (desktop_version() or "?", current_version() or "?")


def parse_version(text):
    """2.24.0 -> (2,24,0)；兼容 v 前缀与非数字后缀。"""
    nums = re.findall(r"\d+", str(text).lstrip("v").strip())
    return tuple(int(n) for n in nums[:3]) if nums else (0, 0, 0)


def is_newer(latest, cur):
    return bool(latest) and parse_version(latest) > parse_version(cur)


# ============ 桌面封装通道：读自己的仓库，下载 deb，dpkg -i 安装 ============

def _deb_url_from_release(text, version):
    """从 release JSON 的 assets 里找 .deb 下载地址；找不到返回标准路径。"""
    try:
        data = json.loads(text)
        for a in data.get("assets", []) or []:
            name = str(a.get("name", ""))
            url = a.get("browser_download_url") or a.get("download_url") or ""
            if name.endswith(".deb") and url:
                log("找到 deb 资产: %s" % name)
                return url
    except Exception as exc:
        log("解析 release assets 失败: %s" % exc)
    # 没有 assets 或解析失败 → 拼标准路径（Gitee 优先，国内稳）
    return "%s/v%s/lithetv_%s_amd64.deb" % (DESKTOP_GITEE_DL, version, version)


def desktop_latest_release():
    """Gitee + GitHub 双源取高，返回 (版本, deb_url)；拿不到返回 None（静默）。

    平手优先 Gitee（国内下载稳）；一侧缺 deb 地址用另一侧补齐。
    """
    candidates = []  # (parse_version, 版本字符串, release_json, 源名)
    for name, url in (("gitee", DESKTOP_GITEE_API), ("github", DESKTOP_GH_API)):
        try:
            with http_get(url, timeout=20) as resp:
                text = resp.read().decode("utf-8")
            data = json.loads(text)
            tag = str(data.get("tag_name", "")).lstrip("v").strip()
            if tag:
                candidates.append((parse_version(tag), tag, text, name))
                log("桌面通道 %s release: v%s" % (name, tag))
        except Exception as exc:
            log("桌面通道 %s 探测失败（静默跳过）: %s" % (name, exc))
    if not candidates:
        return None
    _, ver, text, name = max(candidates, key=lambda x: x[0])
    deb_url = _deb_url_from_release(text, ver)
    # 若选中的源没给 deb 地址，尝试另一个源补
    if not deb_url:
        for _, _, other_text, _ in candidates:
            deb_url = _deb_url_from_release(other_text, ver)
            if deb_url:
                break
    log("桌面通道取高: %s → v%s, deb=%s" % (name, ver, deb_url))
    return ver, deb_url


def _deb_fallback_urls(version, primary):
    """deb 下载候选：主地址 + 两端标准路径，去重保序。"""
    urls = [primary]
    for u in (
        "%s/v%s/lithetv_%s_amd64.deb" % (DESKTOP_GITEE_DL, version, version),
        "%s/v%s/lithetv_%s_amd64.deb" % (DESKTOP_GH_DL, version, version),
    ):
        if u not in urls:
            urls.append(u)
    return urls


def download_deb(version, deb_url):
    """下载桌面 deb 到 BASE 缓存，多候选回退 + 断点续传，校验最小体积。"""
    path = BASE / ("lithetv_%s_amd64.deb" % version)
    for url in _deb_fallback_urls(version, deb_url):
        if path.exists():
            path.unlink()
        log("下载桌面 deb: %s" % url)
        ok = False
        for seg in range(1, 9):
            have = path.stat().st_size if path.exists() else 0
            cmd = ["curl", "-fL", "-sS", "--connect-timeout", "10",
                   "--max-time", "180"]
            if have > 0:
                cmd += ["-C", "-"]
            cmd += ["-o", str(path), url]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True)
            except Exception as exc:
                log("deb 下载异常: %s" % exc)
                break
            now = path.stat().st_size if path.exists() else 0
            log("deb 下载第 %d 段: rc=%s, 累计 %d 字节" % (seg, r.returncode, now))
            if r.returncode == 0 and now >= 500000:
                ok = True
                break
            if r.returncode == 0 or now == have:
                break  # 下完但过小 / 一段没进展 → 换候选
        if ok:
            log("桌面 deb 下载成功: %s (%d 字节)" % (path.name, path.stat().st_size))
            return path
        log("该 deb 源未下完整，尝试下一个候选")
    return None


def install_deb(path, version):
    """提权安装 deb：sudo -n 静默 → pkexec 弹框 → xdg-open 系统安装器兜底。

    返回 (是否真正装上, 提示文案)。只有 dpkg 真正装上才算 Installed；
    xdg-open 只是把包交给系统安装器，尚未落地，不能当作成功。
    """
    deb = str(path)
    for prefix in (["sudo", "-n"], ["pkexec"]):
        try:
            r = subprocess.run(prefix + ["dpkg", "-i", deb],
                               capture_output=True, text=True, timeout=300)
            if r.returncode == 0:
                got = desktop_version()
                log("dpkg -i 成功（%s），桌面版本=%s" % (prefix[0], got or "(无)"))
                return True, "已安装桌面端 v%s" % version
            log("dpkg -i 失败（%s）: %s" %
                (prefix[0], (r.stderr or "").strip()[:200]))
        except FileNotFoundError:
            continue
        except subprocess.SubprocessError as exc:
            log("dpkg -i 异常（%s）: %s" % (prefix[0], exc))
    for opener in (["xdg-open"], ["deepin-deb-installer"]):
        try:
            r = subprocess.run(opener + [deb], capture_output=True, text=True, timeout=30)
            if r.returncode == 0:
                log("已交给系统安装器: %s" % opener[0])
                return False, "已打开系统安装器，请在弹窗中完成安装后重启托盘"
        except (FileNotFoundError, subprocess.SubprocessError):
            continue
    return False, "deb 已下载但无法自动安装，请手动安装后重启托盘"


def latest_version():
    """多源取高：GitHub releases + ghfast 镜像 + raw package.json 都查，取最高。

    任一源失败静默跳过；全失败返回 None（静默，不弹错）。
    """
    versions = []
    # 主：GitHub releases API（直连 + 镜像），遍历取最高 tag
    for url in (API_URL, MIRRORS[1] + API_URL):
        try:
            with http_get(url) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            releases = data if isinstance(data, list) else [data]
            for r in releases:
                tag = r.get("tag_name", "")
                if tag:
                    versions.append(("github" if url == API_URL else "ghfast",
                                     parse_version(tag), str(tag).lstrip("v").strip()))
            log("releases(%s): 读到 %d 个版本" %
                ("镜像" if url != API_URL else "直连", len(releases)))
            break  # 直连或镜像任一成功即可，不必两遍
        except Exception as exc:
            log("releases(%s) 探测失败（静默跳过）: %s" %
                ("镜像" if url != API_URL else "直连", exc))
    # 备：raw package.json（直连 + 镜像）
    for url in (RAW_URL, MIRRORS[1] + RAW_URL):
        try:
            with http_get(url) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            ver = data.get("version")
            if ver:
                versions.append(("raw" if url == RAW_URL else "raw-ghfast",
                                 parse_version(ver), str(ver).lstrip("v").strip()))
            break
        except Exception as exc:
            log("raw 探测失败（静默跳过）: %s" % exc)
    if not versions:
        return None  # 两源都拿不到 → 静默，不弹错
    source, ver, tag = max(versions, key=lambda x: x[1])
    log("版本源: %s → v%s" % (source, "%d.%d.%d" % ver))
    return "%d.%d.%d" % ver


def download(url, dest, min_size=1, progress_cb=None):
    """多源下载，官方优先、镜像回退；单源内断点续传直到完整。

    要点：
      · 静默下载：curl -sS 直接写文件，不逐字节读 stderr、不弹通知。进度只写日志。
      · 断点续传：每段 180s，中断后用 curl -C - 从已下载字节续接，最多 8 段。
        实测 GitHub releases 约 60~90KB/s，9MB 需 2~3 分钟，单段可能下不完；
        续传保证即使慢/被中断也能累积到完整，而不是卡在几百 KB 就放弃。
      · 只有 curl 正常结束(rc=0) 且文件 >= min_size 才算成功。
      progress_cb 保留参数兼容旧调用，但默认不传，不产生任何通知。
    """
    for prefix in MIRRORS:
        full = prefix + url
        try:
            log("下载: %s" % full)
            # 每次换源从头开始（不同源的续传 token 不通用）
            if dest.exists():
                dest.unlink()
            ok = False
            for seg in range(1, 9):
                have = dest.stat().st_size if dest.exists() else 0
                cmd = ["curl", "-fL", "-sS", "--connect-timeout", "10",
                       "--max-time", "180"]
                if have > 0:
                    cmd += ["-C", "-"]          # 从断点续传
                cmd += ["-o", str(dest), full]
                r = subprocess.run(cmd, capture_output=True, text=True)
                now = dest.stat().st_size if dest.exists() else 0
                log("下载第 %d 段: rc=%s, 累计 %d 字节" % (seg, r.returncode, now))
                if r.returncode == 0 and now >= min_size:
                    ok = True
                    break
                if r.returncode == 0:
                    # 服务器声明下完了但文件太小，异常，换源
                    break
                if now == have:
                    # 本段一个字节没下进（连接失败/被拒），换源重试
                    if seg >= 2:
                        break
            if ok:
                log("下载成功: %s (%d 字节)" % (dest.name, dest.stat().st_size))
                return True
            log("该源未下完整，尝试下一个源")
        except Exception as exc:
            log("下载失败: %s" % exc)
    return False


def verify_checksum(tar_path, sums_path):
    """用 SHA256SUMS 校验包完整性。"""
    try:
        text = sums_path.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"([0-9a-fA-F]{64})\s+\S*standalone\.tar\.gz", text)
        if not m:
            log("SHA256SUMS 中未找到校验值")
            return False
        expected = m.group(1).lower()
        h = hashlib.sha256()
        with open(tar_path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        actual = h.hexdigest()
        log("SHA256 校验: %s" % ("通过" if actual == expected else "失败"))
        if actual != expected:
            log("期望 %s / 实际 %s" % (expected, actual))
        return actual == expected
    except Exception as exc:
        log("校验异常: %s" % exc)
        return False


def extract_package(tar_path, target_dir):
    """解压到目标目录，确认关键文件就位。"""
    target_dir.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["tar", "-xzf", str(tar_path), "-C", str(target_dir)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    if result.returncode != 0:
        log("解压失败: %s" % result.stderr.decode("utf-8", "replace")[:300])
        return False
    if not (target_dir / "server.js").exists() or not (target_dir / "package.json").exists():
        log("解压后缺少 server.js / package.json")
        return False
    return True


def verify_running_version(expected):
    info = ctl.http_status()
    if not info:
        return False
    running = str(info.get("version", "")).lstrip("v").strip()
    log("运行版本: %s / 期望: %s" % (running, expected))
    return parse_version(running) == parse_version(expected)


def _patched_version(dst):
    """读取目标目录当前 package.json 版本（替换是否真正落地的判据）。"""
    try:
        data = json.loads((Path(dst) / "package.json").read_text(encoding="utf-8"))
        return str(data.get("version", "")).lstrip("v").strip()
    except Exception:
        return ""


def _has_shared_source_patch(dst):
    """校验共享源补丁是否真的打进 status 路由（版本对但没补丁=源全丢）。"""
    route = Path(dst) / ".next" / "server" / "app" / "api" / "status" / "route.js"
    try:
        return "LIBRETV_DATA" in route.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return False


def _verify_patch_markers(app_dir):
    """校验共享源补丁是否真正落地（不只看补丁脚本返回码）。"""
    checks = {
        "status": (Path(app_dir) / ".next/server/app/api/status/route.js", "LIBRETV_DATA"),
        "source_test": (Path(app_dir) / ".next/server/app/api/source/test/route.js", "LTV_SHARE_SYNC"),
    }
    result = {}
    for name, (rel, mark) in checks.items():
        try:
            result[name] = mark in rel.read_text(encoding="utf-8", errors="replace")
        except Exception:
            result[name] = False
    # 前端"加载时应用服务器源"补丁标记（patch_shared_sources.py 的 FRONT_MARK）。
    # 2.24.3 上游未打自动同步(__ltvSync)锚点，不能拿它当判据，否则误判补丁缺失。
    try:
        result["frontend"] = any(
            "u(!0),(0,o.IQ)(t,{verified:t.verified})" in
            f.read_text(encoding="utf-8", errors="replace")
            for f in (Path(app_dir) / ".next/static/chunks").rglob("*.js"))
    except Exception:
        result["frontend"] = False
    return result


def build_server_deb(new_app, patch_script, version, tmp):
    """在临时目录打共享源补丁，并构建一个只含 app/ 的 deb。

    deepin immutable 的 `admin exec` 只支持 dpkg/apt，`file-op` 只支持单文件
    cp/mv；短剧猫能靠 admin exec 成功是因为它只覆盖一个二进制文件。LitheTV
    要换整个 app/ 目录树，`cp -r` 新建目录会被只读 overlay 拒绝
    （2026-12-10 更新失败的根因）。所以目录替换必须走 dpkg。

    补丁在临时目录以普通用户权限打（借系统 runtime/node 做 JS 语法校验），
    打完把打好补丁的 app/ 封进 deb；安装后无需再在提权上下文执行 python。

    返回 deb 路径；任一步失败返回 None。
    """
    try:
        work = tmp / "patchwork"
        work.mkdir(parents=True, exist_ok=True)
        app_dir = work / "app"
        shutil.copytree(new_app, app_dir)

        py = work / "patch_shared_sources.py"
        shutil.copy2(patch_script, py)
        rt = work / "runtime"
        rt.mkdir(exist_ok=True)
        node_src = SRC_DIR / "runtime" / "node"
        if not node_src.exists():
            node_src = Path("/usr/share/lithetv/runtime/node")
        if node_src.exists():
            shutil.copy2(node_src, rt / "node")
            os.chmod(rt / "node", 0o755)
        else:
            log("警告：找不到 runtime/node，JS 语法校验将不可用")

        r = subprocess.run(["/usr/bin/python3", str(py)], cwd=str(work),
                           capture_output=True, text=True, timeout=180)
        marks = _verify_patch_markers(app_dir)
        log("临时目录补丁: rc=%s, 标记=%s" % (
            r.returncode, ",".join("%s:%s" % (k, "在" if v else "缺")
                                   for k, v in marks.items())))
        if r.returncode != 0 or not all(marks.values()):
            log("补丁未全部落地，放弃构建 deb: %s" % (r.stderr or "").strip()[:200])
            return None

        # 补丁脚本会留 .ltvshared.bak，不能跟着装进系统
        for bak in app_dir.rglob("*.ltvshared.bak"):
            bak.unlink()

        # 构建只含 app/ 的 deb：独立包名 + 独立安装目录 /usr/share/lithetv-server，
        # 与主包 /usr/share/lithetv/app 文件清单零重叠，dpkg -i 永不报文件归属冲突。
        root = tmp / "debroot"
        (root / "DEBIAN").mkdir(parents=True, exist_ok=True)
        share = root / "usr/share/lithetv-server"
        share.mkdir(parents=True, exist_ok=True)
        shutil.copytree(app_dir, share / "app")
        for node in root.rglob("*"):
            os.chmod(node, 0o755 if node.is_dir() else 0o644)
        os.chmod(share / "app/server.js", 0o755)
        control = (
            "Package: lithetv-app\n"
            "Version: %s\n"
            "Section: utils\n"
            "Priority: optional\n"
            "Architecture: amd64\n"
            "Maintainer: LEARCAT <learcat@users.noreply.github.com>\n"
            "Depends: lithetv\n"
            "Description: LitheTV server application (upstream LibreTV)\n"
            " Next.js standalone with shared-source patch, installed into\n"
            " /usr/share/lithetv-server/app via dpkg so deepin immutable systems\n"
            " can update it transactionally without conflicting with the main package.\n"
        ) % version
        (root / "DEBIAN/control").write_text(control, encoding="utf-8")
        os.chmod(root / "DEBIAN/control", 0o644)
        deb = tmp / ("lithetv-app_%s_amd64.deb" % version)
        r = subprocess.run(
            ["dpkg-deb", "--build", "--root-owner-group", str(root), str(deb)],
            capture_output=True, text=True, timeout=180)
        if r.returncode != 0 or not deb.exists():
            log("deb 构建失败: %s" % (r.stderr or "").strip()[:200])
            return None
        log("服务器更新 deb 构建成功: %s (%d 字节)" % (deb.name, deb.stat().st_size))
        return deb
    except Exception as exc:
        log("构建服务器 deb 异常: %s" % exc)
        return None


def install_server_deb(deb):
    """通过 dpkg 安装服务器 app deb。

    deepin immutable 必须走 `deepin-immutable-ctl admin exec -- dpkg -i`
    （短剧猫/轻格壁纸能成功的事务入口）；普通发行版退回直接 dpkg -i。
    提权顺序：sudo -n 静默 → pkexec 弹框。
    """
    deb = str(deb)
    cmds = []
    if shutil.which("deepin-immutable-ctl"):
        cmds.append(["deepin-immutable-ctl", "admin", "exec", "--", "dpkg", "-i", deb])
    cmds.append(["dpkg", "-i", deb])
    for cmd in cmds:
        for prefix in (["sudo", "-n"], ["pkexec"]):
            try:
                r = subprocess.run(prefix + cmd, capture_output=True, text=True,
                                   timeout=300)
                if r.returncode == 0:
                    log("服务器 deb 安装成功: %s %s" % (prefix[0], cmd[0]))
                    return True
                log("服务器 deb 安装失败 %s %s: %s" % (
                    prefix[0], cmd[0], (r.stderr or "").strip()[:200]))
            except FileNotFoundError:
                break
            except subprocess.SubprocessError as exc:
                log("服务器 deb 安装异常 %s: %s" % (prefix[0], exc))
    return False

def do_server_update():
    """服务器通道（由「软件更新」串联调用）：上游 GitHub → 原子替换 app/ → 重打补丁 → 重启。

    只在开始和结束各弹一条通知，下载全程静默（参考短剧猫）。
    """
    log("===== 检查服务器更新开始 =====")

    current = current_version()
    if not current:
        notify("软件更新", "无法读取当前版本，请查看 tray.log")
        log("当前版本读取失败，更新中止")
        return

    latest = latest_version()
    if not latest:
        # 多源都不可达：静默收尾，不弹烦人的报错
        log("版本检测失败，静默收尾")
        return

    log("当前服务器版本 v%s / 最新服务器版本 v%s / %s" % (current, latest, version_label()))
    if not is_newer(latest, current):
        notify("软件更新", "已是最新版本（%s）" % version_label())
        log("无需更新")
        return

    # 唯一的"开始"通知；之后下载、校验、替换全程静默，只写日志。
    # 不再用 gdbus 进度条原地刷新——旧实现逐字节读 curl stderr 并同步弹
    # gdbus，通知服务响应慢时会堵住管道，导致下载卡死在几百 KB。
    notify("软件更新", "服务器 v%s → v%s（%s），正在后台更新，完成后会通知你"
           % (current, latest, version_label().split(" · ")[0]))

    tmp = Path(tempfile.mkdtemp(prefix=".update-", dir=str(BASE)))
    tar_path = tmp / ("libretv-%s-standalone.tar.gz" % latest)
    sums_path = tmp / "SHA256SUMS"
    new_app = tmp / "app"
    asset_url = RELEASE_TPL.format(ver=latest, asset=tar_path.name)
    sums_url = RELEASE_TPL.format(ver=latest, asset="SHA256SUMS")

    def fail(msg):
        """统一失败出口：记日志 + 弹一条失败通知。"""
        log(msg)
        notify("软件更新失败", msg)

    try:
        # 1) 下载新包与校验文件（standalone 包约 9MB；SHA256SUMS 约百字节）
        if not download(asset_url, tar_path, min_size=1000000):
            fail("下载新版本失败，请检查网络")
            return
        if not download(sums_url, sums_path, min_size=40):
            fail("下载校验文件失败")
            return

        # 2) 校验完整性
        log("下载完成，正在校验并安装…")
        if not verify_checksum(tar_path, sums_path):
            fail("校验不通过，已放弃安装")
            return

        # 3) 解压到临时目录并预检
        if not extract_package(tar_path, new_app):
            fail("新版本包解压异常")
            return
        try:
            new_ver = json.loads((new_app / "package.json").read_text(encoding="utf-8")).get("version", "")
        except Exception:
            new_ver = ""
        if parse_version(new_ver) != parse_version(latest):
            fail("包内版本 %s 与预期 %s 不符，已放弃安装" % (new_ver, latest))
            return

        # 4) 停服务 -> 临时目录打补丁 -> 构建 deb -> dpkg 安装
        log("===== 停止服务 =====")
        if not ctl.stop_service():
            fail("旧服务无法停止，已放弃更新")
            return

        log("===== 构建服务器更新包（含共享源补丁）并安装 =====")
        patch_script = SRC_DIR / "patch_shared_sources.py"
        if not patch_script.exists():
            fail("共享源补丁脚本缺失，已放弃更新")
            ctl.start_service()
            return
        srv_deb = build_server_deb(new_app, patch_script, latest, tmp)
        if not srv_deb:
            fail("共享源补丁或更新包构建失败，已放弃更新")
            ctl.start_service()
            return
        if not install_server_deb(srv_deb):
            fail("服务器更新包安装失败（dpkg 被拒），已保留原版本")
            ctl.start_service()
            return
        got = _patched_version(LIVE_APP_DIR)
        marks = _verify_patch_markers(LIVE_APP_DIR)
        if parse_version(got) != parse_version(latest) or not all(marks.values()):
            fail("更新未正确落地：版本=%s，补丁=%s，请重装桌面端 deb" % (
                got or "(无)", ",".join("%s:%s" % (k, "在" if v else "缺")
                                       for k, v in marks.items())))
            ctl.start_service()
            return
        log("已通过 dpkg 安装服务器 v%s 到 %s，共享源补丁全部落地" % (latest, LIVE_APP_DIR))

        # privileged_replace 已把补丁作为成功判据：返回 True 即版本与补丁都落地，
        # 不会再出现"替换成功但共享源全丢"的静默降级。

        # 5) 启动并验证
        log("===== 启动新版本 =====")
        if not ctl.start_service():
            fail("新版本启动失败，请查看 tray.log")
            return
        if not verify_running_version(latest):
            fail("版本验证异常，请查看 tray.log")
            return

        # 6) 成功：只清理临时目录（原子替换不产生任何备份文件）
        log("===== 更新成功：服务器 v%s → v%s（%s） =====" % (current, latest, version_label()))
        notify("软件更新", "已更新：服务器 v%s → v%s，服务运行正常" % (current, latest))
        # 刷新播放窗口
        windows = ctl.find_player_windows()
        if windows:
            subprocess.run(
                ["xdotool", "key", "--window", windows[-1], "F5"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def do_update():
    """菜单「软件更新」：一次走完桌面端 deb + 服务器 app 两个通道。

    顺序（用户 2026-12-04 定）：先桌面端 deb，再服务器。原因是 deb 会替换整个
    程序目录（含 app/），若先更新服务器再装 deb 会把新 app 覆盖回 deb 内嵌旧版。
    只有两个通道都没有新版时才提示“已是最新版本”，避免服务器还有新版时误报。
    """
    log("===== 检查软件更新开始（桌面端 + 服务器）=====")
    cur_desktop = desktop_version()
    if not cur_desktop:
        log("无法读取桌面端版本，桌面端更新中止（仍会检查服务器）")
        cur_desktop = "0"

    release = desktop_latest_release()
    latest_desktop, deb_url = release if release else (None, None)
    has_desktop = bool(latest_desktop and is_newer(latest_desktop, cur_desktop))
    log("桌面端 v%s → %s / %s" %
        (cur_desktop, latest_desktop or "(无可用版本)", version_label()))

    if has_desktop:
        notify("软件更新", "桌面端 v%s → v%s，正在后台更新，完成后会通知你"
               % (cur_desktop, latest_desktop))

        deb = download_deb(latest_desktop, deb_url)
        if not deb:
            notify("软件更新失败", "桌面端更新包下载失败，请检查网络")
            return

        installed, msg = install_deb(deb, latest_desktop)
        if not installed:
            # 交给系统安装器了：deb 尚未落地，不能接着更新服务器（会被安装器覆盖）
            notify("软件更新", msg)
            log("桌面端 deb 未由 dpkg 直接安装，跳过后续服务器更新: %s" % msg)
            return

        log("桌面端更新完成: %s → %s" % (cur_desktop, latest_desktop))
        # dpkg -i 已落地，立即接着检查服务器通道（避免 deb 内嵌旧 app 覆盖）
        _follow_server_update(notify_done=True)
        return

    # 桌面端无新版：先确认服务器是否有新版，再决定是否报“已是最新版本”
    cur = current_version()
    latest = latest_version()
    if cur and latest and is_newer(latest, cur):
        log("桌面端已是最新，服务器 v%s → v%s，开始更新" % (cur, latest))
        do_server_update()
    else:
        notify("软件更新", "已是最新版本（%s）" % version_label())
        log("两个通道均无新版（%s）" % version_label())


def _follow_server_update(notify_done=False):
    """桌面更新后跟进服务器通道；无新版静默，有新版走原子替换。

    notify_done=True 时，若服务器无新版也发一条合并成功通知，避免用户
    只收到"正在更新"却没收到结束通知。
    """
    try:
        cur = current_version()
        latest = latest_version()
    except Exception as exc:
        log("跟进服务器检查异常（静默）: %s" % exc)
        if notify_done:
            notify("软件更新", "桌面端已更新完成（%s）" % version_label())
        return
    if not cur or not latest or not is_newer(latest, cur):
        log("跟进服务器：无需更新（当前 %s / 最新 %s）" % (cur, latest))
        if notify_done:
            notify("软件更新", "已更新到桌面端 v%s（%s）"
                   % (desktop_version(), version_label()))
        return
    log("跟进服务器：发现新版本 v%s（当前 v%s），开始原子替换" % (latest, cur))
    notify("软件更新", "桌面端已更新，继续更新服务器 v%s → v%s" % (cur, latest))
    do_server_update()


def _check_channels():
    """检查两个通道，返回 (桌面(最新,地址)或None, 服务器最新或None, 当前版本对)。"""
    d_cur = desktop_version() or "?"
    s_cur = current_version()
    d_new = None
    s_new = None
    try:
        d_new = desktop_latest_release()
    except Exception as exc:
        log("桌面通道检查异常（静默）: %s" % exc)
    try:
        s_new = latest_version()
    except Exception as exc:
        log("服务器通道检查异常（静默）: %s" % exc)
    return d_new, s_new, d_cur, s_cur


def startup_check():
    """启动静默检查：两个通道都查，只有确实有新版才弹一次通知。"""
    d_new, s_new, d_cur, s_cur = _check_channels()
    d_ver = d_new[0] if d_new else None
    has_d = bool(d_ver and is_newer(d_ver, d_cur))
    has_s = bool(s_cur and s_new and is_newer(s_new, s_cur))
    if not has_d and not has_s:
        return 0  # 无新版 / 拿不到版本 → 完全静默
    parts = []
    if has_d:
        parts.append("桌面端 v%s → v%s" % (d_cur, d_ver))
    if has_s:
        parts.append("服务器 v%s → v%s" % (s_cur, s_new))
    log("启动检查发现新版本: %s（%s）" % ("；".join(parts), version_label()))
    notify("LitheTV 有新版本",
           "；".join(parts) + "。右键托盘菜单「软件更新」安装。")
    return 0


def manual_check():
    """手动检查：明确告知两个通道结果（不可达也只写日志 + 温和提示）。"""
    d_new, s_new, d_cur, s_cur = _check_channels()
    d_ver = d_new[0] if d_new else None
    has_d = bool(d_ver and is_newer(d_ver, d_cur))
    has_s = bool(s_cur and s_new and is_newer(s_new, s_cur))
    if not d_ver and not s_new:
        notify("LitheTV 更新", "暂时无法连接更新服务器（详见 tray.log）")
        return 0
    if has_d or has_s:
        parts = []
        if has_d:
            parts.append("桌面端 v%s → v%s" % (d_cur, d_ver))
        if has_s:
            parts.append("服务器 v%s → v%s" % (s_cur, s_new))
        notify("LitheTV 发现新版本",
               "；".join(parts) + "。右键托盘菜单安装。")
    else:
        notify("LitheTV", "已是最新版本（%s）" % version_label())
    return 0


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "--update"
    if not acquire_lock():
        return
    if mode == "--startup":
        startup_check()
    elif mode == "--check":
        manual_check()
    elif mode == "--update-server":
        do_server_update()
    else:
        do_update()


if __name__ == "__main__":
    main()
