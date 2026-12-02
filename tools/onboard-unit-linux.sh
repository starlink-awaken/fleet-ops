#!/usr/bin/env bash
set -euo pipefail

# 单位实验网新 Linux 节点一键标准化纳管脚本（Debian 13 / Ubuntu / PVE）：
# - 对齐四码合一 OS hostname 与 /etc/hosts (127.0.1.1)；
# - 可选写入 systemd-networkd 静态 IP（默认网关 192.168.77.1，防错配）；
# - 部署基础守护（chrony、journald 500M、prometheus-node-exporter 仅绑 127.0.0.1:9100）；
# - 安装/配置 tailscaled + exec-host-01 控制面代理 drop-in（NO_PROXY 含三座自建 DERP）；
# - 可选为 2011/2012 Mac mini (HM65/HM77) 开启断电来电自动开机；
# - 末段输出可直接粘贴到 inventory/hosts.toml 的 [[host]] 片段（含实测序列号/MAC/Tailnet IP）。

HOSTNAME_TARGET=""
IP_CIDR=""
IFACE=""
GATEWAY="192.168.77.1"
PROXY_URL="http://192.168.77.10:17890"
ENABLE_MACMINI_AC=0
DRY_RUN=0
NO_PROXY_VAL="localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,.local,.ts.net,derp.fshwjw.top,derp-bj.fshwjw.top,derp-light.fshwjw.top"

