#!/usr/bin/env bash
set -euo pipefail

# unit-nas-01 (绿联 DH4300 Plus) Docker 版 Tailscale + 备份目录落地脚本：
# - 使用官方 GHCR 镜像 ghcr.io/tailscale/tailscale:stable（unit-nas-01 可直连免 Docker Hub 代理）
#   + network_mode=host，状态持久化到 /volume1/docker/tailscale/state，免疫 UGOS 16GB overlay 固件升级；
# - 自动检测 Docker daemon 状态，若处于 failed/inactive 则 reset-failed 并拉起（不改动 UGOS 原生 disable 策略），失败时打印诊断日志；
# - 若同目录存在离线镜像 tailscale-arm64.tar，则先自动 docker load 再拉起容器；
# - 注入 exec-host-01 (192.168.77.10:17890) 控制面代理，NO_PROXY 放行内网/Tailnet/自建 DERP；
# - 自动配置幂等防火墙规则，仅放行 tailscale0（100.64.0.0/10 与 fd7a:115c:a1e0::/48）到 TCP 22 并通过 systemd timer 持久化；
# - 顺带初始化 /volume1/backups/{pve-vzdump,fleet-state,models-archive} 目录结构。
# 支持：--stage-only [--base-dir <dir>] [--image <ref>] [proxy_url] 仅生成 compose 与脚本（无需 sudo/docker）。

DEFAULT_BASE_DIR="/volume1/docker/tailscale"
DEFAULT_PROXY_URL="http://192.168.77.10:17890"
DEFAULT_IMAGE="ghcr.io/tailscale/tailscale:stable"
NO_PROXY_VAL="localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,.local,.ts.net,derp.fshwjw.top,derp-bj.fshwjw.top,derp-light.fshwjw.top"

BASE_DIR="$DEFAULT_BASE_DIR"
IMAGE="$DEFAULT_IMAGE"
STAGE_ONLY=0
PROXY_URL=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --stage-only)
      STAGE_ONLY=1
      shift
      ;;
    --base-dir)
      [[ $# -ge 2 ]] || { echo "ERROR: --base-dir 需要指定目录" >&2; exit 2; }
      BASE_DIR="$2"
      shift 2
      ;;
    --image)
      [[ $# -ge 2 ]] || { echo "ERROR: --image 需要指定镜像名" >&2; exit 2; }
      IMAGE="$2"
      shift 2
      ;;
    -h|--help)
      echo "用法: $0 [--stage-only] [--base-dir <dir>] [--image <ref>] [proxy_url]"
      exit 0
      ;;
    -*)
      echo "ERROR: 未知参数: $1" >&2
      exit 2
      ;;
    *)
      PROXY_URL="$1"
      shift
      ;;
  esac
done

PROXY_URL="${PROXY_URL:-$DEFAULT_PROXY_URL}"
COMPOSE_FILE="${BASE_DIR}/docker-compose.yml"
STATE_DIR="${BASE_DIR}/state"
FW_SCRIPT="${BASE_DIR}/ensure-tailscale-ssh-fw.sh"

write_compose_files() {
  mkdir -p "$STATE_DIR"
  cat > "${COMPOSE_FILE}.tmp" <<EOF
services:
  tailscale:
    image: ${IMAGE}
    container_name: unit-nas-01-tailscale
    hostname: unit-nas-01
    network_mode: host
    restart: unless-stopped
    cap_add:
      - NET_ADMIN
      - NET_RAW
    volumes:
      - ${STATE_DIR}:/var/lib/tailscale
      - /dev/net/tun:/dev/net/tun
    environment:
      TS_STATE_DIR: /var/lib/tailscale
      TS_HOSTNAME: unit-nas-01
      TS_USERSPACE: "false"
      TS_EXTRA_ARGS: --accept-dns=false
      HTTP_PROXY: ${PROXY_URL}
      http_proxy: ${PROXY_URL}
      HTTPS_PROXY: ${PROXY_URL}
      https_proxy: ${PROXY_URL}
      NO_PROXY: ${NO_PROXY_VAL}
      no_proxy: ${NO_PROXY_VAL}
EOF
  mv "${COMPOSE_FILE}.tmp" "$COMPOSE_FILE"
  echo "Staged compose: $COMPOSE_FILE (state=$STATE_DIR)"

  cat > "${FW_SCRIPT}.tmp" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PATH="/usr/sbin:/sbin:/usr/bin:/bin:${PATH:-}"

if command -v iptables >/dev/null 2>&1 && iptables -nL UG_SSH_INPUT >/dev/null 2>&1; then
  if ! iptables -C UG_SSH_INPUT -i tailscale0 -s 100.64.0.0/10 -p tcp --dport 22 -j ACCEPT 2>/dev/null; then
    iptables -I UG_SSH_INPUT 1 -i tailscale0 -s 100.64.0.0/10 -p tcp --dport 22 -j ACCEPT
  fi
fi

if command -v ip6tables >/dev/null 2>&1 && ip6tables -nL UG_SSH_INPUT >/dev/null 2>&1; then
  if ! ip6tables -C UG_SSH_INPUT -i tailscale0 -s fd7a:115c:a1e0::/48 -p tcp --dport 22 -j ACCEPT 2>/dev/null; then
    ip6tables -I UG_SSH_INPUT 1 -i tailscale0 -s fd7a:115c:a1e0::/48 -p tcp --dport 22 -j ACCEPT
  fi
fi
EOF
  chmod 755 "${FW_SCRIPT}.tmp"
  mv "${FW_SCRIPT}.tmp" "$FW_SCRIPT"
  echo "Staged fw script: $FW_SCRIPT"
}

