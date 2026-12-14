#!/bin/sh
# collector-guard.sh —— unit-mac-04 上 fleet-ops 采集通道的**强制命令守卫**。
#
# 为什么需要它(2026-12-06 真机实测, unit-mac-04 与 unit-mac-03 同款):
#   本机 sshd 是 Apple 的 OpenSSH_10.5p1。实测: authorized_keys 里写
#   `from="203.0.113.1"`(故意写错) **仍然放行** ⇒ **本机不强制 from=**(装饰性的)。
#   同一份被改过的文件里 `command="..."` **生效**(执行的确实是强制命令)、
#   `restrict` **生效**(-tt 报 "PTY allocation request failed")。
#   ⇒ 本机唯一能用的收口是 **restrict + command=**; from= 只能当纵深防御, 不能是唯一控制。
#
# 它做什么:
#   sshd 用本脚本当**强制命令** ⇒ 客户端无论发什么, 真正执行的都只有下面 8 条白名单形状;
#   其余一律拒绝(stderr 提示 + 退出码 126)。
#
# 白名单(这 12 条形状全部来自 fleet-ops 采集器与 work-agent 巡检**真实下发**的命令,
#   逐条核对过来源; ⚠ 少一条就会把该通道打成 down —— 2026-12-06 20:03:15 实测踩过
#   (审计日志 ~/.local/state/fleet-ops/ssh-guard.log 的 `result=deny cmd=sh -s -- egress` 一行;
#   ⚠ 早先此处误记为 20:23 —— 那三条是人工越权探测, 不是采集器; 订正见
#   docs/PLAN-2026-12-05-unit-site-reliability.md §0.13):
#   漏了 `sh -s -- egress` 与 `echo ok` ⇒ 采集器把 04 判成 down ⇒ 立即回滚重做):
#   1) sh -s --                    采集器通用探针(只读脚本从 stdin 推进来)
#   2) sh -s -- v6                 同上 + v6 出站测试
#   3) sh -s -- egress             同上 + 实验网出口测试(collect.py: zone=lab 时追加)
#   4) sh -s -- v6 egress          同上两者都要
#   5) printf ok                   巡检存活探针(fleet_connectivity_check.py)
#   6) echo ok                     部署前置探活(scripts/sync_omlx_volume.sh)
#   7) /usr/libexec/sftp-server    scp/sftp 子系统(部署路径要用 scp 传文件!)
#   8) tailscale serve status | head -3
#   9) curl 探 4000 端口的 /v1/models
#  10) tailscale status --json
#  11) omlx 网关健康 / 负载计划 / 交换文件三项只读统计
#  12) 服务发现(tools/service_inventory.py discover_on; 2026-12-11 加)
#      —— 这条形状是**逐字节**从发送方抓出来的(测试会当场抓发送方实际发的命令来比对)
#         ⇒ 发送方改形状 ⇒ 那条测试红 ⇒ 本脚本必须同改; 不许手抄改写。
#
# ⚠ 白名单与「真实下发的形状」的一致性由 tests/test_authorized_keys_hardening.py 机器检查
#   (从本脚本解析出形状集合 ⇒ 与测试里的清单逐条比对; 并断言采集器/面板直读下发的形状
#   都在集合里)⇒ 白名单不许与发送方各写各的。
#
# 形状 1~4 必须把 **stdin 原样透传**给 /bin/sh(采集器把只读探针脚本从 stdin 推进来,
# 守卫不能把它吞掉); 形状 5~11 按原样执行(sh -c "$cmd")。
#
# 运行模式(文件 ~/.local/share/fleet-ops/collector-guard.mode, 内容 enforce|learn):
#   enforce(默认) = 未列入白名单的命令一律拒绝(退出码 126)+ 记审计;
#   learn          = 未列入白名单的命令**放行但记 result=learn** ⇒ 用来摸清真实命令集
#                    (新增一种远端命令形状时, 先切 learn 跑一轮, 把日志里的形状补进白名单
#                     再切回 enforce ⇒ 不用靠"面板报 down"来发现漏项)。
#
# 审计: 每次调用(放行与拒绝**都**记)追加一行到
#   ~/.local/state/fleet-ops/ssh-guard.log
#   格式: <UTC 时间戳> src=<源 IP> result=allow|deny|learn cmd=<命令摘要>
set -eu

