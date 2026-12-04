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
exec "$APP_DIR/runtime/node" "$APP_DIR/app/server.js"
