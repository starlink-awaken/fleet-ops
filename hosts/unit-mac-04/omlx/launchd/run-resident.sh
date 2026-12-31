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
# 拉起也要过内存预算(2026-12-06 加): 常驻守护本身就是一条加载路径, 必须和
#   :9000 代理用同一把尺子(bin/omlx_loadplan.py), 否则守卫只防住了一半。
#
# 本脚本由 sshd 以 forced command 调起(见 ~/.ssh/authorized_keys 的 omlx-localhost-* 条目),
#           因为 launchd 派生的进程读不了外接盘(macOS TCC「可移除卷」限制)。
OMLX_ROOT="${OMLX_ROOT:-/Volumes/Model/omlx}"
CLI="$OMLX_ROOT/bin/omlx"
SHIM="$OMLX_ROOT/bin/omlx-python-shim.sh"
LOCK_DIR="${OMLX_LOCK_DIR:-$HOME/.local/share/omlx/run-resident.lock.d}"
# ⚠ CLI 必须经 shim 显式执行, 不能直接当脚本跑:
#   bin/omlx 的 shebang 指向 omlx-cluster-python, 而后者自己也是脚本 ⇒ 嵌套 shebang
#   ⇒ macOS 的 execve 直接 ENOEXEC(shell 会兜底改用 sh, 于是"看起来跑了"其实跑的是垃圾,
#      退出码非 0 ⇒ 表现为"模型不在位, 一直重复拉起")。
CLI_RUN="$SHIM $CLI"
INTERVAL="${OMLX_RESIDENT_INTERVAL:-60}"
RUN_DIR="${OMLX_RUN_DIR:-$OMLX_ROOT/run}"
# ⚠ 解释器必须用 oMLX.app 自带的 —— /usr/bin/python3 在 unit-mac-04 上是
#   xcode-select 存根(会弹 xcode-select 提示并失败)。
PY="/Applications/oMLX.app/Contents/MacOS/omlx-cluster-python"
LOADPLAN="$OMLX_ROOT/bin/omlx_loadplan.py"

# ⚠ 加载预算(GB) —— **唯一真源是 bin/omlx_loadplan.py 的 DEFAULT_BUDGET_GB**。
#   ⚠⚠ 2026-12-10 订正: 原来这里**写死 72** ⇒⇒ 与模块默认值成了**两份** ⇒⇒
#     改了模块这边不跟着改 ⇒⇒ 口径分叉(与「CRON_BACKED_SCRIPTS 硬编码」同族的病)。
#     2026-12-10 重标定后默认是 42 ⇒⇒ 这里再写死 72 就会**悄悄用回旧值**。
#   ⇒ ⇒ 默认**不给** --budget-gb ⇒⇒ 让 CLI 用自己的默认值 ⇒⇒ 全程只有一份。
#   ⇒ ⇒ 只有显式设了 OMLX_LOAD_BUDGET_GB 才覆盖(应急口子, 不用时别设)。
#   ⚠ 用 shim 跑(与下面 CLI 一致)⇒⇒ 解释器/环境与真正加载模型的那支完全相同。
LOAD_BUDGET_GB="$("$SHIM" -c "import sys; sys.path.insert(0, '$OMLX_ROOT/bin'); import omlx_loadplan; print(omlx_loadplan.DEFAULT_BUDGET_GB)" 2>/dev/null)"
if [ -z "$LOAD_BUDGET_GB" ]; then
  # ⚠ 读不到默认值 ⇒ ⇒ **不猜**(宁可让 CLI 自己报错, 也不塞一个错的数进去)
  LOAD_BUDGET_GB="(默认读取失败)"
  BUDGET_ARGS=""
elif [ -n "${OMLX_LOAD_BUDGET_GB:-}" ]; then
  LOAD_BUDGET_GB="$OMLX_LOAD_BUDGET_GB"
  BUDGET_ARGS="--budget-gb $OMLX_LOAD_BUDGET_GB"
else
  BUDGET_ARGS=""
fi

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

echo "[run-resident] 守护启动: 常驻=[$RESIDENT] 槽位=[$SLOTS] 空闲回收=${TTL}s 加载预算=${LOAD_BUDGET_GB}GB"

now() { date +%s; }

