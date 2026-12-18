#!/bin/bash
# 确保 192.168.77.0/24 日常走 en10（苹果 1G，LAN 快路），
# 避免被 en12（Realtek USB 2.5G）的 interface-scoped 直连路由抢占，
# 导致默认源访问 LAN 主机时绕 en0 网关、ICMP TTL exceeded。
#
# 背景（2026-12-18 实测）：本机双网卡同网段，系统把 192.168.77/24 的
# 直连路由绑到 en12(scoped)，默认源(en0=192.168.47.67)选路未命中，走
# 192.168.40.254 网关造成 LAN 不通；指定 -S 192.168.77.2(en10) 则通。
#
# 幂等 & 安全：仅当 en10 持有 192.168.77.2（说明在该 LAN）时才动手；
# 在其他网络（en10 无地址）时安全跳过，不乱加路由（沿用 office-route-ensure 范式）。
set -uo pipefail

NET="192.168.77.0/24"
PROBE="192.168.77.235"       # NAS，用作选路探针
GOOD_IF="en10"
GOOD_IP="192.168.77.2"
BAD_IF="en12"
LOG="/var/log/lan-route-en10.log"

log() { echo "$(date '+%F %T') $*" >> "$LOG" 2>/dev/null || true; }

# 1) 幂等：选路已走 en10 则无需处理
cur_if="$(/sbin/route -n get "$PROBE" 2>/dev/null | /usr/bin/awk '/interface:/{print $2}')"
if [ "$cur_if" = "$GOOD_IF" ]; then
  log "OK: ${PROBE} 已走 ${GOOD_IF}，无需处理"
  exit 0
fi

# 2) 仅当 en10 持有 GOOD_IP（在该 LAN）时才动手，避免异地误加路由
if ! /sbin/ifconfig "$GOOD_IF" 2>/dev/null | /usr/bin/grep -q "inet ${GOOD_IP} "; then
  log "SKIP: ${GOOD_IF} 无 ${GOOD_IP}（当前不在该 LAN），cur_if=${cur_if:-none}"
  exit 0
fi

# 3) 删除 en12 的 scoped 子网路由（抢占源），忽略不存在
/sbin/route -n delete -ifscope "$BAD_IF" "$NET" >/dev/null 2>&1 || true

# 4) 加全局直连路由指向 en10
add_out="$(/sbin/route -n add -net "$NET" -interface "$GOOD_IF" 2>&1)"
add_rc=$?
if [ "$add_rc" -eq 0 ]; then
  log "FIXED: 已补 ${NET} -> ${GOOD_IF}（原走 ${cur_if:-none}）"
elif echo "$add_out" | /usr/bin/grep -q "exists"; then
  # 路由已存在但仍未走 en10：删除全局条目后重建
  /sbin/route -n delete "$NET" >/dev/null 2>&1 || true
  if /sbin/route -n add -net "$NET" -interface "$GOOD_IF" >/dev/null 2>&1; then
    log "FIXED(rebuild): 已重建 ${NET} -> ${GOOD_IF}"
  else
    log "ERROR: 重建失败: $add_out"
    exit 1
  fi
else
  log "FAIL: route add 失败(rc=$add_rc): $add_out"
  exit 1
fi
