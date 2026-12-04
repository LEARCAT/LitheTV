#!/usr/bin/env python3
"""给 LitheTV 打"局域网共享源"整套补丁（幂等，可安全重复运行）。

三件事：
1) /api/status 的 defaultSources / defaultSubscriptions 从共享文件实时读取
   （终端打开页面自动加载服务器源，无需重启）。
2) 前端每次加载都重新应用服务器下发的源（原版只在登录那一刻应用）。
3) 服务器本机播放器里增删改源时，自动把源列表 POST 回服务器写入共享文件
   （无需手动维护共享源）；仅 127.0.0.1/localhost 访问时启用，其他终端只读。

用法：python3 patch_shared_sources.py
特性：幂等、逐文件备份(.ltvshared.bak)、失败回滚、JS 语法校验。
软件更新替换 app/ 后重新运行本脚本即可完整恢复全部功能。
"""
import pathlib
import shutil
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
NODE = str(BASE / "runtime" / "node")
BACKUP_SUFFIX = ".ltvshared.bak"

ROUTE = BASE / "app" / ".next" / "server" / "app" / "api" / "status" / "route.js"
SOURCE_TEST = BASE / "app" / ".next" / "server" / "app" / "api" / "source" / "test" / "route.js"
CHUNKS = BASE / "app" / ".next" / "static" / "chunks"

# ---------- 补丁 1：status 接口从共享文件读取 ----------
ROUTE_MARK = "shared-sources.json"
# 旧版补丁用硬编码相对路径（FHS 下会算到 /usr/），需升级为 LIBRETV_DATA 优先
OLD_READ_PATH = 'require("path").resolve(__dirname,"../../../../../..","shared-sources.json")'
OLD_READ_SUB_PATH = 'require("path").resolve(__dirname,"../../../../../..","shared-subscriptions.json")'
OLD_WRITE_PATH = 'require("path").resolve(__dirname,"../../../../../../../","shared-sources.json")'
OLD_WRITE_SUB_PATH = 'require("path").resolve(__dirname,"../../../../../../../","shared-subscriptions.json")'
DATA_READ = 'require("path").join(process.env.LIBRETV_DATA||require("path").resolve(__dirname,"../../../../../.."),"shared-sources.json")'
DATA_READ_SUB = 'require("path").join(process.env.LIBRETV_DATA||require("path").resolve(__dirname,"../../../../../.."),"shared-subscriptions.json")'
DATA_WRITE = 'require("path").join(process.env.LIBRETV_DATA||require("path").resolve(__dirname,"../../../../../../../"),"shared-sources.json")'
DATA_WRITE_SUB = 'require("path").join(process.env.LIBRETV_DATA||require("path").resolve(__dirname,"../../../../../../../"),"shared-subscriptions.json")'
OLD_SRC = "defaultSources:function(){let a=process.env.DEFAULT_SOURCES;"
NEW_SRC = (
    "defaultSources:function(){let a;"
    'try{a=require("fs").readFileSync(require("path").join(process.env.LIBRETV_DATA||require("path").resolve(__dirname,"../../../../../.."),"shared-sources.json"),"utf8")}'
    'catch(e){a=process.env.DEFAULT_SOURCES||""}'
)
OLD_SUB = "defaultSubscriptions:function(){let a=process.env.DEFAULT_SUBSCRIPTIONS;"
NEW_SUB = (
    "defaultSubscriptions:function(){let a;"
    'try{a=require("fs").readFileSync(require("path").join(process.env.LIBRETV_DATA||require("path").resolve(__dirname,"../../../../../.."),"shared-subscriptions.json"),"utf8")}'
    'catch(e){a=process.env.DEFAULT_SUBSCRIPTIONS||""}'
)