# ---------- 单实例守卫 ----------
# ⚠ 为什么需要(2026-12-06 实测): launchd 的 bootout 只杀掉作业的 ssh 客户端,
#   而这个脚本是 sshd 以 forced command 派生的 ⇒ 客户端一死, 本进程被 re-parent 到
#   pid 1 并**继续跑**(实测: 连续部署两次 ⇒ 两份常驻守护同时在跑, 重复拉起/重复回收)。
#   两道闸:
#     ① 孤儿自检 —— 父进程变成 1 ⇒ 已无归属 ⇒ 退出;
#     ② 单实例锁 —— mkdir 原子取锁; 锁在且 pid 活着 ⇒ 已有实例 ⇒ 本次退出。
#
# ⚠⚠⚥ 退出码的约定(2026-12-10 实测事故, 台账 §0.58):
#   作业的 KeepAlive 是 **KeepAlive{SuccessfulExit=false}** ⇒⇒
#   **退出码 0 = 「正常结束」⇒⇒ launchd 从此不再拉起它**;
#   退出码非 0 ⇒⇒ launchd 会按 ThrottleInterval 退避后继续拉。
#   ⇒⇒ 因此凡是「**我不是那个在跑的守护**」的分支, 一律退**非 0**:
#     退 0 等于**骗 launchd 说「没事」**, 而守护其实已经没了 ⇒⇒ 作业**永久变暗**。
#   ⇒⇒ 实测踩过的坑(2026-12-10 18:0x): 重启守护时新实例撞上还没退场的旧实例
#     ⇒⇒ 旧分支退 0 ⇒⇒ launchd 认定「正常结束」⇒⇒ **不再拉**;
#     旧实例随后自己退场 ⇒⇒ 结果**没有任何守护在跑**, 只能靠人工 kickstart 救回。
#   ⇒⇒ 唯一保留退 0 的是「卷没挂载」—— 那是**刻意**等 WatchPaths 再触发的正常退出。
orphan_check() {
  ppid="$(ps -o ppid= -p $$ 2>/dev/null | tr -d ' ')"
  if [ "$ppid" = "1" ]; then
    # ⚠ 退**非 0**: 消息本来就写着「让 launchd 重拉」⇒⇒ 退 0 才是自相矛盾。
    echo "[run-resident] 已是孤儿(父进程=1, ssh 会话已断) —— 退出, 让 launchd 重拉"
    exit 1
  fi
}

acquire_single_instance() {
  mkdir -p "$(dirname "$LOCK_DIR")"
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    echo $$ > "$LOCK_DIR/pid"
    return 0
  fi
  old="$(cat "$LOCK_DIR/pid" 2>/dev/null | tr -d '[:space:]')"
  if [ -n "$old" ] && kill -0 "$old" 2>/dev/null; then
    # ⚠ 退**非 0**(见上): 锁被别人占着 ⇒⇒ **我**没在跑 ⇒⇒ 不能报成功。
    #   launchd 会退避后再拉 ⇒⇒ 等占锁的那个退场(它的 EXIT trap 会清锁)⇒⇒ 自愈。
    echo "[run-resident] 已有实例在跑 (pid=$old) —— 本次退出(单实例守卫, 退非 0 让 launchd 继续拉)"
    exit 1
  fi
  # 陈旧锁(前一个实例被杀、锁没清) ⇒ 清掉重取
  rm -f "$LOCK_DIR/pid" 2>/dev/null || true
  rmdir "$LOCK_DIR" 2>/dev/null || true
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    echo $$ > "$LOCK_DIR/pid"
    return 0
  fi
  echo "[run-resident] 取锁失败($LOCK_DIR) —— 本次退出(退非 0 让 launchd 继续拉)"
  exit 1
}

orphan_check
acquire_single_instance
trap 'rm -f "$LOCK_DIR/pid" 2>/dev/null; rmdir "$LOCK_DIR" 2>/dev/null' EXIT INT TERM

# 加载预算判定(与 :9000 代理同源) —— 0 = 放行, 非 0 = 拒绝(理由在 stdout)
# ⚠ 为什么常驻守护也要问预算: 它同样会 `omlx serve` 拉起模型。
#   只让代理过守卫 = 留了一扇没锁的门 ⇒ 2026-12-05 内核 panic 的根因形态
#   (多路并发加载把 128 GB 打死)就会从这条路径复现。
#   口径 = {端口在听} ∪ {正在加载(有 pid 文件)} ⇒ 加载期也占预算,
#   这样"守护在拉 coding、代理同时放行 coding-fast"不会双双通过。
# ⚠ SC2086 是故意的: BUDGET_ARGS 要展开成两个参数(--budget-gb 与它的值),
#   默认是空串 ⇒ 等于不传这个参数 ⇒ CLI 用自己的默认值(唯一真源)。
#   注意: 注释必须放在命令上方, 不能插在反斜杠续行之间(否则后续参数会被当成独立命令执行)。
load_check() {
  # shellcheck disable=SC2086
  "$PY" "$LOADPLAN" --models "$OMLX_ROOT/conf/models.json" $BUDGET_ARGS --key "$1" 2>&1
}

while : ; do
  orphan_check        # 每一轮都查: 部署重装时旧实例要自己退场
  # ① 保活常驻集
  for key in $RESIDENT; do
    # ⚠ omlx health 的退出码现在是有意义的(0=健康): 原来恒返回 0 ⇒ 这个分支
    #   永远判成健康 ⇒ 常驻模型从来没被拉起来, 而日志里看不出异常。
    if $CLI_RUN health "$key" >/dev/null 2>&1; then
      continue
    fi
    reason="$(load_check "$key")"; rc=$?
    if [ "$rc" != 0 ]; then
      echo "[run-resident] $(date '+%F %T') $key 不拉起: $reason"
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
