#!/bin/sh
# DERP 中继 TCP 拨测(2026-11-05 unit 端口漂移事故后加): STUN 活着不等于中继可用, 必须探数据面端口。
# 只测 TCP 8443 连通 —— 单位网/跨境中间盒会 RST openssl/curl 类 TLS 握手但放行 tailscaled(Go TLS),
# TLS 层在此不可靠; 证书链校验由 hub 侧 ~/bin/derp-probe.sh (python ssl) 分层负责。
# 输出故障计数: 0=健康 1=故障(与 thresholds "越大越糟" 语义一致)。
# 降级链: nc(openbsd 系, macOS/多数 Linux) → timeout+bash /dev/tcp(bot 集群无 nc); 任一通即健康。
#
# 已知边界豁免(2026-11-05 实测): 下列机器到两台 DERP 的 8443 真实不可达, 属机器自身网络
# 受限而非 DERP 故障, 不输出指标以免常态告警:
#   bot-05     — 单位实验网受限(其余 bot 正常, 个案待查)
#   proud-bird-1 (bwg2) — 被墙 VPS, 跨境出站受限(ssh 也需经 Clash 绕行)
case "$(hostname -s 2>/dev/null)" in
  bot-05|proud-bird-1) exit 0 ;;
esac
probe() { # $1=hostname
  if command -v nc >/dev/null 2>&1 && nc -z -w 4 "$1" 8443 >/dev/null 2>&1; then
    echo 0
  elif command -v bash >/dev/null 2>&1 && command -v timeout >/dev/null 2>&1 && timeout 4 bash -c "exec 3<>/dev/tcp/$1/8443" 2>/dev/null; then
    echo 0
  else
    echo 1
  fi
}
echo "derp_bj_fail=$(probe derp-bj.fshwjw.top)"
echo "derp_sh_fail=$(probe derp.fshwjw.top)"
echo "derp_light_fail=$(probe derp-light.fshwjw.top)"
