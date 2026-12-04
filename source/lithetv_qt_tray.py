#!/usr/bin/env python3
"""LitheTV 系统托盘（PyQt6 原生 QSystemTrayIcon）。

DDE 是 Qt 桌面，Qt 会自己用 SNI 协议和 dock 通信，图标与右键菜单都是
原生实现，比手写 SNI 的字节序/签名可靠得多。

- 左键点击图标 -> 播放窗口（切换已开窗口，没有则用默认浏览器打开）
- 右键菜单 -> 播放窗口 / 重启服务 / 服务状态 / 软件更新 / 退出服务
- 通知用 notify-send -i 显式传图标；单实例文件锁防止出现两个托盘
"""

import fcntl
import os
import subprocess
import sys

from PyQt6.QtWidgets import QApplication, QSystemTrayIcon, QMenu
from PyQt6.QtGui import QIcon
from PyQt6.QtCore import QTimer
from pathlib import Path

import lithetv_tray as ctl

# 单实例锁文件：同一时刻只允许一个托盘进程持有，杜绝重复图标
LOCK_FILE = ctl.BASE / "tray.lock"
_lock_handle = None


def acquire_single_instance_lock():
    """获取独占文件锁；拿不到说明已有托盘在跑，本进程立即退出。"""
    global _lock_handle
    try:
        handle = open(LOCK_FILE, "w")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        handle.write(str(os.getpid()))
        handle.flush()
        _lock_handle = handle
        return True
    except (OSError, BlockingIOError):
        ctl.log("已有托盘实例在运行，本进程退出（防止重复图标）")
        return False


class LitheTVTray:
    def __init__(self, app):
        self.app = app
        # 优先用 hicolor 主题图标：QIcon 会按托盘实际尺寸选原生 PNG，
        # 避免把 64px 大图缩到 22px 造成边缘发虚。图标由 SVG 按各尺寸直接渲染。
        theme_icon = QIcon.fromTheme("lithetv")
        if not theme_icon.isNull():
            self.icon = theme_icon
        else:
            # 回退：优先用程序目录内按各尺寸原生渲染的 PNG。
            # QIcon.addFile 会把每个尺寸都登记，Qt 按托盘请求尺寸挑原生图，
            # 避免把 64px 大图缩到 22px 造成半透明边发糊。
            icon = QIcon()
            added = False
            for size in (16, 22, 24, 32, 48, 64):
                sized = ctl.APP_DIR / f"tray-icon-{size}.png"
                if sized.exists():
                    icon.addFile(str(sized))
                    added = True
            self.icon = icon if added else QIcon(str(ctl.ICON_FILE))
        if self.icon.isNull():
            fallback = Path("/usr/share/pixmaps/lithetv.png")
            if fallback.exists():
                self.icon = QIcon(str(fallback))
        self.tray = QSystemTrayIcon(self.icon)
        self.tray.setToolTip("LitheTV 服务")

        menu = QMenu()
        menu.addAction("播放窗口", self.on_play)
        menu.addAction("重启服务", self.on_restart)
        menu.addAction("服务状态", self.on_status)
        # 软件更新一次走完两个通道：先桌面端 deb（自己的仓库），再服务器 app（上游）。
        menu.addAction("软件更新", self.on_update)
        menu.addAction("退出服务", self.on_quit)
        self.tray.setContextMenu(menu)

        # 左键/双击触发；Trigger 在多数桌面即左键单击
        self.tray.activated.connect(self.on_activated)
        # 通知统一走 notify-send -i（见 lithetv_tray.notify），
        # 不用 QSystemTrayIcon.showMessage：它在 Linux 不传图标给通知中心。
        # 记录本托盘 PID，供启动器精确清理
        try:
            ctl.PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
        except OSError:
            pass
        self.tray.show()
        ctl.log("Qt 托盘已显示（左键=播放窗口，右键=菜单，单实例锁已生效）")

        # 启动静默检查更新（仿短剧猫/轻格：延迟 5 秒后台跑，无新版完全不打扰）
        QTimer.singleShot(5000, self._startup_update_check)

    def _startup_update_check(self):
        """后台静默查一次更新；只有确实有新版才弹一条提醒。"""
        updater = ctl.APP_DIR / "lithetv_updater.py"
        if not updater.exists():
            return
        subprocess.Popen(
            [sys.executable, str(updater), "--startup"],
            cwd=str(ctl.APP_DIR), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
            start_new_session=True)

    def on_activated(self, reason):
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
            QSystemTrayIcon.ActivationReason.MiddleClick,
        ):
            ctl.log("托盘点击 -> 播放窗口")
            self.on_play()

    def on_play(self):
        ctl.toggle_player()

    def on_restart(self):
        ctl.restart_service()

    def on_status(self):
        ctl.show_status()

    def _run_updater(self, mode, label):
        """独立进程执行更新器，不阻塞托盘主循环。"""
        updater = ctl.APP_DIR / "lithetv_updater.py"
        if not updater.exists():
            ctl.log("更新器脚本不存在: %s" % updater)
            ctl.notify("LitheTV", "更新组件缺失，请查看 tray.log")
            return
        ctl.log("启动%s（独立进程, %s）" % (label, mode))
        try:
            subprocess.Popen(
                [sys.executable, str(updater), mode],
                cwd=str(ctl.APP_DIR),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except Exception as exc:
            ctl.log("启动更新器失败: %s" % exc)
            ctl.notify("LitheTV", "启动更新失败，请查看 tray.log")

    def on_update(self):
        """软件更新：桌面端 deb + 服务器 app 一起更新（一次点击两个通道）。"""
        self._run_updater("--update", "软件更新")

    def on_quit(self):
        ctl.log("Qt 托盘退出服务")
        QTimer.singleShot(0, self._quit)

    def _quit(self):
        ctl.stop_service()
        ctl.notify("LitheTV", "服务已退出")
        try:
            ctl.PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        self.tray.hide()
        self.app.quit()


def main():
    if not acquire_single_instance_lock():
        sys.exit(0)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        ctl.log("错误：系统托盘不可用")
        sys.exit(1)
    tray = LitheTVTray(app)  # noqa: F841  保持引用
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
