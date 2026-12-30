#!/usr/bin/env bash
# LitheTV 服务启动脚本（FHS 布局）
#   APP_DIR  = 本脚本所在目录（/usr/share/lithetv，只读）：app/ 与 runtime/
#   DATA_DIR = 可写数据目录（~/.local/share/lithetv，由 LIBRETV_DATA 传入）
set -a
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
DATA_DIR="${LIBRETV_DATA:-${XDG_DATA_HOME:-$HOME/.local/share}/lithetv}"
mkdir -p "$DATA_DIR"
if [ -f "$DATA_DIR/.env" ]; then
    source "$DATA_DIR/.env"
fi
set +a
echo $$ > "$DATA_DIR/service.pid"
# 服务器更新包 lithetv-app 装在独立目录 /usr/share/lithetv-server/app，
# 与主包内嵌的 $APP_DIR/app 彻底分离（避免两个 deb 文件清单重叠导致 dpkg 拒绝）。
# 优先使用独立服务器目录，未安装时回退到主包内嵌 app。
LIVE_APP="/usr/share/lithetv-server/app"
[ -f "$LIVE_APP/server.js" ] || LIVE_APP="$APP_DIR/app"
exec "$APP_DIR/runtime/node" "$LIVE_APP/server.js"
