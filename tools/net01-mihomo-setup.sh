#!/bin/bash
# net-01 (unit-net-01, Ubuntu x86_64) 代理共享节点安装脚本 — 非凭据部分
#
# 作用：在 net-01 安装 mihomo + systemd 服务，监听 192.168.77.237:7890，
#       供 lab 节点出网。MBP 转发器保留作热备。
#
# 凭据边界：本脚本**不接触**任何订阅/节点配置。mihomo 的 config.yaml 由属主本人
#           scp 到 /etc/mihomo/config.yaml（从 MBP ~/.config/clash/profiles/work.yaml）。
#
# 用法：属主在 net-01 上执行（需 sudo 密码）：
#   bash net01-mihomo-setup.sh install
#   # 然后属主本人 scp 配置文件：
#   scp ~/.config/clash/profiles/work.yaml ops@192.168.77.237:/tmp/mihomo-config.yaml
#   ops@net-01: sudo install -m 600 /tmp/mihomo-config.yaml /etc/mihomo/config.yaml
#   bash net01-mihomo-setup.sh start
#   bash net01-mihomo-setup.sh verify
#
# 回滚：
#   bash net01-mihomo-setup.sh uninstall
set -euo pipefail

MIHOMO_VERSION="${MIHOMO_VERSION:-v1.19.3}"
MIHOMO_BIN="/usr/local/bin/mihomo"
CONFIG_DIR="/etc/mihomo"
CONFIG_FILE="${CONFIG_DIR}/config.yaml"
UNIT="/etc/systemd/system/land-proxy.service"
LISTEN_IP="192.168.77.237"
LISTEN_PORT="7890"

log() { echo "[net01-mihomo] $*"; }

detect_arch() {
  case "$(uname -m)" in
    x86_64) echo amd64 ;;
    aarch64|arm64) echo arm64 ;;
    *) echo "unsupported arch: $(uname -m)" >&2; exit 1 ;;
  esac
}

install_mihomo() {
  log "安装 mihomo ${MIHOMO_VERSION} ($(detect_arch))..."
  local url="https://github.com/MetaCubeX/mihomo/releases/download/${MIHOMO_VERSION}/mihomo-linux-$(detect_arch)-${MIHOMO_VERSION}.gz"
  log "下载: $url"
  curl -fsSL --max-time 120 "$url" -o /tmp/mihomo.gz
  sudo gzip -dc /tmp/mihomo.gz > /tmp/mihomo
  sudo install -m 755 /tmp/mihomo "$MIHOMO_BIN"
  rm -f /tmp/mihomo /tmp/mihomo.gz
  log "mihomo 已安装到 $MIHOMO_BIN"
}

install_mihomo_local() {
  # 从本地二进制安装（境外 443 不通时，二进制由 MBP 经代理下载后 scp 过来）
  local src="${1:-/tmp/mihomo-amd64}"
  if [ ! -f "$src" ]; then
    log "错误：本地二进制 $src 不存在" >&2
    exit 1
  fi
  log "从本地二进制安装: $src"
  sudo install -m 755 "$src" "$MIHOMO_BIN"
  log "mihomo 已安装到 $MIHOMO_BIN ($(file "$MIHOMO_BIN" | cut -d: -f2))"
}

install_unit() {
  log "创建 systemd 单元 $UNIT ..."
  sudo tee "$UNIT" > /dev/null <<EOF
[Unit]
Description=LAN proxy share (mihomo) for lab egress
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=${MIHOMO_BIN} -d ${CONFIG_DIR}
Restart=always
RestartSec=3
User=root
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload
  log "systemd 单元已就绪（未启用，待配置文件就位后 start）"
}

prepare_config_dir() {
  log "准备配置目录 $CONFIG_DIR ..."
  sudo mkdir -p "$CONFIG_DIR"
  log "目录已就绪。请属主本人将有效 work.yaml scp 到 ${CONFIG_FILE}（权限 600）"
  log "示例：scp MBP:~/.config/clash/profiles/work.yaml ops@192.168.77.237:/tmp/mihomo-config.yaml"
  log "      sudo install -m 600 /tmp/mihomo-config.yaml ${CONFIG_FILE}"
}

start_service() {
  if [ ! -f "$CONFIG_FILE" ]; then
    log "错误：$CONFIG_FILE 不存在，请先由属主配置" >&2
    exit 1
  fi
  # 安全边界：强制只绑 LAN IP，且端口为 7890（只加/改这两行，不碰订阅节点内容）
  log "确保监听 ${LISTEN_IP}:${LISTEN_PORT}（非 0.0.0.0）..."
  sudo sed -i "/^bind-address:/d; /^mixed-port:/d" "$CONFIG_FILE"
  sudo sed -i "1i mixed-port: ${LISTEN_PORT}\nbind-address: ${LISTEN_IP}" "$CONFIG_FILE"
  log "配置前 3 行（脱敏检查）:"
  sudo head -3 "$CONFIG_FILE" | sed -E 's/(server:|password:|uuid:).*/\1 [REDACTED]/'
  sudo systemctl enable --now land-proxy.service
  sleep 3
  sudo systemctl status land-proxy.service --no-pager | head -8
}

verify() {
  log "=== 验证 ==="
  log "服务状态: $(sudo systemctl is-active land-proxy.service)"
  log "监听端口:"
  ss -tlnp 2>/dev/null | grep "$LISTEN_PORT" || echo "  未监听 $LISTEN_PORT"
  log "从 net-01 本地经代理测境外:"
  curl -sS -x "http://${LISTEN_IP}:${LISTEN_PORT}" -o /dev/null -w "  HF=%{http_code} time=%{time_total}s\n" --max-time 15 https://huggingface.co || true
}

uninstall() {
  log "卸载 land-proxy.service..."
  sudo systemctl disable --now land-proxy.service 2>/dev/null || true
  sudo rm -f "$UNIT"
  sudo systemctl daemon-reload
  log "服务已卸载。mihomo 二进制与配置保留（如需彻底删除：sudo rm -f $MIHOMO_BIN; sudo rm -rf $CONFIG_DIR）"
}

case "${1:-}" in
  install) install_mihomo; install_unit; prepare_config_dir ;;
  install-local) install_mihomo_local "${2:-/tmp/mihomo-amd64}"; install_unit; prepare_config_dir ;;
  start) start_service ;;
  verify) verify ;;
  uninstall) uninstall ;;
  *) echo "用法: $0 {install|install-local [二进制路径]|start|verify|uninstall}" >&2; exit 1 ;;
esac
