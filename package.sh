#!/bin/bash
# LitheTV deb 打包脚本（参考轻格壁纸 lithescape-release/package.sh 的产物管理约定）
#
# 产物存放约定（与 lithescape / lithezones 统一）：
#   · 本仓库（lithetv-release）是发布仓库，保持「纯源码、零产物」，deb 不落在仓库内。
#   · deb 一律输出到开发目录 ../lithetv/（唯一存放处），避免同一版本在多处重复存放；
#     不放到 ~/Downloads，防止误删。需要传参指定其它输出目录时： ./package.sh [输出目录]
#   · 版本号单一来源：VERSION 文件；control 由脚本自动写入，避免多处硬编码不同步。
#   · 素材唯一来源：source/ 下的 wrapper、脚本、app、runtime、图标、默认源。
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE"

VERSION="$(tr -d '[:space:]' < VERSION)"
[ -n "$VERSION" ] || { echo "VERSION 文件为空"; exit 1; }
echo "==> 打包版本: $VERSION"

SRC=source
DEB=deb
SHARE="$DEB/usr/share/lithetv"

# 1) 从 source/ 同步素材到 FHS 构建树
cp "$SRC/lithetv"                 "$DEB/usr/bin/lithetv"
cp "$SRC/start.sh"                "$SHARE/start.sh"
for f in lithetv_tray.py lithetv_qt_tray.py lithetv_updater.py lithetv_share.py patch_shared_sources.py; do
    cp "$SRC/$f" "$SHARE/$f"
done
# 默认源模板（wrapper 首次运行时复制到 XDG 数据目录）
cp "$SRC/shared-sources.json"         "$SHARE/default-sources.json"
cp "$SRC/shared-subscriptions.json"   "$SHARE/default-subscriptions.json"
# 上游产物：app（网页本体）+ runtime（内置 Node）
rm -rf "$SHARE/app" "$SHARE/runtime"
cp -r "$SRC/app" "$SHARE/app"
cp -r "$SRC/runtime" "$SHARE/runtime"
# 图标 + 来源声明
# 托盘脚本 ICON_FILE 指向 APP_DIR/tray-icon.png，必须随程序目录一起安装，
# 否则 Qt 加载到空图标 → 托盘只有文字（No Icon set）。
# 两张 PNG 均由 lithetv-tray-papirus-stretch.svg 渲染（Papirus 原图元素，整图拉伸填满、去软阴影）。
cp "$SRC/tray-icon.png" "$SHARE/tray-icon.png"
cp "$SRC/icon-new.png"  "$SHARE/icon-new.png"
cp NOTICE.md "$DEB/usr/share/doc/lithetv/NOTICE.md"
# 桌面版本文件：更新器读取它，与服务器版本（app/package.json）分开显示
cp VERSION "$SHARE/VERSION"

# 默认密码配置模板（安装时 debconf 会覆盖为最终值）
cat > "$SHARE/.env.default" <<EOF
PASSWORD=89887523
PORT=8080
EOF

# 2) 从矢量源直接渲染 10 种尺寸 hicolor 图标
#    矢量渲染避免小尺寸缩放发虚（托盘/启动器共用同一清晰源）。
SVG="source/lithetv-tray-papirus-stretch.svg"
for s in 16 22 24 32 48 64 96 128 256 512; do
    d="deb/usr/share/icons/hicolor/${s}x${s}/apps"
    mkdir -p "$d"
    rsvg-convert -w "$s" -h "$s" "$SVG" -o "$d/lithetv.png"
done
# pixmaps 也用矢量渲染，作为通知/主题兜底图标
rsvg-convert -w 48 -h 48 "$SVG" -o "$DEB/usr/share/pixmaps/lithetv.png"
# 程序目录内图标：应用图标 48px、托盘兜底 ICON_FILE 64px，均由同一 SVG 渲染。
rsvg-convert -w 64 -h 64 "$SVG" -o "$SRC/tray-icon.png"
rsvg-convert -w 48 -h 48 "$SVG" -o "$SRC/icon-new.png"
cp "$SRC/tray-icon.png" "$SHARE/tray-icon.png"
cp "$SRC/icon-new.png"  "$SHARE/icon-new.png"
# 各尺寸原生图：主题图标缺失时，托盘回退路径按这些原生 PNG 取图，
# 避免把 64px 缩到 22px 导致边缘发糊（lithetv_qt_tray.py 回退分支读取）。
for s in 16 22 24 32 48 64; do
    rsvg-convert -w "$s" -h "$s" "$SVG" -o "$SRC/tray-icon-$s.png"
    cp "$SRC/tray-icon-$s.png" "$SHARE/tray-icon-$s.png"
done

# 3) 权限
# 关键：构建环境 umask 可能是 077，cp -r 复制的 app/runtime 文件会继承 600，
# dpkg 安装后浏览器（普通用户）读不到 JS/PNG → 网页 logo 破图、静态资源全挂。
# 统一归一：目录 755、普通文件 644、node 可执行文件 755。与旧包一致。
find "$SHARE/app" "$SHARE/runtime" -type d -exec chmod 755 {} + 2>/dev/null || true
find "$SHARE/app" "$SHARE/runtime" -type f -exec chmod 644 {} + 2>/dev/null || true
chmod 755 "$SHARE/runtime/node" "$SHARE/app/server.js" 2>/dev/null || true
# rsvg-convert 生成的文件同样继承 umask，显式固定 644，与旧包一致。
chmod 644 "$DEB"/usr/share/icons/hicolor/*/apps/lithetv.png \
          "$DEB/usr/share/pixmaps/lithetv.png" \
          "$SHARE"/tray-icon*.png "$SHARE"/icon-new.png 2>/dev/null || true
chmod 755 "$DEB/usr/bin/lithetv" "$SHARE"/*.py "$SHARE/start.sh" \
          "$SHARE/runtime/node" "$DEB/DEBIAN"/* 2>/dev/null || true
# VERSION 必须是 644：更新器读它显示“桌面端 vX.Y.Z”，600 会显示成“桌面端 v?”
# （2026-12-04 通知截图问题：源文件 600 + umask 077 → 装进系统仍是 600）。
chmod 644 "$DEB/usr/share/applications/lithetv.desktop" \
          "$DEB/usr/share/pixmaps/lithetv.png" \
          "$DEB/usr/share/doc/lithetv/NOTICE.md" \
          "$SHARE/VERSION" \
          "$SHARE/default-sources.json" "$SHARE/default-subscriptions.json" \
          "$SHARE/.env.default"

# 4) 同步 control 版本号
sed -i "s/^Version:.*/Version: $VERSION/" "$DEB/DEBIAN/control"

# 5) 输出到开发目录（唯一存放处，与轻格分窗 ../lithescape 一致）
DEV_DIR="$(dirname "$HERE")/lithetv"
OUT_DIR="${1:-$DEV_DIR}"
mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
DEB_FILE="$OUT_DIR/lithetv_${VERSION}_amd64.deb"
dpkg-deb --build --root-owner-group "$DEB" "$DEB_FILE"

echo "==> 已生成 $DEB_FILE"
