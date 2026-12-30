# 轻格视频 LitheTV

一个基于 **LibreTV**（LibreSpark/LibreTV，AGPL-3.0）上游官方 standalone 产物做的桌面集成封装。本地起一个 Web 服务（默认 8080），托盘常驻，点一下打开播放窗口；局域网内其它设备访问本机地址即可共用同一套影视源。

- 当前版本：**0.1.04**（桌面封装版本）
- 内嵌服务器版本：**2.24.6**（上游 LibreTV）
- 适用环境：deepin V25 / UOS / Debian / Ubuntu，amd64
- 许可证：AGPL-3.0-or-later（沿用上游）；本项目自行编写部分随上游同许可证
- 来源声明：[NOTICE.md](NOTICE.md)

## 功能

- **本地 Web 服务**：内置 Node.js 运行时，无需系统安装 Node；默认端口 8080，访问密码安装时必填。
- **PyQt6 原生托盘**：播放窗口 / 重启服务 / 服务状态 / 软件更新 / 退出服务；左键双击唤起播放窗口，按完整标题精确匹配、已有窗口优先切换。
- **局域网共享源**：本机网页里增删改源或订阅会自动写回共享文件，局域网终端打开页面自动加载服务器源，无需逐台维护；仅服务器本机可写，其它终端只读。
- **双通道更新**（统一入口：托盘「软件更新」，一次点击两个通道都走完）：
  - **桌面端**：读本项目 `learcat/lithetv` 的 Gitee / GitHub releases 双源取高，下载 `lithetv_x.xx_amd64.deb`，提权 `dpkg -i` 安装（`sudo -n` → `pkexec` 弹框 → 系统安装器兜底），跟轻格壁纸/分窗一致。
  - **服务器**：读上游 `LibreSpark/LibreTV` 的 GitHub releases（+ghfast 镜像，上游无 Gitee 仓库），下载 standalone 包 + SHA256 校验，在临时目录打共享源补丁后封成独立包 `lithetv-app`，装到独立目录 `/usr/share/lithetv-server/app`（与桌面主包 `/usr/share/lithetv/app` 文件清单零重叠，避免 dpkg 报文件归属冲突），用 `deepin-immutable-ctl admin exec -- dpkg -i` 安装（普通发行版直接 `dpkg -i`），再重启验证。`start.sh` 优先使用独立服务器目录、未安装时回退主包内嵌 app；两个通道都无新版才提示“已是最新版本”。
  - 托盘启动 5 秒后静默检查两个通道，有新版才弹一条通知；简洁通知无进度条。
- **双版本号**：桌面端版本（0.1.04，本仓库发布）与服务器版本（2.24.6，跟随上游）分开显示，通知里两个都写出来。
- **deepin 只读 /usr 适配**：两个通道统一走 dpkg 事务入口（`admin exec -- dpkg -i`），与轻格短剧/轻格壁纸同一机制。旧版用 `cp -r` 替换整个 `app/` 目录会被只读 overlay 拒绝（短剧猫只覆盖单个二进制文件所以正常），改为先把打好补丁的 app 封成 deb 再交给 dpkg；而若该 deb 与桌面主包写同一路径，dpkg 又会拒绝跨包覆盖同一文件（2026-12-30 事故），故进一步把服务器 app 拆到独立目录 `/usr/share/lithetv-server/app`。安装后校验版本与 status / source\_test / 前端三处共享源补丁标记，缺一即中止。

## 安装

图形方式：双击 `lithetv_0.1.04_amd64.deb`，用系统安装器安装（弹密码框时输入开机密码）。

命令行方式：

```bash
sudo dpkg -i lithetv_0.1.04_amd64.deb
sudo apt-get install -f   # 缺依赖时
```

安装过程中 debconf 会要求选择密码方式：默认密码 `89887523`，或手动输入自定义密码（必填）。安装后可用 `sudo dpkg-reconfigure lithetv` 重设。

启动方式：应用菜单搜索「LitheTV」，或命令行执行 `lithetv`。启动后访问 `http://localhost:8080`（局域网用 `http://<本机IP>:8080`）。

从旧版 LibreTV 升级时，首次启动会自动把 `~/.local/share/libretv` 的源、订阅、密码迁移到 `~/.local/share/lithetv`，**旧目录完整保留**做备份。

## 从源码构建

需要 Python 3、`rsvg-convert`、`dpkg-deb`，以及上游 LibreTV 的 standalone 产物（`app/`）和内置 Node 运行时（`runtime/`）：

```bash
bash package.sh
```

构建脚本从 `source/` 同步素材到 FHS 构建树 `deb/`，渲染 10 种尺寸的 hicolor 图标，版本号取自 `VERSION` 文件，最终在项目上级目录生成 `lithetv_<版本>_amd64.deb`。也可传参指定输出目录：`./package.sh /path/to/output`。

## 目录结构

```
source/         封装层源码：wrapper、托盘、共享源补丁、更新器、图标矢量源、默认源
source/app/     上游 LibreTV standalone 产物（原版 + 共享源补丁，勿改品牌字符串）
source/runtime/ 内置 Node.js 运行时
deb/            FHS 构建树：DEBIAN 维护脚本、usr/bin 命令入口、图标、应用菜单
package.sh      deb 打包脚本
VERSION         桌面版本号（单一来源）
NOTICE.md       上游来源与许可证声明
```

产物管理约定与轻格系列一致：**本仓库纯源码、零产物**，`.deb` 统一输出到开发目录 `../lithetv/`（唯一存放处），不放 `~/Downloads`。

## 配置

运行数据位于 `~/.local/share/lithetv/`（XDG_DATA_HOME 优先）：

- `shared-sources.json`：局域网共享源列表
- `shared-subscriptions.json`：共享订阅列表
- `.env`：访问密码与端口
- `tray.log`：托盘与更新器日志（排查问题用）

## 反馈

使用时遇到问题，附上 deepin/UOS 版本、`/usr/bin/python3 --version`、`~/.local/share/lithetv/tray.log` 相关片段、截图和复现步骤，会更容易定位。目前主要在 deepin V25 上开发和验证，其他发行版/桌面环境未做充分测试。

本项目基于上游 LibreTV 二次封装，仅供学习与个人使用，严禁商业用途；播放内容版权归原平台所有。
