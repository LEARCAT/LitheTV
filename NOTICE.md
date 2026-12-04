# 项目来源说明

## 上游项目

本项目的核心程序（LibreTV 网页应用本体，即 `/usr/share/lithetv/app/` 与内置 Node.js 运行时）来自：

- **项目名称**：LibreTV —— 免费在线视频搜索与观看平台（Next.js 重构版）
- **作者/组织**：LibreSpark
- **仓库**：https://github.com/LibreSpark/LibreTV
- **版本来源**：上游 Releases 的 `libretv-<版本>-standalone.tar.gz` 官方预构建产物
- **许可证**：AGPL-3.0-or-later

上游项目是开源作品，软件本身不存储、不上传、不分发任何视频内容，
所有内容均来源于网络公开接口。完整声明见上游仓库 README 与 LICENSE。

## 双版本号说明

本项目有两套版本号，各自独立：

- **桌面版本**（当前 0.1.00）：LitheTV 桌面封装的版本，随本仓库 Release 发布。
- **服务器版本**（当前内嵌 2.24.1）：上游 LibreTV 的版本，即 `app/package.json`
  里的 `version`。托盘「软件更新」跟随上游发布升级这个版本，通知里两个版本都会显示。

## 本项目做了什么

本项目是在上游官方 standalone 产物基础上做的**桌面集成封装**，未修改上游核心程序的业务逻辑：

1. **系统托盘**：用 PyQt6 的 `QSystemTrayIcon` 实现原生托盘，提供
   「播放窗口 / 重启服务 / 服务状态 / 软件更新 / 退出服务」菜单；左键唤起播放窗口，
   按完整标题精确匹配、已有窗口优先切换。窗口匹配字符串沿用上游网页标题
   `LibreTV - 免费在线视频搜索与观看平台`，不做改名。
2. **一键命令入口**：`/usr/bin/lithetv` 一条命令完成「初始化数据目录 → 起服务 →
   托盘 → 打开播放窗口」，并支持子命令转发给控制器。数据目录由旧版
   `~/.local/share/libretv` 自动迁移到 `~/.local/share/lithetv`，旧目录保留。
3. **局域网共享源（后端补丁）**：通过 `patch_shared_sources.py` 给官方产物打
   幂等补丁，让 `/api/status` 从共享文件实时读取源与订阅，本机增删改源自动写回，
   所有局域网终端自动同步；仅服务器本机可写（IP 校验）。补丁读取的环境变量
   沿用内部契约名 `LIBRETV_DATA`，仅作路径传递，不代表品牌。
4. **软件更新器**：多源取高（GitHub + ghfast 镜像）、失败静默、启动静默提醒、
   简洁通知（无进度条）、断点续传、SHA256 校验，替换后强校验版本与共享源补丁
   标记是否落地，最后自动重打共享源补丁。针对 deepin/UOS 只读 `/usr` 提供
   `deepin-immutable-ctl admin exec` 等三条替换路径。
5. **deb 打包与 FHS 布局**：程序资源放 `/usr/share/lithetv`，运行数据放
   XDG 数据目录 `~/.local/share/lithetv`，按 Debian FHS 标准封装。

一句话概括：**用上游官方的网页应用本体 + 本项目自行编写的托盘/共享源/更新/打包外围，
做成符合 Linux 桌面习惯的 deb 安装包。**

## 版权与责任

- 上游 LibreTV 网页程序的版权归 LibreSpark 及上游项目贡献者所有，遵循 AGPL-3.0-or-later。
- 本项目的托盘、共享源补丁、更新器、命令入口与打包脚本为本项目自行编写，随上游同许可证提供。
- 按 AGPL-3.0 要求：上游源码可从 https://github.com/LibreSpark/LibreTV 获取。
- 本项目**仅供学习与个人使用，严禁商业用途**；播放内容版权归原作者及原平台所有。
- 使用本项目即表示已阅读并同意上游项目的许可证与免责声明。
