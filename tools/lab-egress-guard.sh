#!/bin/sh
# lab-egress-guard (bot/vm 版, 2026-11-10 出口冗余方案阶段2部署件)
# 母本在仓, 部署经 ansible/scp 到 /usr/local/sbin/ + systemd timer 10s。
# 与 235H 版差异: 本版做 overlay(运行态改路由), 235H 版只探测自身上行。
#
# 机制(ADR-0007): 主路 pin 探针(119.29.29.29:53, 路由表须有 /32 via 77.1 pin——ansible 推)
#   连续 2 败 → overlay default via 77.31 metric 50 + journal WARNING
#   连续 5 胜 → 删 overlay(阻尼回切, ~50s)
# 状态文件 /run/lab-egress-state 记连败/连胜计数, 重启归零(自动回偏好序)。
# 探针用 TCP(/dev/tcp)——随身 WiFi 禁 ICMP, ping 探针会永久误报(2026-11-10 实证)。

MAIN_PROBE_IP=119.29.29.29
MAIN_GW=192.168.77.1
BACKUP_GW=192.168.77.31
STATE=/run/lab-egress-state

fail_n=$(cat "$STATE" 2>/dev/null | head -1); ok_n=$(cat "$STATE" 2>/dev/null | tail -1)
fail_n=${fail_n:-0}; ok_n=${ok_n:-1}

if timeout 3 bash -c "echo > /dev/tcp/$MAIN_PROBE_IP/53" 2>/dev/null; then
  fail_n=0; ok_n=$((ok_n + 1))
  if [ "$ok_n" -ge 5 ] && ip route show default | grep -q "via $BACKUP_GW metric 50"; then
    ip route del default via "$BACKUP_GW" metric 50 2>/dev/null
    logger -t lab-egress-guard "OVERLAY_OFF 主路恢复(5连胜), 已回切 $MAIN_GW"
  fi
else
  ok_n=0; fail_n=$((fail_n + 1))
  if [ "$fail_n" -ge 2 ] && ! ip route show default | grep -q "via $BACKUP_GW metric 50"; then
    if ip route add default via "$BACKUP_GW" metric 50 2>/dev/null; then
      logger -t lab-egress-guard -p user.warning "OVERLAY_ON 主路连败$fail_n, 已切换备路 $BACKUP_GW"
    else
      logger -t lab-egress-guard -p user.err "OVERLAY_FAIL 备路 $BACKUP_GW 不可达, 实验网出口黑洞"
    fi
  fi
fi
printf '%s\n%s\n' "$fail_n" "$ok_n" > "$STATE"
