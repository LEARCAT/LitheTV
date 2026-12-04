#!/usr/bin/env python3
"""LitheTV 托盘控制器：托盘菜单、播放窗口、服务重启/状态/退出。"""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

# FHS 布局：APP_DIR 是只读程序目录（脚本自身所在），BASE 是可写数据目录（XDG）。
APP_DIR = Path(__file__).resolve().parent
BASE = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "lithetv"
try:
    BASE.mkdir(parents=True, exist_ok=True)
except OSError:
    pass
START_SH = APP_DIR / "start.sh"
URL = "http://127.0.0.1:8080"
STATUS_URL = URL + "/api/status"
PID_FILE = BASE / "tray.pid"
LOG_FILE = BASE / "tray.log"
ICON_FILE = APP_DIR / "tray-icon.png"
NODE_PATTERN = "app/server.js"
WINDOW_NAME = "LibreTV - 免费在线视频搜索与观看平台"

ICON = None


def log(message):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + str(message) + "\n")
    except OSError:
        pass


def notify(title, message):
    """用 notify-send 发送带 LitheTV 图标的通知。

    关键：不能用 QSystemTrayIcon.showMessage —— 它在 Linux 上不会把 QIcon
    传给 D-Bus 通知服务，DDE 会退回显示默认齿轮图标。notify-send -i 会把
    图标写进 Notify() 的 app_icon 参数，DDE 才能正确显示 LitheTV logo。
    """
    try:
        # 应用名与图标名统一用 LitheTV / lithetv；image-path 指向新图标副本，
        # 双保险确保通知左上角显示最新 logo。
        cmd = ["notify-send", "-a", "LitheTV", "-i", "lithetv"]
        new_icon = APP_DIR / "icon-new.png"
        if new_icon.exists():
            cmd += ["-h", "string:image-path:" + str(new_icon)]
        elif ICON_FILE.exists():
            cmd += ["-h", "string:image-path:" + str(ICON_FILE)]
        cmd += [title, message]
        subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def http_status():
    try:
        with urllib.request.urlopen(STATUS_URL, timeout=3) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception:
        return None


def server_pids():
    """定位服务进程：优先 service.pid（start.sh 写出），再遍历 /proc 精确匹配。"""
    pids = []
    pid_file = BASE / "service.pid"
    try:
        raw = pid_file.read_text(encoding="utf-8").strip()
        if raw.isdigit():
            pid = int(raw)
            try:
                cmdline = (Path("/proc/%s/cmdline" % pid).read_bytes().decode(
                    "utf-8", "replace"
                ))
                if "server.js" in cmdline:
                    pids.append(pid)
            except OSError:
                # 某些环境读不到 /proc，但仍信任 service.pid
                pids.append(pid)
    except OSError:
        pass
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        entries = []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().decode("utf-8", "replace")
        except OSError:
            continue
        if "app/server.js" in cmdline and "node" in cmdline:
            pids.append(int(entry.name))
    return sorted(set(pids))