# ---------- 补丁 3a：source/test 增加同步写入分支 ----------
SYNC_MARK = "LTV_SHARE_SYNC"
ST_OLD = 'async function A(a){let b=(0,v.P)(a);if(b)return b;let c="";try{c=((await a.json()).url||"").trim().replace(/\\/+$/,"")}'
# 本机校验：只有服务器本机（含其所有网卡IP）可写共享源，局域网客户端返回 403
LOCAL_GUARD = (
    'let _xf=(a.headers.get("x-forwarded-for")||"").split(",")[0].trim(),_ip=_xf||"unknown";'
    'let _local=new Set(["127.0.0.1","::1","::ffff:127.0.0.1"]);'
    'try{let _ifs=require("os").networkInterfaces();for(let _k in _ifs)for(let _x of _ifs[_k]||[])_local.add(_x.address)}catch(e){}'
    'if(!_local.has(_ip))return u.NextResponse.json({ok:!1,error:"仅服务器本机可修改共享源",ip:_ip},{status:403});'
)
# 订阅写回：把共享订阅列表写入 shared-subscriptions.json（同样受本机 IP 校验保护）
SUB_WRITE = (
    'let _subCount=0;if(Array.isArray(Q.subscriptions)){let ss=[],sn=new Set;for(let y of Q.subscriptions){if(!y||"object"!=typeof y)continue;'
    'let yu=String(y.url||"").trim().replace(/\\/+$/,"");if(!/^https?:\\/\\//i.test(yu)||sn.has(yu))continue;sn.add(yu);'
    'let so={url:yu};if("string"==typeof y.name&&y.name.trim())so.name=y.name.trim();'
    'if(!1===y.enabled)so.enabled=!1;if("number"==typeof y.refreshDays&&y.refreshDays>0)so.refreshDays=y.refreshDays;ss.push(so)}'
    '_subCount=ss.length;require("fs").writeFileSync(require("path").join(process.env.LIBRETV_DATA||require("path").resolve(__dirname,"../../../../../../../"),"shared-subscriptions.json"),JSON.stringify(ss,null,2)+"\\n")}'
)
ST_NEW = (
    'async function A(a){let b=(0,v.P)(a);if(b)return b;let Q;'
    'try{Q=await a.json()}catch{return u.NextResponse.json({error:"请求格式错误"},{status:400})}'
    'if(Q&&!0===Q.LTV_SHARE_SYNC&&(Array.isArray(Q.sources)||Array.isArray(Q.subscriptions))){try{'
    + LOCAL_GUARD +
    'let r=[],n=new Set;for(let i of (Q.sources||[])){if(!i||"object"!=typeof i)continue;'
    'let nm=String(i.name||"").trim(),u2=String(i.url||"").trim().replace(/\\/+$/,"");'
    'if(!nm||!/^https?:\\/\\//i.test(u2)||n.has(u2))continue;n.add(u2);'
    'let o={name:nm,url:u2};if("string"==typeof i.detail&&i.detail.trim())o.detail=i.detail.trim();'
    'if(!0===i.isAdult)o.isAdult=!0;r.push(o)}'
    'require("fs").writeFileSync(require("path").join(process.env.LIBRETV_DATA||require("path").resolve(__dirname,"../../../../../../../"),"shared-sources.json"),JSON.stringify(r,null,2)+"\\n");'
    + SUB_WRITE +
    'return u.NextResponse.json({ok:!0,synced:r.length,syncedSubs:_subCount})}'
    'catch(e){return u.NextResponse.json({ok:!1,error:String(e)},{status:500})}}'
    'let c="";try{c=(Q.url||"").trim().replace(/\\/+$/,"")}'
)

# ---------- 补丁 2：前端加载时应用服务器源 ----------
FRONT_OLD = ".then(t=>{e||(m(t.verified),h(!t.passwordRequired),v(t.version),u(!0))})"
FRONT_NEW = (
    ".then(t=>{e||(m(t.verified),h(!t.passwordRequired),v(t.version),u(!0),"
    "(0,o.IQ)(t,{verified:t.verified}))})"
)
FRONT_MARK = "u(!0),(0,o.IQ)(t,{verified:t.verified})"

