#!/bin/sh
# fleet-ops 清单同步（cron 驱动）：把 MBP 上的权威 inventory 与生成工件同步到中枢节点。
#
# 背景（2026-12-09 实测）：unit-mac-03 是采集中枢，HawkUI 启动时加载 inventory/hosts.toml。
# 清单在 MBP 上编辑后未同步到中枢，导致新接入的云 VPS 在拓扑视图里显示为 unmanaged
# （实测 cloud-vps-01/02/03 均未识别）。本脚本周期同步，消除配置漂移。
#
# 安全：
#   - 只同步 inventory/hosts.toml 与 generated/（清单及其派生工件），不动代码与配置。
#   - 若中枢侧这两个路径存在未提交改动，静默跳过并在日志说明（不覆盖他人工作）。
#   - MBP 不可达时静默退出。
#   - ⚠ 同步前先过**清单同步门禁**（tools/inventory_sync_preflight.py）⇒ ⇒ 候选清单
#     与本机采集器不合约 ⇒ ⇒ 拒绝同步（台账 §0.36 事故 / §0.42 §七 / §0.47）。

set -u

SRC_HOST="${FLEET_SRC_HOST:-mbp}"
SRC_REPO="${FLEET_SRC_REPO:-/Users/xiamingxing/Project/fleet-ops}"
DST_REPO="${FLEET_REPO:-$HOME/Project/fleet-ops}"
STATE="${FLEET_OPS_STATE:-$HOME/.local/state/fleet-ops}"
LOG_DIR="$STATE/inventory-sync"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/sync.log"

stamp() { date -u +%FT%TZ; }

# 源与目标路径在两台机器上恰好相同(都叫 ~/Project/fleet-ops), 不能靠路径比较判断。
# 改用主机名: 若本机就是源主机, 无需同步。
_me=$(hostname -s 2>/dev/null || hostname)
if [ "$_me" = "$SRC_HOST" ]; then exit 0; fi

if ! ssh -o BatchMode=yes -o ConnectTimeout=6 "$SRC_HOST" 'true' 2>/dev/null; then
  echo "$(stamp) [skip] $SRC_HOST 不可达" >> "$LOG"
  exit 0
fi

# ── 取候选清单(源机上**待同步的那一份**)────────────────────────────────────────
# ⚠ 这份文件一取两用: ① 门禁要判它配不配本机采集器 ② hash 守卫要拿它跟中枢比对
#   ⇒ ⇒ 只 ssh 一次, 不多耗源机。
CANDIDATE="$LOG_DIR/.candidate-hosts.toml"
if ! ssh -o BatchMode=yes -o ConnectTimeout=6 "$SRC_HOST" "cat '$SRC_REPO/inventory/hosts.toml'" > "$CANDIDATE" 2>>"$LOG"; then
  echo "$(stamp) [BLOCK] 取不到候选清单($SRC_HOST:$SRC_REPO/inventory/hosts.toml) ⇒ ⇒ 门禁不可判 ⇒ ⇒ 拒绝同步" >> "$LOG"
  exit 1
fi

# 防止覆盖他人工作：中枢侧文件被**本地改过**时不同步(不覆盖他人工作)。
# ⚠⚠⚥ 闩锁自愈(2026-12-10, 台账 §0.48): 原实现拿中枢当前 hash 与**上次同步记录的** hash
#   比 ⇒ ⇒ 两者一旦不同就**永远**跳过 ⇒ ⇒ 而中枢的清单是**跟着 git pull 一起变**的
#   ⇒ ⇒ 任何一次包含清单变更的部署都会**永久**闩死同步 ⇒ ⇒ 同步脚本从此静默失效。
#   实测(§0.48): 2026-12-10 13:40 起连续 [skip], 而中枢与源端清单其实**逐字节相同**
#   (md5 都是 5a89983e…)⇒ ⇒ 门禁因此根本够不着 ⇒ ⇒ §0.36 的旁路随时可能复活。
# ⇒ ⇒ 改成三方比对:
#   ① 中枢 == 源端当前 ⇒ ⇒ 已经一致(只是上次没记上)⇒ ⇒ 记下 hash, 闩锁解除, 继续。
#   ② 中枢 == 上次同步记录 ⇒ ⇒ 没被人动过 ⇒ ⇒ 正常同步。
#   ③ 都不等 ⇒ ⇒ 可能是本地手改 ⇒ ⇒ 用 git 判: 本地这份内容若是**仓里提交过的版本**
#      ⇒ ⇒ 它只是「源端的旧版本」⇒ ⇒ 可安全覆盖; 否则 ⇒ ⇒ 是真·本地手改 ⇒ ⇒ 保护它。
LAST_HASH_FILE="$LOG_DIR/.last_synced_hash"
current_hash() {
  md5 -q "$1" 2>/dev/null || md5sum "$1" 2>/dev/null | awk '{print $1}'
}
_cur=$(current_hash "$DST_REPO/inventory/hosts.toml")
_last=$(cat "$LAST_HASH_FILE" 2>/dev/null || echo "")
_src=$(current_hash "$CANDIDATE")
if [ -n "$_cur" ] && [ -n "$_last" ] && [ "$_cur" != "$_last" ] && [ "$_cur" != "$_src" ]; then
  _blob=$(git -C "$DST_REPO" hash-object "$DST_REPO/inventory/hosts.toml" 2>/dev/null)
  if [ -z "$_blob" ] || ! git -C "$DST_REPO" cat-file -e "$_blob" 2>/dev/null; then
    echo "$(stamp) [skip] 中枢 hosts.toml 已被本地修改(hash 变化且不是仓里提交过的版本), 不同步以免覆盖" >> "$LOG"
    exit 0
  fi
  echo "$(stamp) [ok] 中枢 hosts.toml 是仓里提交过的旧版本(非本地手改), 可安全同步" >> "$LOG"