usage() {
  cat <<'EOF'
用法: onboard-unit-linux.sh --hostname <标准名> [选项]

选项:
  --hostname <name>       必选。四码合一标准名（如 unit-bot-09 / unit-hv-05）
  --ip <cidr>             可选。配置 systemd-networkd 静态 IPv4（如 192.168.77.29/24）
  --iface <nic>           可选。静态网卡名（默认取当前默认路由出口网卡）
  --gateway <gw>          可选。默认网关（默认 192.168.77.1）
  --proxy <url>           可选。Tailscale 控制面代理（默认 http://192.168.77.10:17890）
  --macmini-power-on-ac   可选。开启 2011/2012 Mac mini 来电自动开机 (PCI 00:1f.0 0xa4 bit0=0)
  --dry-run               可选。仅打印执行计划与参数校验，不做系统写入
  -h, --help              显示帮助
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --hostname)
      [[ $# -ge 2 ]] || { echo "ERROR: --hostname 需要参数" >&2; exit 2; }
      HOSTNAME_TARGET="$2"
      shift 2
      ;;
    --ip)
      [[ $# -ge 2 ]] || { echo "ERROR: --ip 需要 CIDR 参数" >&2; exit 2; }
      IP_CIDR="$2"
      shift 2
      ;;
    --iface)
      [[ $# -ge 2 ]] || { echo "ERROR: --iface 需要网卡名" >&2; exit 2; }
      IFACE="$2"
      shift 2
      ;;
    --gateway)
      [[ $# -ge 2 ]] || { echo "ERROR: --gateway 需要 IP 参数" >&2; exit 2; }
      GATEWAY="$2"
      shift 2
      ;;
    --proxy)
      [[ $# -ge 2 ]] || { echo "ERROR: --proxy 需要 URL 参数" >&2; exit 2; }
      PROXY_URL="$2"
      shift 2
      ;;
    --macmini-power-on-ac)
      ENABLE_MACMINI_AC=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: 未知参数: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ -z "$HOSTNAME_TARGET" ]]; then
  echo "ERROR: 必须指定 --hostname" >&2
  usage >&2
  exit 2
fi

if [[ ! "$HOSTNAME_TARGET" =~ ^[a-z0-9][a-z0-9-]{1,62}$ ]]; then
  echo "ERROR: 非法 hostname '$HOSTNAME_TARGET'（仅允许小写字母、数字与连字符）" >&2
  exit 2
fi

if [[ -n "$IP_CIDR" && ! "$IP_CIDR" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/[0-9]{1,2}$ ]]; then
  echo "ERROR: 非法 --ip CIDR '$IP_CIDR'（示例: 192.168.77.29/24）" >&2
  exit 2
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  cat <<EOF
DRY_RUN_OK:
  hostname: ${HOSTNAME_TARGET}
  static_ip: ${IP_CIDR:-keep-existing}
  iface: ${IFACE:-auto-detect}
  gateway: ${GATEWAY}
  proxy: ${PROXY_URL}
  no_proxy: ${NO_PROXY_VAL}
  macmini_power_on_ac: ${ENABLE_MACMINI_AC}
  baseline_packages: chrony prometheus-node-exporter unattended-upgrades pciutils curl ca-certificates
  node_exporter_listen: 127.0.0.1:9100
  journald_max_use: 500M
EOF
  exit 0
fi

if [[ "$(id -u)" -ne 0 ]]; then
  exec sudo -E bash "$0" "$@"
fi

echo ">>> 1. 设置 OS 主机名 (${HOSTNAME_TARGET}) 与 /etc/hosts"
hostnamectl set-hostname "$HOSTNAME_TARGET"
python3 - "$HOSTNAME_TARGET" <<'PY'
import pathlib
import sys

hn = sys.argv[1]
hosts_path = pathlib.Path("/etc/hosts")
lines = hosts_path.read_text().splitlines() if hosts_path.exists() else ["127.0.0.1 localhost"]
filtered = [ln for ln in lines if not ln.lstrip().startswith("127.0.1.1")]
filtered.append(f"127.0.1.1\t{hn}")
hosts_path.write_text("\n".join(filtered) + "\n")
PY

if [[ -n "$IP_CIDR" ]]; then
  if [[ -z "$IFACE" ]]; then
    IFACE="$(ip -4 route show default 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}')"
  fi
  if [[ -z "$IFACE" ]]; then
    IFACE="$(ip -o link show | awk -F': ' '$2 != "lo" {print $2; exit}')"
  fi
  if [[ -z "$IFACE" ]]; then
    echo "ERROR: 无法识别默认网卡，请通过 --iface 显式指定" >&2
    exit 1
  fi
  echo ">>> 2. 写入 systemd-networkd 静态配置 (${IFACE}: ${IP_CIDR}, gw=${GATEWAY})"
  mkdir -p /etc/systemd/network
  cat > /etc/systemd/network/20-unit-static.network <<EOF
[Match]
Name=${IFACE}

[Network]
Address=${IP_CIDR}
Gateway=${GATEWAY}
DNS=223.5.5.5
DNS=119.29.29.29
DNS=${GATEWAY}
EOF
  if systemctl is-enabled systemd-networkd >/dev/null 2>&1 || systemctl is-active systemd-networkd >/dev/null 2>&1; then
    systemctl enable systemd-networkd >/dev/null 2>&1 || true
    systemctl reload-or-restart systemd-networkd
  fi
fi

echo ">>> 3. 安装基础运维包并收口 journald / node_exporter"
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y chrony prometheus-node-exporter unattended-upgrades pciutils curl ca-certificates

mkdir -p /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/99-fleet.conf <<'EOF'
[Journal]
Storage=persistent
SystemMaxUse=500M
MaxRetentionSec=1month
EOF
systemctl restart systemd-journald

cat > /etc/default/prometheus-node-exporter <<'EOF'
ARGS="--web.listen-address=127.0.0.1:9100"
EOF
systemctl enable --now chrony unattended-upgrades prometheus-node-exporter
systemctl restart prometheus-node-exporter

if [[ "$ENABLE_MACMINI_AC" -eq 1 ]]; then
  echo ">>> 4. 配置 Mac mini 来电自动开机"
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  if [[ -x "${SCRIPT_DIR}/enable-macmini-power-on-ac.sh" ]]; then
    bash "${SCRIPT_DIR}/enable-macmini-power-on-ac.sh"
  else
    SETPCI_BIN="$(command -v setpci)"
    "$SETPCI_BIN" -s 00:1f.0 0xa4.b=0:1
    cat > /etc/systemd/system/macmini-power-on-ac.service <<EOF
[Unit]
Description=Enable AC power-loss auto boot on Mac mini LPC (00:1f.0 0xa4 bit0=0)
DefaultDependencies=no
After=local-fs.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=${SETPCI_BIN} -s 00:1f.0 0xa4.b=0:1

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --now macmini-power-on-ac.service
  fi
fi

echo ">>> 5. 配置 Tailscale 控制面代理 ($PROXY_URL)"
if ! command -v tailscale >/dev/null 2>&1; then
  curl -fsSL https://tailscale.com/install.sh | sh
fi
mkdir -p /etc/systemd/system/tailscaled.service.d
cat > /etc/systemd/system/tailscaled.service.d/10-controlplane-proxy.conf <<EOF
[Service]
Environment="HTTP_PROXY=${PROXY_URL}"
Environment="HTTPS_PROXY=${PROXY_URL}"
Environment="NO_PROXY=${NO_PROXY_VAL}"
EOF
systemctl daemon-reload
systemctl enable --now tailscaled
systemctl restart tailscaled

nohup tailscale up --hostname="$HOSTNAME_TARGET" >/tmp/tailscale-up.log 2>&1 &
sleep 3

serial="$(cat /sys/class/dmi/id/product_serial 2>/dev/null || echo 'UNKNOWN')"
nic="${IFACE:-$(ip -4 route show default 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}')}"
mac="$(cat "/sys/class/net/${nic}/address" 2>/dev/null || echo '00:00:00:00:00:00')"
lan_ip_only="$(ip -4 -o addr show dev "$nic" 2>/dev/null | awk '{split($4,a,"/"); print a[1]; exit}')"
ts_json="$(tailscale status --json 2>/dev/null || echo '{}')"
ts_ip="$(python3 -c 'import sys,json; d=json.load(sys.stdin); print((d.get("TailscaleIPs") or ["PENDING"])[0])' <<<"$ts_json" 2>/dev/null || echo 'PENDING')"
auth_url="$(python3 -c 'import sys,json; d=json.load(sys.stdin); print(d.get("AuthURL") or "")' <<<"$ts_json" 2>/dev/null || echo '')"

echo ""
echo "=== 采回硬件信息与 [[host]] 登记模板 ==="
echo "# Serial: ${serial} | AuthURL: ${auth_url:-none}"
cat <<EOF
[[host]]
id = "${HOSTNAME_TARGET}"
access_name = "${HOSTNAME_TARGET}"
display_name = "${HOSTNAME_TARGET}"
aliases = []
role = "worker"
node_types = ["bot"]
tier = "T2"
zone = "lab"
os = "linux"
status = "active"
reach = "tailnet"
tailnet_name = "${HOSTNAME_TARGET}"
tailnet_ip = "${ts_ip}"
lan_ip = "${lan_ip_only}"
wol_mac = "${mac}"
ssh_alias = "${HOSTNAME_TARGET}"
ssh_user = "root"
ssh_keys = ["id_ed25519_um870", "id_ed25519"]
notes = "Serial ${serial}; onboarded via tools/onboard-unit-linux.sh."
EOF
