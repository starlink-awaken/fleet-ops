#!/bin/sh
# 常驻模型守护 —— 让"主力模型"在开机后就位, 并把"按需拉起但没人用"的后端回收掉。
#
# 为什么需要:
#   ① 模型冷启动要 60-90 秒(MLX 加载权重)。若首次请求才拉起, 这个延迟会顶穿网关的
#      request_timeout(实测首请求被网关先放弃) ⇒ 开机就常驻, 首请求直接命中。
#   ② 反过来, 128 GB 的机器同时常驻 7 个模型会把内存压到 66 GB 压缩态(实测)
#      ⇒ 按需拉起的后端必须能自己下去。这就是 models.json 的 autopilot.idle_ttl_sec。
#
# 常驻哪些: 读 models.json 的 autopilot.resident(仓库真源在 hosts/unit-mac-04/omlx/conf/models.json)。
#   当前取 ["coding", "reasoning"] —— 约 32 GB(128 GB 机器的 1/4);
#   其余槽位(vision / embedding / mythos …)按需拉起, 超过 idle_ttl 没人碰就卸掉。
#
# 空闲判据: :9000 代理每次转发都会往 run_dir/last-<key>.ts 写当前时间戳(见 omlx-autostart 的 touch());
#   这里比对时间戳 —— 超过 idle_ttl_sec 没人碰, 且不在常驻集里 ⇒ omlx stop <key>。
#   下次有人请求时, 代理会再把它拉起来。
#
# 本脚本由 sshd 以 forced command 调起(见 ~/.ssh/authorized_keys 的 omlx-localhost-* 条目),
#           因为 launchd 派生的进程读不了外接盘(macOS TCC「可移除卷」限制)。
OMLX_ROOT="${OMLX_ROOT:-/Volumes/Model/omlx}"
CLI="$OMLX_ROOT/bin/omlx"
SHIM="$OMLX_ROOT/bin/omlx-python-shim.sh"
# ⚠ CLI 必须经 shim 显式执行, 不能直接当脚本跑:
#   bin/omlx 的 shebang 指向 omlx-cluster-python, 而后者自己也是脚本 ⇒ 嵌套 shebang
#   ⇒ macOS 的 execve 直接 ENOEXEC(shell 会兜底改用 sh, 于是"看起来跑了"其实跑的是垃圾,
#      退出码非 0 ⇒ 表现为"模型不在位, 一直重复拉起")。
CLI_RUN="$SHIM $CLI"
INTERVAL="${OMLX_RESIDENT_INTERVAL:-60}"
RUN_DIR="${OMLX_RUN_DIR:-$OMLX_ROOT/run}"

if [ ! -d "$OMLX_ROOT" ]; then
  echo "[run-resident] $OMLX_ROOT 未挂载, 静默退出"
  exit 0
fi

read_cfg() {
  # ⚠ 不能用 /usr/bin/python3 —— unit-mac-04 上那是 xcode-select 存根(会弹 xcode-select 提示并失败)
  # ⇒ 用 oMLX.app 自带的解释器(它是 /bin/sh 脚本, 一级 shebang, exec 可靠)。
  /Applications/oMLX.app/Contents/MacOS/omlx-cluster-python - "$1" <<'PY' 2>/dev/null
import json, sys
try:
    d = json.load(open("/Volumes/Model/omlx/conf/models.json"))
except Exception:
    sys.exit(0)
want = sys.argv[1]
if want == "resident":
    print(" ".join(d.get("autopilot", {}).get("resident", [])))
elif want == "slots":
    print(" ".join(d.get("models", {}).keys()))
elif want == "ttl":
    print(d.get("autopilot", {}).get("idle_ttl_sec", 900))
PY
}

RESIDENT="$(read_cfg resident)"
SLOTS="$(read_cfg slots)"
TTL="$(read_cfg ttl)"
[ -z "$RESIDENT" ] && RESIDENT="coding"
[ -z "$SLOTS" ] && SLOTS="coding reasoning embedding"
[ -z "$TTL" ] && TTL=900

echo "[run-resident] 守护启动: 常驻=[$RESIDENT] 槽位=[$SLOTS] 空闲回收=${TTL}s"

now() { date +%s; }

while : ; do
  # ① 保活常驻集
  for key in $RESIDENT; do
    if $CLI_RUN health "$key" >/dev/null 2>&1; then
      continue
    fi
    echo "[run-resident] $(date '+%F %T') $key 不在位, 拉起"
    $CLI_RUN serve "$key" >/dev/null 2>&1
  done

  # ② 回收非常驻且长时间没人碰的槽位
  for key in $SLOTS; do
    case " $RESIDENT " in *" $key "*) continue ;; esac
    f="$RUN_DIR/last-$key.ts"
    [ -f "$f" ] || continue          # 从没被用过 ⇒ 不管
    last="$(cat "$f" 2>/dev/null || echo 0)"
    [ "$last" -gt 0 ] 2>/dev/null || continue
    age=$(( $(now) - last ))
    [ "$age" -gt "$TTL" ] || continue
    if $CLI_RUN health "$key" >/dev/null 2>&1; then
      echo "[run-resident] $(date '+%F %T') $key 空闲 ${age}s > ${TTL}s, 卸载"
      $CLI_RUN stop "$key" >/dev/null 2>&1
    fi
  done

  sleep "$INTERVAL"
done
