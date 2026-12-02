#!/usr/bin/env bash
set -euo pipefail

# 为 2011/2012 Mac mini (Intel HM65 8086:1c49 / HM77 8086:1e57) 开启“断电来电自动开机”：
# - 仅将 PCI 00:1f.0 LPC Bridge 寄存器 0xa4 的 bit 0 (AFTERG3_EN) 清零（setpci 0xa4.b=0:1）；
# - 安装 systemd oneshot 服务持久化该寄存器状态，确保冷重启/掉电后寄存器不回退。

SERVICE_PATH="/etc/systemd/system/macmini-power-on-ac.service"

if [[ "$(id -u)" -ne 0 ]]; then
  exec sudo -E bash "$0" "$@"
fi

LSPCI_BIN="$(command -v lspci || true)"
SETPCI_BIN="$(command -v setpci || true)"

if [[ -z "$LSPCI_BIN" || -z "$SETPCI_BIN" ]]; then
  echo "ERROR: 缺少 lspci 或 setpci（请安装 pciutils）" >&2
  exit 1
fi

PCI_ID="$("$LSPCI_BIN" -n -s 00:1f.0 2>/dev/null | awk '{print $3}')"
case "$PCI_ID" in
  8086:1c49|8086:1e57)
    ;;
  *)
    echo "ERROR: 不支持的 LPC 芯片组 '${PCI_ID:-unknown}'，仅支持 Intel HM65 (8086:1c49) 与 HM77 (8086:1e57)" >&2
    exit 1
    ;;
esac

before="$("$SETPCI_BIN" -s 00:1f.0 0xa4.b)"
"$SETPCI_BIN" -s 00:1f.0 0xa4.b=0:1
after="$("$SETPCI_BIN" -s 00:1f.0 0xa4.b)"

if (( (16#${after} & 1) != 0 )); then
  echo "ERROR: 寄存器 0xa4 bit0 未清零 (before=0x${before}, after=0x${after})" >&2
  exit 1
fi

cat > "${SERVICE_PATH}.tmp" <<EOF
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

chmod 644 "${SERVICE_PATH}.tmp"
mv "${SERVICE_PATH}.tmp" "$SERVICE_PATH"

systemctl daemon-reload
systemctl enable --now macmini-power-on-ac.service

enabled_state="$(systemctl is-enabled macmini-power-on-ac.service)"
active_state="$(systemctl is-active macmini-power-on-ac.service)"
final_val="$("$SETPCI_BIN" -s 00:1f.0 0xa4.b)"
echo "MACMINI_POWER_ON_AC_OK: host=$(hostname) pci=${PCI_ID} before=0x${before} after=0x${final_val} enabled=${enabled_state} active=${active_state}"