ensure_docker_daemon() {
  if sudo docker info >/dev/null 2>&1; then
    return 0
  fi

  echo "Docker daemon 未就绪，尝试 reset-failed 并拉起 containerd / docker.socket / docker.service..."
  sudo systemctl reset-failed containerd.service docker.socket docker.service 2>/dev/null || true
  sudo systemctl start containerd.service docker.socket docker.service || true

  for _ in $(seq 1 15); do
    if sudo docker info >/dev/null 2>&1; then
      echo "Docker daemon 已就绪"
      return 0
    fi
    sleep 1
  done

  echo "ERROR: Docker daemon 仍未就绪，诊断信息如下:" >&2
  sudo systemctl status docker.service docker.socket --no-pager -l >&2 || true
  sudo journalctl -u docker.service -n 40 --no-pager >&2 || true
  exit 1
}

install_tailscale_ssh_firewall() {
  sudo bash "$FW_SCRIPT"

  sudo tee /etc/systemd/system/unit-nas-tailscale-ssh-fw.service >/dev/null <<EOF
[Unit]
Description=Ensure UG_SSH_INPUT allows Tailscale tailscale0 SSH on unit-nas-01
After=network-online.target net_serv.service docker_serv.service
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=${FW_SCRIPT}

[Install]
WantedBy=multi-user.target
EOF

  sudo tee /etc/systemd/system/unit-nas-tailscale-ssh-fw.timer >/dev/null <<'EOF'
[Unit]
Description=Periodically ensure UG_SSH_INPUT allows Tailscale tailscale0 SSH

[Timer]
OnBootSec=45s
OnUnitActiveSec=2min
AccuracySec=15s

[Install]
WantedBy=timers.target
EOF

  sudo systemctl daemon-reload
  sudo systemctl enable --now unit-nas-tailscale-ssh-fw.timer
  sudo iptables -S UG_SSH_INPUT 2>/dev/null | head -n 6 || true
}

if [[ "$STAGE_ONLY" -eq 1 ]]; then
  write_compose_files
  exit 0
fi

echo ">>> 0. 预检代理连通性: $PROXY_URL -> https://controlplane.tailscale.com/"
http_code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 -x "$PROXY_URL" https://controlplane.tailscale.com/ || echo "000")"
if [[ ! "$http_code" =~ ^[23][0-9][0-9]$ ]]; then
  echo "ERROR: 控制面代理预检失败 (HTTP=$http_code via $PROXY_URL)" >&2
  exit 1
fi
echo "Pre-flight OK: HTTP=$http_code"

echo ">>> 1. 获取 sudo 授权并准备目录"
sudo -v
write_compose_files
sudo mkdir -p /volume1/backups/pve-vzdump /volume1/backups/fleet-state /volume1/backups/models-archive

echo ">>> 2. 检查并确保 Docker daemon 就绪"
ensure_docker_daemon

echo ">>> 3. 拉起 unit-nas-01-tailscale 容器 (${IMAGE})"
if [[ -f "${BASE_DIR}/tailscale-arm64.tar" ]]; then
  echo "检测到离线镜像 ${BASE_DIR}/tailscale-arm64.tar，先执行 docker load..."
  sudo docker load -i "${BASE_DIR}/tailscale-arm64.tar"
fi
sudo docker compose -f "$COMPOSE_FILE" up -d

echo ">>> 4. 放行 Tailscale tailscale0 SSH (UG_SSH_INPUT) 并注册持久化 timer"
install_tailscale_ssh_firewall

echo ">>> 5. 轮询 Tailscale 状态与授权 URL (最多 40s)"
for _ in $(seq 1 20); do
  raw="$(sudo docker exec unit-nas-01-tailscale tailscale status --json 2>/dev/null || true)"
  if [[ -n "$raw" ]]; then
    if python3 - "$raw" <<'PY'
import json
import sys

d = json.loads(sys.argv[1])
s = d.get("Self") or {}
state = d.get("BackendState")
auth = d.get("AuthURL")
ips = d.get("TailscaleIPs")
if state == "Running":
    print(f"BackendState={state} Online={s.get('Online')} Relay={s.get('Relay')} Health={d.get('Health')} TailscaleIPs={ips}")
    sys.exit(0)
elif state == "NeedsLogin" and auth:
    print(f"BackendState={state} Online={s.get('Online')} Relay={s.get('Relay')} Health={d.get('Health')} TailscaleIPs={ips} AuthURL={auth}")
    print(">>> 请在 60 秒内在浏览器打开上方 AuthURL 完成设备授权（超时容器会自动重启并生成新链接）")
    sys.exit(0)
sys.exit(1)
PY
    then
      exit 0
    fi
  fi
  sleep 2
done

echo "WARNING: 40s 后容器仍未返回有效状态或 AuthURL，最近容器日志:" >&2
sudo docker logs --tail 30 unit-nas-01-tailscale >&2 || true
exit 1