# ---------- 补丁 3b：前端源/订阅操作自动同步 ----------
AUTO_MARK = "__ltvSync"
# 订阅收集片段：从 state.subscriptions 提取 {url,name,enabled,refreshDays}
SUB_COLLECT = (
    'var subs=[],sseen={};(s.subscriptions||[]).forEach(function(x){if(!x||!x.url)return;'
    'var y=String(x.url).replace(/\\/+$/,"");if(!/^https?:\\/\\//i.test(y)||sseen[y])return;sseen[y]=1;'
    'var so={url:y};if(x.name)so.name=x.name;if(!1===x.enabled)so.enabled=!1;'
    'if(x.refreshDays>0)so.refreshDays=x.refreshDays;subs.push(so)});'
)
AUTO_HELPER = (
    'window.__ltvSync=function(s){try{'
    'var arr=[],seen={};function add(x){if(!x||!x.url)return;'
    'var u=String(x.url).replace(/\\/+$/,"");'
    'if(!/^https?:\\/\\//i.test(u)||seen[u])return;seen[u]=1;'
    'var o={name:x.name||u,url:u};if(x.detail)o.detail=x.detail;'
    'if(x.isAdult)o.isAdult=!0;arr.push(o)}'
    '(s.customAPIs||[]).forEach(add);(s.envSources||[]).forEach(add);'
    + SUB_COLLECT +
    'fetch("/api/source/test",{method:"POST",headers:{"Content-Type":"application/json"},'
    'credentials:"same-origin",body:JSON.stringify({LTV_SHARE_SYNC:!0,sources:arr,subscriptions:subs})}).catch(function(){})'
    '}catch(e){}};'
)
AUTO_HEAD_OLD = "(self.webpackChunk_N_E=self.webpackChunk_N_E||[]).push([[354],{"
AUTO_HEAD_NEW = AUTO_HELPER + AUTO_HEAD_OLD
# 旧 helper 升级标记（老版本只带 sources，没有 subscriptions）
HELPER_OLD_BODY = 'body:JSON.stringify({LTV_SHARE_SYNC:!0,sources:arr})'
HELPER_NEW_BODY = 'body:JSON.stringify({LTV_SHARE_SYNC:!0,sources:arr,subscriptions:subs})'
AUTO_ACTIONS = [
    (
        "selectedKeys:a?[...t().selectedKeys,i.key]:t().selectedKeys})}",
        "selectedKeys:a?[...t().selectedKeys,i.key]:t().selectedKeys});window.__ltvSync&&window.__ltvSync(t())}",
    ),
    (
        "selectedKeys:i?t().selectedKeys.filter(e=>e!==r):t().selectedKeys})}",
        "selectedKeys:i?t().selectedKeys.filter(e=>e!==r):t().selectedKeys});window.__ltvSync&&window.__ltvSync(t())}",
    ),
    (
        "return e({customAPIs:t().customAPIs.filter(e=>e.key!==r),selectedKeys:t().selectedKeys.filter(e=>e!==r)}),{entry:n,selected:i}",
        "return e({customAPIs:t().customAPIs.filter(e=>e.key!==r),selectedKeys:t().selectedKeys.filter(e=>e!==r)}),(window.__ltvSync&&window.__ltvSync(t()),{entry:n,selected:i})",
    ),
    (
        "e({customAPIs:[...t().customAPIs,n],selectedKeys:i?[...t().selectedKeys,n.key]:t().selectedKeys}),!0",
        "(e({customAPIs:[...t().customAPIs,n],selectedKeys:i?[...t().selectedKeys,n.key]:t().selectedKeys}),window.__ltvSync&&window.__ltvSync(t()),!0)",
    ),
    # 加载共享源时剔除本地 URL 重复的 customAPI，避免同一源显示两次
    (
        "setEnvSources:r=>{let n=new Set(t().envKeysSeen),i=r.map(e=>e.key).filter(e=>!n.has(e)),a=i.filter(e=>{let n=r.find(t=>t.key===e);return!(null==n?void 0:n.isAdult)||!t().yellowFilter});e({envSources:r,envKeysSeen:[...t().envKeysSeen,...i],selectedKeys:[...t().selectedKeys,...a]})}",
        "setEnvSources:r=>{let n=new Set(t().envKeysSeen),i=r.map(e=>e.key).filter(e=>!n.has(e)),a=i.filter(e=>{let n=r.find(t=>t.key===e);return!(null==n?void 0:n.isAdult)||!t().yellowFilter}),ss=new Set(r.map(e=>String(e.url||\"\").replace(/\\/+$/,\"\"))),dups=t().customAPIs.filter(e=>ss.has(String(e.url||\"\").replace(/\\/+$/,\"\"))).map(e=>e.key),cp=t().customAPIs.filter(e=>!ss.has(String(e.url||\"\").replace(/\\/+$/,\"\"))),sk=[...t().selectedKeys,...a].filter(e=>!dups.includes(e));e({customAPIs:cp,envSources:r,envKeysSeen:[...t().envKeysSeen,...i],selectedKeys:sk})}",
    ),
    # 订阅增删改：自动同步到共享文件
    (
        'addSubscription:(r,n)=>{t().subscriptions.some(e=>e.url===r)||e({subscriptions:[...t().subscriptions,{url:r,name:n}]})}',
        'addSubscription:(r,n)=>{t().subscriptions.some(e=>e.url===r)||e({subscriptions:[...t().subscriptions,{url:r,name:n}]});window.__ltvSync&&window.__ltvSync(t())}',
    ),
    (
        'liveRecent:t().liveRecent.filter(e=>!e.sourceUrl||!a.has(e.sourceUrl))})}',
        'liveRecent:t().liveRecent.filter(e=>!e.sourceUrl||!a.has(e.sourceUrl))});window.__ltvSync&&window.__ltvSync(t())}',
    ),
    (
        'setSubscriptionEnabled:(r,n)=>{e({subscriptions:t().subscriptions.map(e=>e.url===r?{...e,enabled:n}:e)})}',
        'setSubscriptionEnabled:(r,n)=>{e({subscriptions:t().subscriptions.map(e=>e.url===r?{...e,enabled:n}:e)});window.__ltvSync&&window.__ltvSync(t())}',
    ),
    (
        'setSubscriptionRefreshDays:(r,n)=>{e({subscriptions:t().subscriptions.map(e=>e.url===r?{...e,refreshDays:n}:e)})}',
        'setSubscriptionRefreshDays:(r,n)=>{e({subscriptions:t().subscriptions.map(e=>e.url===r?{...e,refreshDays:n}:e)});window.__ltvSync&&window.__ltvSync(t())}',
    ),
]


