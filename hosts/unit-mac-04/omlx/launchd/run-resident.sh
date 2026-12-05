#!/bin/sh
# 常驻模型守护 —— 让"主力模型"在开机后就位, 避免第一个请求替它付加载代价。
#
# 为什么需要: 模型冷启动要 60-90 秒(MLX 加载权重)。若首次请求才拉起,
#   这个延迟会顶穿网关的 request_timeout(实测: 首请求被网关先放弃, 客户端收到空响应)。
#   ⇒ 开机就常驻, 首请求直接命中。
#
# 常驻哪些: 读 models.json 的 autopilot.resident(仓库真源在 hosts/unit-mac-04/omlx/conf/models.json)。
#   当前取 ["coding", "reasoning"] —— 约 32 GB(128 GB 机器的 1/4);
#   其余槽位(vision / embedding / mythos …)保持按需拉起, 不常驻占内存。
#
# 本脚本由 sshd 以 forced command 调起(见 ~/.ssh/authorized_keys 的 omlx-localhost-* 条目),
#           因为 launchd 派生的进程读不了外接卷(macOS TCC「可移除卷」限制)。
OMLX_ROOT="${OMLX_ROOT:-/Volumes/Model/omlx}"
CLI="$OMLX_ROOT/bin/omlx"
INTERVAL="${OMLX_RESIDENT_INTERVAL:-60}"

if [ ! -d "$OMLX_ROOT" ]; then
  echo "[run-resident] $OMLX_ROOT 未挂载, 静默退出"
  exit 0
fi

# 常驻清单: 优先取 models.json 的 autopilot.resident
RESIDENT="$(/usr/bin/python3 - <<'PY' 2>/dev/null || true
import json
try:
    d = json.load(open("/Volumes/Model/omlx/conf/models.json"))
    print(" ".join(d.get("autopilot", {}).get("resident", [])))
except Exception:
    pass
PY
)"
[ -z "$RESIDENT" ] && RESIDENT="coding"

echo "[run-resident] 常驻守护启动, 清单: $RESIDENT (每 ${INTERVAL}s 巡检一次)"

while : ; do
  for key in $RESIDENT; do
    if "$CLI" health "$key" >/dev/null 2>&1; then
      continue
    fi
    echo "[run-resident] $(date '+%F %T') $key 不在位, 拉起"
    "$CLI" serve "$key" >/dev/null 2>&1
  done
  sleep "$INTERVAL"
done
