#!/bin/sh
# oMLX 统一网关(LiteLLM :4000)的真实启动脚本。
#
# 同 run-autostart.sh: 经 sshd 上下文才能读外接卷上的 litellm-config.yaml。
# 本脚本由 sshd 以 forced command 调起(见 ~/.ssh/authorized_keys 的 omlx-localhost-* 条目)。
OMLX_ROOT="${OMLX_ROOT:-/Volumes/Model/omlx}"
GW_CFG="$OMLX_ROOT/gateway/litellm-config.yaml"
GW_BIN="$OMLX_ROOT/gateway/venv/bin/litellm"

if [ ! -d "$OMLX_ROOT" ]; then
  # ⚠ 唯一允许退 0 的分支: 卷没挂载 ⇒⇒ 那是**刻意**等 WatchPaths(conf/models.json
  #   在卷上)再触发的正常退出 ⇒⇒ 退 0 是对的(见文件头「退出码约定」)。
  echo "[run-gateway] $OMLX_ROOT 未挂载, 静默退出"
  exit 0
fi
if [ ! -f "$GW_CFG" ]; then
  # ⚠⚠ 退**非 0**: 缺配置 ⇒⇒ **我起不来** ⇒⇒ 不能报成功。
  #   作业的 KeepAlive 是 KeepAlive{SuccessfulExit=false} ⇒⇒ 退 0 = launchd 认定
  #   「正常结束」⇒⇒ 从此不再拉 ⇒⇒ 网关**永久变暗**(WatchPaths 只盯 conf/models.json,
  #   不盯网关配置 ⇒⇒ 没有第二次触发)。⇒⇒ 退 1 ⇒⇒ launchd 退避后继续拉 ⇒⇒ 自愈。
  echo "[run-gateway] 缺网关配置 $GW_CFG, 本次退出(退非 0 让 launchd 继续拉)"
  exit 1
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
#
# ⚠⚠⚥ 退出码的约定(2026-12-10 实测事故, 台账 §0.58 / §0.60):
#   作业的 KeepAlive 是 **KeepAlive{SuccessfulExit=false}** ⇒⇒
#   **退出码 0 = 「正常结束」⇒⇒ launchd 从此不再拉起它**;
#   退出码非 0 ⇒⇒ launchd 会按 ThrottleInterval(30 s) 退避后继续拉。
#   ⇒⇒ 凡是「**我起不来 / 我不是那个在跑的**」的分支, 一律退**非 0**:
#     退 0 等于**骗 launchd 说「没事」**, 而网关其实已经没了 ⇒⇒ 作业**永久变暗**。
#   ⇒⇒ 唯一保留退 0 的是「卷没挂载」—— 那是**刻意**等 WatchPaths 再触发的正常退出。
ppid="$(ps -o ppid= -p $$ 2>/dev/null | tr -d ' ')"
if [ "$ppid" = "1" ]; then
  # ⚠ 退**非 0**: 消息本来就写着「让 launchd 重拉」⇒⇒ 退 0 才是自相矛盾。
  echo "[run-gateway] 已是孤儿(父进程=1, ssh 会话已断) —— 退出, 让 launchd 重拉"
  exit 1
fi
# ⚠ 只绑回环, 不绑 0.0.0.0 —— 两个原因:
#   ① macOS 应用防火墙会拦下"未在允许清单里的二进制"接受的外来连接(本机无免密 sudo,
#      加白名单要人工一步; 而 tailscaled 本身是系统应用不受影响);
#   ② 对外暴露由 tailscale serve 承担(它按 MagicDNS 名做 Host 路由),
#      单一 socket 归属更干净, 不会两个进程抢同一个端口。
#
# ⚠⚠⚥ 云端 Provider 的出网策略(2026-12-10 实测, 台账 §0.61):
#   站点 WAN 的唯一出口是 5G CPE 的蜂窝上行, 而该 CPE 的调制解调器**未驻网**
#   (实测 rsrp=0 / 无运营商 / waninfo 无 IP, 2026-12-10)⇒⇒ 本机**整机没有出网**
#   ⇒⇒ 网关三条云端路由(nvidia / glm / longcat)的上游调用全部超时(站点侧 http=000)。
#   ⇒⇒ 但站点有一条**可用的兜底出网**: 救援代理(exec-host-01 的控制面代理)
#       → HTTP 上行 → MBP 出口(实测 MBP 有 WAN)⇒⇒ 云端 Provider 走这条路可通。
#   ⚠ 为什么是「**直连优先, 探测失败才回落**」而不是无条件走代理:
#     ① 站点直连恢复后自动改回直连 ⇒⇒ **不需要人工再动一次**(代理撤了也不影响);
#     ② 无条件走代理 ⇒⇒ 云端流量永远借道 MBP ⇒⇒ 救援通道一旦撤除, 云端路由就跟着断。
#   ⚠ 每次启动都重新判定 ⇒⇒ 直连恢复后重拉网关即自动切回, 无残留状态。
#   ⚠ NO_PROXY 必须覆盖**本机直连的路由目标**(同站点 LAN 与 tailnet):
#     否则 mini-chat / ocr / ollama / fast / mid 这些**本地**上游会被塞进代理
#     ⇒⇒ 代理只放行云端 Provider ⇒⇒ 它们一律 403 ⇒⇒ 本地路由反而被弄坏。
RESCUE_PROXY_URL="${RESCUE_PROXY_URL:-http://192.168.77.10:17890}"
CLOUD_PROBE_URL="${CLOUD_PROBE_URL:-https://integrate.api.nvidia.com/v1/models}"
# ⚠ NO_PROXY 用**精确主机/地址**, 不用 CIDR —— 客户端库(httpx/requests)对 CIDR 写法
#   的支持不一致 ⇒⇒ 写 CIDR 等于「以为绕过了、其实没绕过」⇒⇒ 必须逐个列全。
GATEWAY_NO_PROXY="localhost,127.0.0.1,192.168.77.203,100.93.88.38,100.64.43.36,.ts.net"

if curl -s -m 6 -o /dev/null "$CLOUD_PROBE_URL" 2>/dev/null; then
  echo "[run-gateway] 云端直连可用 ⇒⇒ 不启用救援代理"
else
  HTTP_PROXY="$RESCUE_PROXY_URL"
  HTTPS_PROXY="$RESCUE_PROXY_URL"
  http_proxy="$RESCUE_PROXY_URL"
  https_proxy="$RESCUE_PROXY_URL"
  NO_PROXY="$GATEWAY_NO_PROXY"
  no_proxy="$GATEWAY_NO_PROXY"
  export HTTP_PROXY HTTPS_PROXY http_proxy https_proxy NO_PROXY no_proxy
  echo "[run-gateway] 云端直连不可用 ⇒⇒ 回落救援代理 $RESCUE_PROXY_URL (NO_PROXY=$GATEWAY_NO_PROXY)"
fi

exec "$GW_BIN" --config "$GW_CFG" --host 127.0.0.1 --port 4000