def stop_service():
    """关闭服务并确认彻底停止：进程退出且 8080 不再响应。"""
    pids = server_pids()
    log("停止服务，目标进程: %s" % (pids or "无"))
    killed_any = False
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            killed_any = True
            log("已向服务进程发送停止信号: %s" % pid)
        except OSError as exc:
            log("进程 %s 信号发送失败（可能已退出）: %s" % (pid, exc))
    # 无论进程是否可见，都以端口释放为最终判据；必要时用 fuser 释放 8080
    for _ in range(80):
        if http_status() is None:
            log("已确认服务完全停止（端口 8080 已释放）")
            return True
        subprocess.run(
            ["fuser", "-k", "-n", "tcp", "8080"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.25)
    log("警告：服务停止超时（端口仍在响应）")
    return False


def start_service():
    if http_status():
        return True
    try:
        env = os.environ.copy()
        env["LIBRETV_DATA"] = str(BASE)
        with open(LOG_FILE, "a", encoding="utf-8") as handle:
            subprocess.Popen(
                ["bash", str(START_SH)],
                cwd=str(APP_DIR),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as exc:
        log("启动服务失败: %s" % exc)
        return False
    for _ in range(200):
        if http_status():
            log("服务已启动")
            return True
        time.sleep(0.15)   # 轮询就绪即走（最快 0.15s），对齐短剧猫提速
    log("服务启动超时")
    return False


def ensure_service():
    if not start_service():
        notify("LitheTV", "服务启动失败，请查看 tray.log")
        return False
    return True


def find_player_windows():
    try:
        result = subprocess.run(
            ["xdotool", "search", "--onlyvisible", "--name", WINDOW_NAME],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
        windows = []
        for item in result.stdout.split():
            if not item.isdigit():
                continue
            name = subprocess.run(
                ["xdotool", "getwindowname", item],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=3,
            ).stdout.strip()
            if "Tray" in name or "托盘" in name:
                continue
            # 严格校验：窗口标题必须完整包含播放器标题，避免误匹配名称相近的其它窗口
            if WINDOW_NAME not in name:
                continue
            windows.append(item)
        return windows
    except (OSError, subprocess.SubprocessError):
        return []


def activate_window(window_id):
    subprocess.run(
        ["xdotool", "windowmap", window_id],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        ["xdotool", "windowactivate", "--sync", window_id],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def open_player():
    # 调用系统默认浏览器（xdg-open 依据 xdg-settings 的默认浏览器设置）
    args = ["xdg-open", URL]
    try:
        subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        log("已调用默认浏览器打开播放器: %s" % " ".join(args))
    except OSError as exc:
        log("打开播放器失败: %s" % exc)
        notify("LitheTV", "打开播放器失败: %s" % exc)
        return False
    # 等待新窗口出现并激活；默认浏览器即便没匹配到标题也视为已成功打开
    for _ in range(20):
        windows = find_player_windows()
        if windows:
            activate_window(windows[-1])
            log("已激活播放窗口: %s" % windows[-1])
            break
        time.sleep(0.5)
    return True


def toggle_player():
    ensure_service()
    windows = find_player_windows()
    if windows:
        activate_window(windows[-1])
        log("切换到已有播放窗口: %s" % windows[-1])
    else:
        log("未发现播放窗口，启动新播放器")
        if not open_player():
            notify("LitheTV", "未能打开播放窗口，请查看 tray.log")


def restart_service():
    """重启服务完整流程：关闭 -> 确认停止 -> 启动 -> 确认运行。"""
    log("===== 重启服务：步骤 1/4 关闭服务 =====")
    stopped = stop_service()
    if not stopped:
        notify("LitheTV", "重启失败：旧服务未能停止")
        log("重启中止：无法确认旧服务已停止")
        return

    log("===== 重启服务：步骤 2/4 确认已停止 =====")
    if http_status() is not None:
        notify("LitheTV", "重启失败：端口仍被占用")
        log("重启中止：http_status 仍有响应")
        return
    log("已确认服务停止，端口空闲")

    log("===== 重启服务：步骤 3/4 启动服务 =====")
    started = start_service()
    if not started:
        notify("LitheTV", "重启失败：服务未能启动")
        log("重启失败：服务启动超时")
        return

    log("===== 重启服务：步骤 4/4 确认运行状态 =====")
    info = http_status()
    if info:
        version = info.get("version", "未知版本")
        log("重启完成，服务运行中 v%s" % version)
        notify("LitheTV", "服务已重启并确认运行中 · v%s\n%s" % (version, URL))
        windows = find_player_windows()
        if windows:
            activate_window(windows[-1])
            subprocess.run(
                ["xdotool", "key", "--window", windows[-1], "F5"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    else:
        notify("LitheTV", "重启后状态异常，请查看 tray.log")
        log("重启后 http_status 无响应")


def read_password():
    """从 .env 读取登录密码（不在代码里硬编码，改密码后自动生效）。"""
    try:
        for line in (BASE / ".env").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("PASSWORD="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def local_ip():
    """获取本机局域网 IP（UDP 连公网不发包 -> hostname -I -> 遍历网卡，逐级回退）。"""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("223.5.5.5", 80))
        ip = sock.getsockname()[0]
        sock.close()
        if ip and ip != "127.0.0.1":
            return ip
    except OSError:
        pass
    try:
        result = subprocess.run(
            ["hostname", "-I"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=3,
        )
        for ip in result.stdout.split():
            if re.match(r"^(\d{1,3}\.){3}\d{1,3}$", ip) and ip != "127.0.0.1":
                return ip
    except (OSError, subprocess.SubprocessError):
        pass
    return "127.0.0.1"


def read_port():
    """从 .env 读取端口，缺省 8080。"""
    try:
        for line in (BASE / ".env").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("PORT="):
                port = line.split("=", 1)[1].strip()
                if port.isdigit():
                    return port
    except OSError:
        pass
    return "8080"


def show_status():
    info = http_status()
    if info:
        version = info.get("version", "未知版本")
        protected = "已启用密码" if info.get("passwordRequired") else "未启用密码"
        password = read_password()
        pwd_line = "登录密码：%s\n" % password if password else ""
        lan = "http://%s:%s" % (local_ip(), read_port())
        message = "运行中 · v%s · %s\n%s局域网：%s\n本机：%s" % (
            version, protected, pwd_line, lan, URL
        )
        notify("LitheTV 服务状态", message)
        log("状态查询: 运行中 v%s, 局域网 %s" % (version, lan))
    else:
        notify("LitheTV 服务状态", "服务未运行")
        log("状态查询: 未运行")


def quit_service():
    log("收到退出服务请求")
    stop_service()
    try:
        PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    notify("LitheTV", "服务已退出")
    if ICON is not None:
        ICON.stop()


def make_icon():
    if ICON_FILE.exists():
        return
    # FHS 只读程序目录写不了；生成到可写数据目录作为兜底。
    target = ICON_FILE
    if not os.access(str(APP_DIR), os.W_OK):
        target = BASE / "tray-icon.png"
        if target.exists():
            return
    try:
        from PIL import Image, ImageDraw, ImageFilter

        size = 128
        # 圆角遮罩
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [6, 6, size - 6, size - 6], radius=30, fill=255
        )
        # 对角渐变背景
        gradient = Image.new("RGBA", (size, size))
        draw = ImageDraw.Draw(gradient)
        top = (26, 54, 140)
        bottom = (124, 58, 237)
        for y in range(size):
            t = y / (size - 1)
            color = tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3))
            draw.line([(0, y), (size, y)], fill=color + (255,))
        image = Image.composite(
            gradient, Image.new("RGBA", (size, size), (0, 0, 0, 0)), mask
        )

        # 播放三角的柔和阴影
        shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).polygon(
            [(52, 40), (52, 92), (100, 66)], fill=(0, 0, 0, 110)
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(7))
        image = Image.alpha_composite(image, shadow)

        # 白色播放三角
        draw = ImageDraw.Draw(image)
        draw.polygon([(49, 36), (49, 88), (95, 62)], fill="white")
        draw.rounded_rectangle([49, 36, 54, 88], radius=2, fill="white")
        image.save(target)
        log("已生成新托盘图标: %s" % target)
    except ImportError as exc:
        log("生成图标失败: %s" % exc)


def run_tray():
    global ICON
    make_icon()
    try:
        import pystray
        from PIL import Image
    except ImportError as exc:
        log("托盘依赖缺失: %s" % exc)
        notify("LitheTV", "托盘依赖缺失，请查看 tray.log")
        return
    try:
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass
    menu = pystray.Menu(
        pystray.MenuItem("播放窗口", lambda icon, item: toggle_player(), default=True),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("重启服务", lambda icon, item: restart_service()),
        pystray.MenuItem("服务状态", lambda icon, item: show_status()),
        pystray.MenuItem("退出服务", lambda icon, item: quit_service()),
    )
    ICON = pystray.Icon("LitheTV", Image.open(ICON_FILE), "LitheTV Service", menu)
    log("托盘已启动")
    ICON.run()


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else "--tray"
    if command == "--player":
        toggle_player()
    elif command == "--restart":
        restart_service()
    elif command == "--status":
        show_status()
    elif command == "--stop":
        quit_service()
    elif command == "--ensure-service":
        ensure_service()
    elif command == "--make-icon":
        make_icon()
    else:
        run_tray()


if __name__ == "__main__":
    main()
