#!/bin/sh
# splash-ctl.sh —— studio-01(unit-mac-01) 上两个 LM Studio 引擎(Splash)的停/起/查。
#
# 对象(两个都是**系统 LaunchDaemon**):
#   :8001  com.local.splash-dense-8001   (dense/Splash 引擎)
#   :8002  com.local.splash-moe-8002     (MoE 引擎)
#   ⚠ :8000 的 omlx-server **不在本工具的范围** —— 本工具只碰上面两个 label。
#
# 为什么必须 sudo(不是权限洁癖, 是效果问题):
#   两个守护都是 KeepAlive=true + RunAtLoad=true + ThrottleInterval=30
#   ⇒ 以用户身份 kill 只会触发 30 秒内的重启风暴, **没有效果**
#   ⇒ durable stop = root 的 `launchctl bootout`。
#
# 为什么 stop 还要把 plist 挪走:
#   `bootout` 只管到本次开机为止 ⇒⇒ 下次开机 launchd 会按 /Library/LaunchDaemons 里
#   还在的 plist 再拉起来 ⇒⇒ 「停了但一重启就回来」= 没停
#   ⇒⇒ plist **挪**到 /Library/LaunchDaemons.disabled/(不删)⇒⇒ 停得住重启。
#
# 用法:
#   splash-ctl.sh status   只读(不需要 root): 守护在不在 / 端口在不在 / 进程在不在
#   splash-ctl.sh stop     root: bootout 两个守护 + 把 plist 挪到 .disabled/
#   splash-ctl.sh start    root: 把 plist 挪回 + bootstrap(回滚)
#
# 回滚(stop 的逆操作)等价于 `start`; 手工版:
#   sudo mv /Library/LaunchDaemons.disabled/com.local.splash-dense-8001.plist /Library/LaunchDaemons/
#   sudo mv /Library/LaunchDaemons.disabled/com.local.splash-moe-8002.plist /Library/LaunchDaemons/
#   sudo launchctl bootstrap system /Library/LaunchDaemons/com.local.splash-dense-8001.plist
#   sudo launchctl bootstrap system /Library/LaunchDaemons/com.local.splash-moe-8002.plist
#
# 判据纪律(2026-12-11 踩过的两个坑, 别再犯):
#   ① **bootout 之后不能立刻判生死** ⇒⇒ launchd 的作业条目与被拉起的进程退出有延迟
#      ⇒⇒ v1 脚本在 bootout 之后立刻查, 于是打印「守护仍在 / 端口还在听」⇒⇒ **假失败**
#      (实测: 立刻查是"仍在", 2 分钟后独立取证是"已卸载/无监听/无进程"⇒⇒ 停其实成功了)
#      ⇒⇒ 本脚本改成**带超时的重试等待**(见 wait_until_gone), 只报最终态。
#   ② **探兄弟服务的端口要用它自己登记的 bind 地址** ⇒⇒ omlx-server 绑的是 tailnet 地址
#      100.85.78.34, **不绑 127.0.0.1** ⇒⇒ 用 127.0.0.1 探必然是"不通" ⇒⇒ **假告警**
#      ⇒⇒ 这里用 OMLX_BIND(与 inventory/hosts.toml 的端点声明一致)。
set -eu

LABELS="com.local.splash-dense-8001 com.local.splash-moe-8002"
PLIST_DIR="/Library/LaunchDaemons"
DISABLED_DIR="/Library/LaunchDaemons.disabled"
# omlx-server 的登记 bind(与 inventory/hosts.toml 里 studio-01-omlx 的 bind 一致)。
# ⚠ 不是 127.0.0.1 —— omlx 绑的是 tailnet 地址 ⇒⇒ 用回环探它必然「不通」= 假告警。
OMLX_BIND="100.85.78.34"
OMLX_PORT=8000
WAIT_TIMEOUT_S=90

say() { printf '%s\n' "$*"; }

usage() {
  sed -n '2,40p' "$0"
}

MODE="${1:-status}"
case "$MODE" in
  status|stop|start) : ;;
  -h|--help) usage; exit 0 ;;
  *) say "用法: $0 [status|stop|start]"; exit 2 ;;
esac

# ---------- 只读面 ----------

job_loaded() {
  # $1 = label ⇒ 0=已加载 1=未加载
  launchctl print "system/$1" >/dev/null 2>&1
}

port_listening() {
  # $1 = 端口 ⇒ 0=在听 1=不在
  lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
}

omlx_alive() {
  # omlx 按**登记的 bind**探(见文件头判据②); /v1/models 返回 401 = 服务在应答(要 key)。
  if ! port_listening "$OMLX_PORT"; then
    return 1
  fi
  code="$(curl -s --noproxy '*' -m 5 -o /dev/null -w '%{http_code}' \
    "http://$OMLX_BIND:$OMLX_PORT/v1/models" 2>/dev/null || echo 000)"
  [ "$code" = "401" ] || [ "$code" = "200" ]
}

splash_processes() {
  # ⚠ 判据纪律③(2026-12-11 踩的坑): **不许按宽泛的 "splash" 匹配进程** ——
  #   本工具自己的命令行里就含 "splash"(路径 ~/.local/bin/splash-ctl.sh)⇒⇒ v1 版
  #   把**自己**报成「残留进程」⇒⇒ 假告警。
  #   ⇒⇒ 改按引擎的**真实签名**匹配(launcher 是 `python -u -m splash_engine`,
  #     引擎本体是 `engine/splash serve-native`)⇒⇒ 与本工具无关 ⇒⇒ 判据干净。
  # shellcheck disable=SC2009  # 有意: 要 pid **和 RSS** 一起取出来当证据 ⇒⇒ pgrep 只给 pid
  ps -Ao pid,rss,command 2>/dev/null \
    | grep -E 'splash_engine|serve-native' | grep -v grep || true
}