def check_js_syntax(path: pathlib.Path) -> bool:
    try:
        r = subprocess.run(
            [NODE, "--check", str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def write_with_backup(path: pathlib.Path, content: str) -> None:
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if not backup.exists():
        shutil.copy2(path, backup)
    path.write_text(content, encoding="utf-8")
    if not check_js_syntax(path):
        shutil.copy2(backup, path)
        raise RuntimeError("JS 语法校验失败，已回滚: %s" % path.name)


def patch_route() -> bool:
    if not ROUTE.exists():
        print("[警告] 找不到 status 路由", file=sys.stderr)
        return False
    content = ROUTE.read_text(encoding="utf-8")
    if ROUTE_MARK in content:
        # 已有补丁：升级旧硬编码路径为 LIBRETV_DATA 优先（FHS 必需）
        new = content
        upgraded = False
        if OLD_READ_PATH in new:
            new = new.replace(OLD_READ_PATH, DATA_READ)
            upgraded = True
        if OLD_READ_SUB_PATH in new:
            new = new.replace(OLD_READ_SUB_PATH, DATA_READ_SUB)
            upgraded = True
        if upgraded:
            write_with_backup(ROUTE, new)
            print("[升级] status 读取路径已改为 LIBRETV_DATA 优先")
        else:
            print("[跳过] status 读取补丁已存在且路径正确")
        return True
    new = content
    changed = False
    if OLD_SRC in new:
        new = new.replace(OLD_SRC, NEW_SRC, 1)
        changed = True
    if OLD_SUB in new:
        new = new.replace(OLD_SUB, NEW_SUB, 1)
        changed = True
    if not changed:
        print("[警告] status 路由结构不匹配", file=sys.stderr)
        return False
    write_with_backup(ROUTE, new)
    print("[完成] status 接口已从共享文件读取源")
    return True


def patch_source_test() -> bool:
    if not SOURCE_TEST.exists():
        print("[警告] 找不到 source/test 路由", file=sys.stderr)
        return False
    content = SOURCE_TEST.read_text(encoding="utf-8")
    if SYNC_MARK in content:
        cur = content
        upgraded = False
        # 升级0：旧硬编码写入路径改为 LIBRETV_DATA 优先（FHS 必需）
        if OLD_WRITE_PATH in cur:
            cur = cur.replace(OLD_WRITE_PATH, DATA_WRITE)
            upgraded = True
            print("[升级] 共享源写入路径已改为 LIBRETV_DATA 优先")
        if OLD_WRITE_SUB_PATH in cur:
            cur = cur.replace(OLD_WRITE_SUB_PATH, DATA_WRITE_SUB)
            upgraded = True
            print("[升级] 订阅写回路径已改为 LIBRETV_DATA 优先")
        # 升级1：旧同步分支没有本机IP校验，补上（防止局域网客户端覆盖共享源）
        if "仅服务器本机可修改共享源" not in cur:
            old = 'if(Q&&!0===Q.LTV_SHARE_SYNC&&Array.isArray(Q.sources)){try{let r=[],n=new Set;'
            if old in cur:
                cur = cur.replace(
                    old,
                    'if(Q&&!0===Q.LTV_SHARE_SYNC&&Array.isArray(Q.sources)){try{' + LOCAL_GUARD + 'let r=[],n=new Set;',
                    1,
                )
                upgraded = True
                print("[升级] 同步分支已加入本机IP校验")
        # 升级2：同步分支只处理 sources，补上 subscriptions 写回
        if "shared-subscriptions.json" not in cur:
            cond_old = 'if(Q&&!0===Q.LTV_SHARE_SYNC&&Array.isArray(Q.sources)){try{'
            cond_new = 'if(Q&&!0===Q.LTV_SHARE_SYNC&&(Array.isArray(Q.sources)||Array.isArray(Q.subscriptions))){try{'
            ret_old = 'require("fs").writeFileSync(require("path").join(process.env.LIBRETV_DATA||require("path").resolve(__dirname,"../../../../../../../"),"shared-sources.json"),JSON.stringify(r,null,2)+"\\n");return u.NextResponse.json({ok:!0,synced:r.length})}'
            ret_new = 'require("fs").writeFileSync(require("path").join(process.env.LIBRETV_DATA||require("path").resolve(__dirname,"../../../../../../../"),"shared-sources.json"),JSON.stringify(r,null,2)+"\\n");' + SUB_WRITE + 'return u.NextResponse.json({ok:!0,synced:r.length,syncedSubs:_subCount})}'
            if cond_old in cur and ret_old in cur:
                cur = cur.replace(cond_old, cond_new, 1)
                cur = cur.replace(ret_old, ret_new, 1)
                upgraded = True
                print("[升级] 同步分支已加入订阅(subscriptions)写回")
        if upgraded:
            write_with_backup(SOURCE_TEST, cur)
        else:
            print("[跳过] 自动同步写入分支已存在（含本机IP校验 + 订阅写回）")
        return True
    if ST_OLD not in content:
        print("[警告] source/test 结构不匹配，自动同步写入不可用", file=sys.stderr)
        return False
    write_with_backup(SOURCE_TEST, content.replace(ST_OLD, ST_NEW, 1))
    print("[完成] source/test 已支持自动同步写入")
    return True


def patch_frontend() -> bool:
    if not CHUNKS.exists():
        print("[警告] 找不到前端 chunks 目录", file=sys.stderr)
        return False
    ok_status = False
    ok_auto = False
    for path in CHUNKS.rglob("*.js"):
        content = path.read_text(encoding="utf-8")
        new = content
        changed = False
        # 升级：旧 helper 带 hostname 限制，去掉（改由服务端按来源IP把关）
        legacy_guard = 'if(!/^(127\\.0\\.0\\.1|localhost)$/.test(location.hostname))return;'
        if AUTO_MARK in new and legacy_guard in new:
            new = new.replace(legacy_guard, "", 1)
            changed = True
            print("[升级] 前端 helper 已移除 hostname 限制")
        # 升级：旧 helper 只带 sources，补上 subscriptions 收集与上报
        if AUTO_MARK in new and HELPER_OLD_BODY in new and HELPER_NEW_BODY not in new:
            anchor = '(s.customAPIs||[]).forEach(add);(s.envSources||[]).forEach(add);fetch('
            if anchor in new:
                new = new.replace(anchor, '(s.customAPIs||[]).forEach(add);(s.envSources||[]).forEach(add);' + SUB_COLLECT + 'fetch(', 1)
                new = new.replace(HELPER_OLD_BODY, HELPER_NEW_BODY, 1)
                changed = True
                ok_auto = True
                print("[升级] 前端 helper 已加入订阅(subscriptions)收集")
        # 补丁2：加载时应用服务器源
        if FRONT_OLD in new and FRONT_MARK not in new:
            new = new.replace(FRONT_OLD, FRONT_NEW, 1)
            changed = True
            ok_status = True
        # 补丁3b：源/订阅操作自动同步
        if AUTO_HEAD_OLD in new and AUTO_MARK not in new:
            new = new.replace(AUTO_HEAD_OLD, AUTO_HEAD_NEW, 1)
            changed = True
            ok_auto = True
        # 逐条应用 action 钩子（含新增的订阅操作），已存在则跳过
        if AUTO_MARK in new:
            for old, repl in AUTO_ACTIONS:
                if old in new and repl not in new:
                    new = new.replace(old, repl, 1)
                    changed = True
        if not changed:
            continue
        try:
            write_with_backup(path, new)
        except RuntimeError as exc:
            print("[警告] %s" % exc, file=sys.stderr)
            continue
        print("[完成] 前端补丁: %s" % path.name)
    if not ok_status:
        print("[跳过] 前端加载同步补丁已存在或不适用")
    if not ok_auto:
        print("[跳过] 前端自动同步补丁已存在或不适用")
    return ok_status or ok_auto


def main() -> int:
    r1 = patch_route()
    r2 = patch_source_test()
    r3 = patch_frontend()
    if r1 and r2:
        print("共享源补丁全部就绪（读取/下发/自动同步）")
        return 0
    print("部分补丁未就绪（详见上方警告）", file=sys.stderr)
    return 0 if r1 else 1


if __name__ == "__main__":
    sys.exit(main())
