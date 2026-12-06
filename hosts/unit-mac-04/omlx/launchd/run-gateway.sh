#!/bin/sh
# oMLX 统一网关(LiteLLM :4000)的真实启动脚本。
#
# 同 run-autostart.sh: 经 sshd 上下文才能读外接卷上的 litellm-config.yaml。
# 本脚本由 sshd 以 forced command 调起(见 ~/.ssh/authorized_keys 的 omlx-localhost-* 条目)。
OMLX_ROOT="${OMLX_ROOT:-/Volumes/Model/omlx}"
GW_CFG="$OMLX_ROOT/gateway/litellm-config.yaml"
GW_BIN="$OMLX_ROOT/gateway/venv/bin/litellm"

if [ ! -d "$OMLX_ROOT" ]; then
  echo "[run-gateway] $OMLX_ROOT 未挂载, 静默退出"
  exit 0
fi
if [ ! -f "$GW_CFG" ]; then
  echo "[run-gateway] 缺网关配置 $GW_CFG, 静默退出"
  exit 0
fi

oldpid="$(lsof -nP -iTCP:4000 -sTCP:LISTEN -t 2>/dev/null | head -1)"
if [ -n "$oldpid" ]; then
  echo "[run-gateway] 清理残留 :4000 进程 pid=$oldpid"
  kill "$oldpid" 2>/dev/null || true
  sleep 1
fi

echo "[run-gateway] 启动网关 127.0.0.1:4000 (对外由 tailscale serve 暴露)"
# ⚠ 孤儿自检 —— launchd 的 bootout 只杀作业的 ssh 客户端, 而本脚本是 sshd 以
#   forced command 派生的 ⇒ 客户端一死, 本进程被 re-parent 到 pid 1 并继续跑,
#   会一直占着 :4000, 让新实例起不来(2026-12-06 实测: 同类问题见 run-resident.sh)。
ppid="$(ps -o ppid= -p $$ 2>/dev/null | tr -d ' ')"
if [ "$ppid" = "1" ]; then
  echo "[run-gateway] 已是孤儿(父进程=1, ssh 会话已断) —— 退出, 让 launchd 重拉"
  exit 0
fi
# ⚠ 只绑回环, 不绑 0.0.0.0 —— 两个原因:
#   ① macOS 应用防火墙会拦下"未在允许清单里的二进制"接受的外来连接(本机无免密 sudo,
#      加白名单要人工一步; 而 tailscaled 本身是系统应用不受影响);
#   ② 对外暴露由 tailscale serve 承担(它按 MagicDNS 名做 Host 路由),
#      单一 socket 归属更干净, 不会两个进程抢同一个端口。
exec "$GW_BIN" --config "$GW_CFG" --host 127.0.0.1 --port 4000