fi
if [ -n "$_cur" ] && [ "$_cur" = "$_src" ]; then
  printf '%s' "$_cur" > "$LAST_HASH_FILE"
  echo "$(stamp) [ok] 中枢清单已等于源端当前内容(闩锁自愈, 记 hash=$_cur)" >> "$LOG"
fi

# ── 门禁(台账 §0.42 §七 / §0.47): 「清单先行、代码未到」不许同步 ─────────────────
# 事故(§0.36): 清单同步把云区 VPS 的 reach 改成 tailnet ⇒ ⇒ 中枢采集器的固定观察者
#   路径**直接拒收**它们 ⇒ ⇒ 7 台同时 noaccess ⇒ ⇒ 域级键却喊「网段断电/出口故障」
#   ⇒ ⇒ 喊错方向 ⇒ ⇒ 现场靠人盯 up 计数才发现 ⇒ ⇒ 而这条同步路径**不经过 git/CI**。
# ⇒ ⇒ 所以同步前先判: 这份**待同步的**候选清单配**本机现有的**采集器行不行
#   ⇒ ⇒ 不行就**拒绝同步**(而不是同步完再在采集侧报一堆假故障)。
# ⚠ --collector 必须指向**本机(目标机)那一份** collect.py ⇒ ⇒ 因为要判的是
#   「这份清单配目标机**现有**的采集器行不行」⇒ ⇒ 目标机版本落后 ⇒ ⇒ 才判得出不合约。
# ⚠ fail-closed: 门禁工具不在 / 解释器没有 tomllib / 候选清单取不到 ⇒ ⇒ 一律拒绝
#   ⇒ ⇒ 「读不到 ≠ 没有」⇒ ⇒ 宁可清单暂时不更新, 也不把不合约的清单推上生产。
PREFLIGHT="$DST_REPO/tools/inventory_sync_preflight.py"
COLLECTOR="$DST_REPO/tools/collect.py"

if [ ! -f "$PREFLIGHT" ]; then
  echo "$(stamp) [BLOCK] preflight 工具不在本机($PREFLIGHT) ⇒ ⇒ 门禁不可用 ⇒ ⇒ 拒绝同步" >> "$LOG"
  exit 1
fi

# 解释器必须带 tomllib(Python ≥ 3.11)⇒ ⇒ cron 的最小 PATH 里 /usr/bin/python3 是
#   macOS 自带的 3.9 ⇒ ⇒ 会直接 ModuleNotFoundError ⇒ ⇒ 门禁会误判成「不可用」⇒ ⇒ 必须探。
PY=""
for _cand in "${FLEET_PYTHON:-}" /opt/homebrew/bin/python3 /opt/homebrew/bin/python3.13 \
             /opt/homebrew/bin/python3.12 /usr/local/bin/python3 python3; do
  [ -n "$_cand" ] || continue
  command -v "$_cand" >/dev/null 2>&1 || continue
  if "$_cand" -c 'import tomllib' >/dev/null 2>&1; then PY="$_cand"; break; fi
done
if [ -z "$PY" ]; then
  echo "$(stamp) [BLOCK] 找不到带 tomllib 的 python3(≥3.11)⇒ ⇒ 门禁不可用 ⇒ ⇒ 拒绝同步" >> "$LOG"
  exit 1
fi

# 候选清单已在上面取到本地 ⇒ ⇒ 门禁判的就是**待同步的那一份**。
"$PY" -B "$PREFLIGHT" --inventory "$CANDIDATE" --collector "$COLLECTOR" >>"$LOG" 2>&1
_rc=$?
if [ "$_rc" -ne 0 ]; then
  case "$_rc" in
    1) _why="阻断: 候选清单与本机采集器不合约 ⇒ ⇒ 同步过去必然采不到" ;;
    2) _why="不可判: 判据读不到 ⇒ ⇒ 交人工判断" ;;
    *) _why="退出码 $_rc" ;;
  esac
  echo "$(stamp) [BLOCK] preflight $_why ⇒ ⇒ 拒绝同步" >> "$LOG"
  exit 1
fi
echo "$(stamp) [ok] preflight 放行 ⇒ ⇒ 继续同步" >> "$LOG"

fail=0
rsync -az "$SRC_HOST:$SRC_REPO/inventory/hosts.toml" "$DST_REPO/inventory/hosts.toml" 2>>"$LOG" || fail=1
rsync -az --delete --exclude '.DS_Store' "$SRC_HOST:$SRC_REPO/generated/" "$DST_REPO/generated/" 2>>"$LOG" || fail=1

if [ "$fail" -eq 0 ]; then
  _h=$(current_hash "$DST_REPO/inventory/hosts.toml")
  if [ "$_h" != "$_last" ]; then
    echo "$(stamp) [ok] 清单已同步 hash=${_h}" >> "$LOG"
    printf '%s' "$_h" > "$LAST_HASH_FILE"
  fi
else
  echo "$(stamp) [FAIL] 清单同步失败" >> "$LOG"
fi

# 日志滚动
if [ -f "$LOG" ]; then
  _lines=$(wc -l < "$LOG" 2>/dev/null || echo 0)
  if [ "$_lines" -gt 500 ]; then
    tail -n 250 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
  fi
fi

exit 0
