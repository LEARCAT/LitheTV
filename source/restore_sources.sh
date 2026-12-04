#!/bin/bash
# 修复"重装后点播源消失"：系统 app 被旧更新器覆盖成上游原版（无共享源补丁），
# 用 deb 内自带的补丁版 app 替换回去。不动任何用户数据。
set -u
SRC=/home/LEARCAT/.workbuddy/binaries/tmp/lithetv-upstream/deb-app-2242/usr/share/lithetv/app
DST=/usr/share/lithetv/app
BAK=/home/LEARCAT/.workbuddy/binaries/tmp/lithetv-upstream/sys-app-current-unpatched
LOG=/home/LEARCAT/WorkBuddy/2026-11-22-10-36-57/lithetv-release/source/restore_sources.log
: > "$LOG"
say() { echo "$*" | tee -a "$LOG"; }

say "=== LitheTV 恢复共享源补丁 $(date) ==="
if [ ! -f "$SRC/.next/server/app/api/status/route.js" ]; then
    say "错误：补丁版 app 源不存在: $SRC"; exit 1
fi
if ! grep -q LIBRETV_DATA "$SRC/.next/server/app/api/status/route.js"; then
    say "错误：源 app 没有补丁标记"; exit 1
fi
say "用户源数据: $(python3 -c 'import json;print(len(json.load(open("/home/LEARCAT/.local/share/lithetv/shared-sources.json"))))' 2>/dev/null) 个（不会改动）"

say "--- 1) 停止服务 ---"
python3 /usr/share/lithetv/lithetv_tray.py --stop 2>&1 | tee -a "$LOG" || true

say "--- 2) 事务替换系统 app（会弹一次密码框）---"
SCRIPT="rm -rf '$DST.new' '$DST.old'; cp -a '$SRC' '$DST.new' && mv '$DST' '$DST.old' && mv '$DST.new' '$DST' && rm -rf '$DST.old'"
pkexec deepin-immutable-ctl admin exec -- sh -c "$SCRIPT" 2>&1 | tee -a "$LOG"
RC=${PIPESTATUS[0]}
say "替换 rc=$RC"

say "--- 3) 验证补丁落地 ---"
P1=$(grep -c LIBRETV_DATA "$DST/.next/server/app/api/status/route.js" 2>/dev/null || echo 0)
P2=$(grep -c LIBRETV_DATA "$DST/.next/server/app/api/source/test/route.js" 2>/dev/null || echo 0)
say "status 补丁标记=$P1, source/test 补丁标记=$P2"
if [ "$P1" = "0" ] || [ "$P2" = "0" ]; then
    say "补丁未落地！尝试回退旧 app"
    pkexec deepin-immutable-ctl admin exec -- sh -c "rm -rf '$DST'; cp -a '$BAK' '$DST'" 2>&1 | tee -a "$LOG" || true
    say "已回退。请把日志发我。"
    exit 1
fi

say "--- 4) 启动服务 ---"
python3 /usr/share/lithetv/lithetv_tray.py --ensure-service 2>&1 | tee -a "$LOG" || true
sleep 2
say "--- 5) 验证 status 接口源数量 ---"
curl -s -m 5 http://127.0.0.1:8080/api/status 2>/dev/null | python3 -c 'import sys,json; d=json.load(sys.stdin); print("defaultSources:", len(d.get("defaultSources",[])), "个; version:", d.get("version"))' 2>&1 | tee -a "$LOG"
say "=== 完成。打开 http://127.0.0.1:8080 确认源是否恢复 ==="