report_status() {
  say "取证时刻: $(date '+%F %T %Z')  |  机器: $(hostname)"
  say ""
  say "=== 守护(系统域) ==="
  for L in $LABELS; do
    if job_loaded "$L"; then
      say "  ❌ $L 已加载(在跑)"
    else
      say "  ✅ $L 未加载(已停)"
    fi
  done
  say ""
  say "=== 端口 ==="
  for P in 8001 8002; do
    if port_listening "$P"; then
      say "  ❌ :$P 在听"
    else
      say "  ✅ :$P 无监听"
    fi
  done
  if omlx_alive; then
    say "  ✅ omlx-server 仍在(按登记 bind $OMLX_BIND:$OMLX_PORT 探 ⇒ /v1/models 有应答)—— 它不在本工具的范围"
  else
    say "  ⚠ omlx-server 探不到(按 $OMLX_BIND:$OMLX_PORT)—— 它不在本工具的范围 ⇒⇒ 另查, 别归到停服头上"
  fi
  say ""
  say "=== 进程 ==="
  procs="$(splash_processes)"
  if [ -n "$procs" ]; then
    say "  ❌ 仍有 splash 进程:"
    printf '%s\n' "$procs" | cut -c1-140 | head -6
  else
    say "  ✅ 没有任何 splash 进程"
  fi
  say ""
  say "=== plist 落位 ==="
  for L in $LABELS; do
    if [ -f "$PLIST_DIR/$L.plist" ]; then
      say "  $L.plist 在 $PLIST_DIR ⇒ 下次开机会被 launchd 拉起来"
    elif [ -f "$DISABLED_DIR/$L.plist" ]; then
      say "  ✅ $L.plist 在 $DISABLED_DIR ⇒ 扛得住重启"
    else
      say "  ⚠ $L.plist 两处都没有(已被移走?)"
    fi
  done
  say ""
  say "=== swap / 内存 ==="
  sysctl vm.swapusage
}

# bootout 之后 launchd 的作业条目与进程退出会延迟 ⇒⇒ 给它时间, 只报最终态。
# ⇒⇒ 判据纪律①: 不许在 bootout 之后立刻查就下结论(那会得到假失败)。
wait_until_gone() {
  _i=0
  while [ "$_i" -lt "$WAIT_TIMEOUT_S" ]; do
    _busy=0
    for L in $LABELS; do
      job_loaded "$L" && _busy=1
    done
    port_listening 8001 && _busy=1
    port_listening 8002 && _busy=1
    [ -n "$(splash_processes)" ] && _busy=1
    [ "$_busy" -eq 0 ] && return 0
    sleep 1
    _i=$((_i + 1))
  done
  return 1
}

if [ "$MODE" = "status" ]; then
  report_status
  exit 0
fi

if [ "$MODE" = "start" ]; then
  say "=== 起(回滚): plist 挪回 + bootstrap ==="
  sudo mkdir -p "$PLIST_DIR"
  for L in $LABELS; do
    if [ -f "$DISABLED_DIR/$L.plist" ]; then
      sudo mv "$DISABLED_DIR/$L.plist" "$PLIST_DIR/$L.plist"
      say "  ✅ 挪回 $PLIST_DIR/$L.plist"
    else
      say "  ⚠ $DISABLED_DIR/$L.plist 不存在(跳过挪回)"
    fi
  done
  for L in $LABELS; do
    if sudo launchctl bootstrap system "$PLIST_DIR/$L.plist" 2>/dev/null; then
      say "  ✅ bootstrap $L"
    else
      say "  ❌ bootstrap $L 失败"
    fi
  done
  sleep 8
  report_status
  exit 0
fi

# ---------- stop ----------
say "=== 停前读数 ==="
report_status
say ""
say "=== bootout(需 root) ==="
for L in $LABELS; do
  if sudo launchctl bootout "system/$L" 2>/dev/null; then
    say "  ✅ bootout $L"
  else
    say "  ⚠ bootout $L 失败(可能本来就已停)"
  fi
done

say ""
say "=== plist 挪走(让「停」扛得住重启) ==="
sudo mkdir -p "$DISABLED_DIR"
for L in $LABELS; do
  if [ -f "$PLIST_DIR/$L.plist" ]; then
    sudo mv "$PLIST_DIR/$L.plist" "$DISABLED_DIR/$L.plist"
    say "  ✅ $PLIST_DIR/$L.plist → $DISABLED_DIR/$L.plist"
  else
    say "  ⚠ $PLIST_DIR/$L.plist 不存在(可能已挪走)⇒ 跳过"
  fi
done

say ""
say "=== 等落地(最多 ${WAIT_TIMEOUT_S}s)⇒⇒ 判据纪律①: 不能立刻查就下结论 ==="
if wait_until_gone; then
  say "  ✅ 守护/端口/进程都已清空"
else
  say "  ⚠ ${WAIT_TIMEOUT_S}s 内仍有残留 ⇒⇒ 看下面的终态读数, 不要假定成功"
fi
say ""
report_status
say ""
say "回滚: $0 start   (或见文件头注释里的手工命令)"
