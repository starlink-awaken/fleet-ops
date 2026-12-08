#!/usr/bin/env bash
# fleet-ssh-allowlist.sh —— 幂等维护我们单位出口 IP 的 SSH 放行规则(腾讯云「云镜主机安全」对策)
#
# 背景 (2026-12-08 实测):
#   三条 SSH SOCKS5 隧道原本 Restart=always + RestartSec=1 => 每秒一次 root SSH 登录尝试,
#   持续数小时。腾讯云「云镜主机安全」据此判定暴力破解, 自动封禁我们的出口 IP:
#   /usr/local/qcloud/YunJing/log/hids.log 实测 13:01:14 task:add rules:[saddr:"39.144.78.132"
#   port:22 ttl:7260] push:true(封 7260 秒 = 2 小时), 13:11:23 又封一次。
#   落地形态: iptables -S YJ-FIREWALL-INPUT | grep 39.144.78.132 => tcp/22 与 udp/22 各一条
#   -j REJECT --reject-with icmp-port-unreachable => 客户端表现为 Connection refused。
#   执行者: /usr/local/qcloud/YunJing/YDCrontab.sh(/etc/cron.d/yunjing, 每 30 分钟 + @reboot)。
#
# 本脚本做两件事(都幂等):
#   1) 解封: 删掉 YJ-FIREWALL-INPUT 里针对我们 IP 的 tcp/22 与 udp/22 REJECT 规则。
#   2) 放行: 在 YJ-FIREWALL-INPUT 与 INPUT 的【链首】各插入一条 tcp/22 ACCEPT。
#      为什么必须放链首: 云镜 agent 会把 `-j YJ-FIREWALL-INPUT` 重插到 INPUT 的第 1 条,
#      写在 INPUT 里的规则会被它顶到后面而失效。放链首是「尽力而为」, 不是绝对保证。
#
# 每次运行都重新检查一遍, 因为云镜可能重写规则链(见 hosts/tencent-sv/README.md 的遗留项)。
set -euo pipefail

IP="39.144.78.132"
CHAIN="YJ-FIREWALL-INPUT"
PORT="22"

log() { printf '%s [fleet-ssh-allowlist] %s\n' "$(date '+%F %T')" "$*"; }

# 链不存在就建一条(幂等)
ensure_chain() {
  if ! iptables -n -L "$CHAIN" >/dev/null 2>&1; then
    log "链 $CHAIN 不存在, 创建"
    iptables -N "$CHAIN"
  fi
}

# 解封: 删掉针对我们 IP 的 REJECT 规则(tcp/22 与 udp/22 各一条)
remove_rejects() {
  local spec
  local -a args
  while IFS= read -r spec; do
    [ -n "$spec" ] || continue
    spec="${spec/-A /-D }"
    log "删除封禁规则: $spec"
    read -r -a args <<< "$spec"
    iptables "${args[@]}" || log "  删除失败(可能已被云镜改写): $spec"
  done < <(iptables -S "$CHAIN" 2>/dev/null | grep -F -- "$IP" | grep -- "-j REJECT" || true)
}

# 放行: 在链首插入 tcp/22 ACCEPT(已存在则不动, 幂等)
ensure_accept() {
  local chain="$1"
  if iptables -C "$chain" -s "${IP}/32" -p tcp -m tcp --dport "$PORT" -j ACCEPT 2>/dev/null; then
    return 0
  fi
  log "在 $chain 链首插入 ACCEPT 规则"
  iptables -I "$chain" 1 -s "${IP}/32" -p tcp -m tcp --dport "$PORT" -j ACCEPT \
    || log "  插入失败: $chain"
}

main() {
  ensure_chain
  remove_rejects
  ensure_accept "$CHAIN"
  ensure_accept "INPUT"
  log "完成: $IP 的 tcp/$PORT 放行规则已就位"
  log "当前 $CHAIN 里与 $IP 相关的规则:"
  iptables -S "$CHAIN" 2>/dev/null | grep -F -- "$IP" | sed 's/^/  /' || true
  log "当前 INPUT 里与 $IP 相关的规则:"
  iptables -S INPUT 2>/dev/null | grep -F -- "$IP" | sed 's/^/  /' || true
}

main "$@"
