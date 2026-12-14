#!/bin/bash
# 一次性安装：让 unit-net-01 的 fleet-gateway 配置可以**自助部署**（之后不再需要人输 sudo）。
#
# 由创造者执行一次：
#     sudo bash /home/ops/gateway/install.sh
#
# 之后运维中枢只需要：
#     scp 新配置 -> /home/ops/gateway/fleet-gateway.conf
#   60 秒内 timer 会校验并重载；校验不过则自动回滚，站点不受影响。
#
# 幂等：重复执行安全。

set -euo pipefail

[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo "请用 sudo 运行: sudo bash $0" >&2; exit 2; }

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STAGED="$HERE/fleet-gateway.conf"
CONF="/etc/nginx/conf.d/fleet-gateway.conf"
BIN="/usr/local/sbin/fleet-gateway-reload"
STATE_DIR="/var/lib/fleet-gateway"
OPS_USER="ops"

echo "== 1/6 暂存目录 =="
install -d -m 0755 -o "$OPS_USER" -g "$OPS_USER" "$HERE"
if [[ ! -f "$STAGED" ]]; then
    cp "$CONF" "$STAGED"
    chown "$OPS_USER":"$OPS_USER" "$STAGED"
    echo "   已用当前生效配置初始化暂存文件"
else
    echo "   暂存文件已存在，保留"
fi

echo "== 2/6 安装重载器 =="
install -m 0755 -o root -g root "$HERE/fleet-gateway-reload.sh" "$BIN"
echo "   -> $BIN"

echo "== 3/6 安装 systemd 单元 =="
install -m 0644 -o root -g root "$HERE/fleet-gateway-reload.service" /etc/systemd/system/
install -m 0644 -o root -g root "$HERE/fleet-gateway-reload.timer"   /etc/systemd/system/
systemctl daemon-reload
echo "   已安装 service + timer"

echo "== 4/6 建立 last-good 基线 =="
install -d -m 0755 "$STATE_DIR"
[[ -f "$STATE_DIR/last-good.conf" ]] || cp "$CONF" "$STATE_DIR/last-good.conf"

echo "== 5/6 启用 timer =="
systemctl enable --now fleet-gateway-reload.timer >/dev/null
systemctl start fleet-gateway-reload.service || true
echo "   $(systemctl is-active fleet-gateway-reload.timer)"

echo "== 6/6 状态 =="
"$BIN" --status

echo
echo "完成。之后把新配置写到 $STAGED 即可，60 秒内自动校验并生效。"
echo "查看状态: $BIN --status      回滚: sudo $BIN --rollback"