GUARD_LOG_DIR="${HOME}/.local/state/fleet-ops"
GUARD_LOG="${GUARD_LOG_DIR}/ssh-guard.log"
GUARD_MODE_FILE="${GUARD_LOG_DIR}/collector-guard.mode"
GUARD_MODE="enforce"
if [ -f "$GUARD_MODE_FILE" ]; then
  GUARD_MODE="$(head -n 1 "$GUARD_MODE_FILE" 2>/dev/null | tr -d '[:space:]' || true)"
fi
case "$GUARD_MODE" in
  enforce|learn) ;;
  *) GUARD_MODE="enforce" ;;
esac

CMD="${SSH_ORIGINAL_COMMAND:-}"

# SSH_CONNECTION = "<客户端 IP> <客户端端口> <服务端 IP> <服务端端口>" ⇒ 第一个字段是源 IP。
SRC_IP="${SSH_CONNECTION:-}"
SRC_IP="${SRC_IP%% *}"
[ -n "$SRC_IP" ] || SRC_IP="unknown"

# 命令摘要: 压成一行 + 截断(日志要好读, 也要防单行过长)。
summary() {
  printf '%s' "$1" | tr '\n\t' '  ' | cut -c1-200
}

# 审计: 记日志失败**不能**挡住真正的命令 ⇒ 这里的错误一律吞掉。
audit() {
  mkdir -p "$GUARD_LOG_DIR" 2>/dev/null || true
  printf '%s src=%s result=%s cmd=%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$SRC_IP" "$1" "$(summary "$CMD")" \
    >> "$GUARD_LOG" 2>/dev/null || true
}

deny() {
  audit deny
  printf 'collector-guard: 拒绝未授权的命令(只放行 fleet-ops 采集白名单)\n' >&2
  exit 126
}

# learn 模式: 未知形状放行但记账 ⇒ 用它摸清真实命令集, 不打断既有通道。
learn_and_run() {
  audit learn
  printf 'collector-guard: learn 模式放行未列入白名单的命令: %s\n' "$(summary "$CMD")" >&2
  exec /bin/sh -c "$CMD"
}

allow() {
  audit allow
}

