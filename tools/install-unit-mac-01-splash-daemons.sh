#!/usr/bin/env bash
set -euo pipefail

# unit-mac-01 Splash 推理服务迁入系统 LaunchDaemon（无头自启，不依赖桌面登录 gui/501）：
# 1. 校验两个现网启动脚本（8001=Dense, 8002=MoE）；
# 2. 停用并归档用户级 ~/Library/LaunchAgents/com.user.splash-{dense-8001,moe-8002}.plist；
# 3. 写入 /Library/LaunchDaemons/com.local.splash-{dense-8001,moe-8002}.plist；
# 4. 等待旧端口释放后重载，并轮询 :8001 与 :8002 返回 HTTP 200。

USER_NAME="xiamingxing"
USER_HOME="/Users/xiamingxing"
DENSE_SCRIPT="${USER_HOME}/.local/bin/serve-splash-active-dense-8001.sh"
MOE_SCRIPT="${USER_HOME}/.local/bin/serve-splash-active-moe-8002.sh"
LOG_DIR="${USER_HOME}/Library/Logs/WorkAgent"
DISABLED_DIR="${USER_HOME}/Library/LaunchAgents.disabled"
BACKUP_DIR="/var/backups/fleet-ops"
UID_NUM="$(id -u "$USER_NAME")"

for s in "$DENSE_SCRIPT" "$MOE_SCRIPT"; do
  if [[ ! -x "$s" ]]; then
    echo "ERROR: 启动脚本缺失或不可执行: $s" >&2
    exit 1
  fi
done

echo ">>> 0. 获取 sudo 授权"
sudo -v

sudo mkdir -p "$LOG_DIR" "$DISABLED_DIR" "$BACKUP_DIR"
sudo chown "${USER_NAME}:staff" "$LOG_DIR" "$DISABLED_DIR"

echo ">>> 1. 停用并归档旧用户级 Splash LaunchAgents"
for name in com.user.splash-dense-8001 com.user.splash-moe-8002; do
  agent="${USER_HOME}/Library/LaunchAgents/${name}.plist"
  if [[ -f "$agent" ]]; then
    sudo -u "$USER_NAME" launchctl bootout "gui/${UID_NUM}" "$agent" 2>/dev/null || sudo -u "$USER_NAME" launchctl unload "$agent" 2>/dev/null || true
    sudo mv "$agent" "${DISABLED_DIR}/${name}.plist.bak-$(date +%Y%m%d-%H%M%S)"
    echo "已归档: $agent"
  fi
done

echo ">>> 2. 等待 :8001 与 :8002 端口释放 (最多 10s)"
for _ in $(seq 1 10); do
  p8001=0
  p8002=0
  nc -z -G 1 127.0.0.1 8001 >/dev/null 2>&1 || p8001=1
  nc -z -G 1 127.0.0.1 8002 >/dev/null 2>&1 || p8002=1
  if [[ "$p8001" -eq 1 && "$p8002" -eq 1 ]]; then
    break
  fi
  sleep 1
done

write_daemon_plist() {
  local label="$1"
  local script_path="$2"
  local log_stem="$3"
  local dst="/Library/LaunchDaemons/${label}.plist"
  local tmp
  tmp="$(mktemp)"

  cat >"$tmp" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>EnvironmentVariables</key>
	<dict>
		<key>HF_HUB_OFFLINE</key>
		<string>1</string>
		<key>HOME</key>
		<string>${USER_HOME}</string>
		<key>PATH</key>
		<string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${USER_HOME}/.local/bin</string>
		<key>PYTHONUNBUFFERED</key>
		<string>1</string>
		<key>TOKENIZERS_PARALLELISM</key>
		<string>false</string>
		<key>TRANSFORMERS_OFFLINE</key>
		<string>1</string>
	</dict>
	<key>KeepAlive</key>
	<true/>
	<key>Label</key>
	<string>${label}</string>
	<key>ProcessType</key>
	<string>Background</string>
	<key>ProgramArguments</key>
	<array>
		<string>/bin/bash</string>
		<string>${script_path}</string>
	</array>
	<key>RunAtLoad</key>
	<true/>
	<key>StandardErrorPath</key>
	<string>${LOG_DIR}/${log_stem}.error.log</string>
	<key>StandardOutPath</key>
	<string>${LOG_DIR}/${log_stem}.log</string>
	<key>ThrottleInterval</key>
	<integer>30</integer>
	<key>UserName</key>
	<string>${USER_NAME}</string>
</dict>
</plist>
EOF

  if [[ -f "$dst" ]]; then
    sudo cp -a "$dst" "${BACKUP_DIR}/$(basename "$dst").bak-$(date +%Y%m%d-%H%M%S)"
  fi
  sudo install -m 644 -o root -g wheel "$tmp" "$dst"
  rm -f "$tmp"
  sudo plutil -lint "$dst"
  sudo launchctl bootout system "$dst" 2>/dev/null || true
  sleep 1
  sudo launchctl bootstrap system "$dst"
  echo "已部署并启动: $dst"
}

echo ">>> 3. 安装并启动两个系统级 Splash LaunchDaemon"
write_daemon_plist "com.local.splash-dense-8001" "$DENSE_SCRIPT" "splash-dense-8001"
write_daemon_plist "com.local.splash-moe-8002" "$MOE_SCRIPT" "splash-moe-8002"

echo ">>> 4. 轮询校验 :8001 与 :8002 (最多 90s)"
ok_8001=0
ok_8002=0
for _ in $(seq 1 45); do
  if [[ "$ok_8001" -eq 0 ]]; then
    c1=$(curl -sS --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:8001/v1/models" 2>/dev/null || echo "000")
    [[ "$c1" == "200" ]] && ok_8001=1
  fi
  if [[ "$ok_8002" -eq 0 ]]; then
    c2=$(curl -sS --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:8002/v1/models" 2>/dev/null || echo "000")
    [[ "$c2" == "200" ]] && ok_8002=1
  fi
  if [[ "$ok_8001" -eq 1 && "$ok_8002" -eq 1 ]]; then
    echo "SPLASH_DAEMONS_OK: 8001=200, 8002=200"
    exit 0
  fi
  sleep 2
done

echo "WARNING: 超时未全量就绪 (ok_8001=$ok_8001, ok_8002=$ok_8002)，请检查 $LOG_DIR/splash-*.error.log" >&2
exit 1