# ⚠ 白名单必须与 fleet-ops 采集器 / work-agent 巡检真实下发的命令形状**逐字节**一致。
#   新增一种远端命令形状 ⇒ 这里加一条 case, 同时在仓内
#   hosts/unit-mac-04/ssh/collector-guard.sh 的白名单注释里补上来源。
# shellcheck disable=SC2016  # 有意: 单引号 ⇒ 白名单里的 $ 与 * 必须是字面量
case "$CMD" in
  'sh -s --')
    allow
    exec /bin/sh -s -- ;;
  'sh -s -- v6')
    allow
    exec /bin/sh -s -- v6 ;;
  'sh -s -- egress')
    allow
    exec /bin/sh -s -- egress ;;
  'sh -s -- v6 egress')
    allow
    exec /bin/sh -s -- v6 egress ;;
  '/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock serve status 2>&1 | head -3')
    allow
    exec /bin/sh -c "$CMD" ;;
  'curl -s --noproxy "*" -m 4 -o /dev/null -w "%{http_code}" http://unit-mac-04.starling-lungfish.ts.net:4000/v1/models')
    allow
    exec /bin/sh -c "$CMD" ;;
  '/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock status --json')
    allow
    exec /bin/sh -c "$CMD" ;;
  'printf ok')
    allow
    exec /bin/sh -c "$CMD" ;;
  'mkdir -p ~/Project/fleet-ops/tools 2>/dev/null; if [ ! -f ~/Project/fleet-ops/tools/discover_services.py ]; then mkdir -p ~/Project/fleet-ops/tools; fi; cd ~/Project/fleet-ops 2>/dev/null || exit 9; if [ ! -f tools/discover_services.py ]; then echo MISSING_SCRIPT; exit 9; fi; P=$(command -v python3.13 || command -v python3) && $P tools/discover_services.py --json')
    # 服务发现旧形状(远端已有本仓 checkout 时走这条)。
    # ⚠ 2026-12-12 事故: 该形状曾只存在于**远端机身**, 仓内副本没有 ⇒
    #   "仓内是真源"被破坏, 换机/重建后服务发现会再次变瞎。
    allow
    exec /bin/sh -c "$CMD" ;;
  'cd ~/Project/fleet-ops && FLEET_SSH_IDENTITY=$HOME/.ssh/id_ed25519_standby timeout 500 /opt/homebrew/bin/python3 tools/service_inventory.py --json 2>/dev/null')
    # F4 备用机长期可用性监测（standby_uptime.py，2026-12-12 加）：
    # 中枢每小时 SSH 到备用机跑一次全量采集，累积"接管时能出数"的证据。
    # 形状逐字节取自 tools/standby_uptime.py 的 run_once()。
    allow
    exec /bin/sh -c "$CMD" ;;
  'cat > "$HOME/fleet-discover.py" && P=$(command -v python3.13 || command -v python3 || command -v python) && exec "$P" "$HOME/fleet-discover.py" --json 2>&1')
    # 服务发现(2026-12-12 改形状): discover_on 由"远端读仓内脚本"改为 **stdin 管道推送**
    # (33 台里只有 7 台有本仓 checkout)。形状逐字节取自 tools/service_inventory.py；
    # 发送方改形状必须同步改这里, 否则 04 的服务面在扫描里再次变瞎(实测 deny)。
    allow
    exec /bin/sh -c "$CMD" ;;
  'echo ok')
    allow
    exec /bin/sh -c "$CMD" ;;
  '/usr/libexec/sftp-server')
    # scp/sftp 子系统: sshd 在有强制命令时把子系统请求也交给强制命令
    # (SSH_ORIGINAL_COMMAND=/usr/libexec/sftp-server) ⇒ 必须显式补上标准参数, 否则 scp 不能用。
    allow
    exec /usr/libexec/sftp-server -f AUTHPRIV -l INFO ;;
  'HC=$(grep -c "disable_background_health_check: true" /Volumes/Model/omlx/gateway/litellm-config.yaml); LP=$(test -s /Volumes/Model/omlx/bin/omlx_loadplan.py && echo 1 || echo 0); SW=$(ls /System/Volumes/VM/ 2>/dev/null | grep -c "^swapfile"); echo "hc=$HC loadplan=$LP swapfiles=$SW"')
    allow
    exec /bin/sh -c "$CMD" ;;
  'mkdir -p ~/Project/fleet-ops/tools 2>/dev/null; if [ ! -f ~/Project/fleet-ops/tools/discover_services.py ]; then mkdir -p ~/Project/fleet-ops/tools; fi; cd ~/Project/fleet-ops 2>/dev/null || exit 9; if [ ! -f tools/discover_services.py ]; then echo MISSING_SCRIPT; exit 9; fi; P=$(command -v python3.13 || command -v python3) && $P tools/discover_services.py --json')
    # 服务发现(2026-12-11 加): 采集器的 discover_on 在远端跑仓里的 discover_services.py,
    # 只读扫监听端口 ⇒ 不在白名单前, 04 的服务面在扫描里是**瞎的**(实测 deny 15 次)。
    # ⚠ 这一条**逐字节**取自 tools/service_inventory.py discover_on 真实下发的字符串
    #   (tests/test_authorized_keys_hardening.py 会当场抓发送方实际发的命令来比对,
    #    发送方改了形状 ⇒ 那条测试红 ⇒ 必须在本脚本同改)⇒ 不许在这里手抄改写。
    allow
    exec /bin/sh -c "$CMD" ;;
  'P=$(command -v python3.13 || command -v python3) || exit 9; $P /tmp/fleet-discover.py --json 2>&1')
    # 服务发现的**第二种形状**(2026-12-11 一并加): 远端没有本仓 checkout 时,
    # 采集器改成先 scp 一份 discover_services.py 到 /tmp 再跑 ⇒ 远端命令随之变成这一条。
    # ⚠ 两条并存是有意的: 仓里当前那条(上面)与「scp 到 /tmp」那条在途 ⇒ 采集器用哪条都通
    #   ⇒ 中途换实现不会把这条通道打成静默 down(守卫审计日志里会记下 deny 的形状 ⇒ 那是发现入口)。
    #   ⇒ 采集器彻底切到其中一条之后, 把另一条删掉(别让白名单无限膨胀)。
    allow
    exec /bin/sh -c "$CMD" ;;
  *)
    if [ "$GUARD_MODE" = "learn" ]; then
      learn_and_run
    fi
    deny ;;
esac
