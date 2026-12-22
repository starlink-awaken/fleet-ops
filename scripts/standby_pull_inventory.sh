#!/bin/bash
# standby_pull_inventory.sh
#
# 让 unit-mac-04 上的**备用实例**（网关 upstream 的 backup 后端）与主中枢**数据同源**。
#
# 为什么需要它（2026-12-22 20:3x 真机实测）：
#   备用实例读的是本机 ~/.local/state/fleet-ops/ 下的采集产物。
#   实测：service-inventory.json 停在 12-13 19:44、state.json 停在 12-10 16:50
#   ⇒ 切换时网关能拿到 200，但内容是**陈旧快照**（假绿：切过去了，数据是旧的）。
#
# 为什么走「备用机主动拉」（而不是中枢推、也不是补 ACL）：
#   ① ACL 现状（实测 nc + ssh）：
#      中枢(tag:ops) → mac-04(tag:hub)：22/18634/18636/18637/9000 **全 CLOSED**
#      mac-04(tag:hub) → 中枢(tag:ops)：tcp:22 **OPEN**（ssh 可登）
#      ⇒ 「拉」是**唯一零 ACL 变更**就能通的方向。
#   ② 凭据：2026-12-12 已把独立采集公钥分发到中枢 authorized_keys
#      （第 9 行 standby-collector@unit-mac-04），mac-04 侧持私钥 id_ed25519_standby。
#      **不新增密钥、不新增分发、不改 ACL**。
#      ⚠ ssh 默认只试 id_rsa/id_ecdsa/id_ed25519 ⇒ 非标准文件名必须显式 -i + IdentitiesOnly=yes，
#         否则表现为 "Permission denied (publickey)"（本轮实测踩过）。
#   ③ 中枢自己也没有私钥（~/.ssh 只有 authorized_keys/known_hosts）⇒「中枢推」本来也不通。
#
# 拉哪些文件（且**只**拉这些）：
#   service-inventory.json  服务清单（services-api 的数据源）
#   state.json              设备状态（ops-console 的数据源）
#   task-inventory.json     任务清单
#   ⚠ 不拉 access-counts.json / alerts.json / maintenance.json：
#     这三个在备用机上是**本地写**的（访问计数/告警/维护态），被覆盖会丢本地事实。
#
# 语义与安全：
#   · 远端**只读**（stat/cat），远端零写入；
#   · 远端不比本地新 ⇒ 跳过（不写盘、不打断）；
#   · 先落同目录临时文件 → 校验 JSON 可解析 → 才 mv 覆盖（原子替换，坏文件不污染现网）；
#   · 保留远端 mtime（覆盖后本地 mtime = 远端 mtime，下一轮才不会重复判定）；
#   · 中枢不可达 / SSH 失败 ⇒ 记一行日志后 exit 0（备用机不能因上游故障自己报警）；
#   · 凭据只以路径形式出现在 argv（-i），私钥内容不落盘、不进日志。
#
# 用法：
#   bash scripts/standby_pull_inventory.sh             # 拉一次
#   bash scripts/standby_pull_inventory.sh --dry-run   # 只报告，不改文件
#   PRIMARY_HOST=100.111.221.105 KEY=~/.ssh/id_ed25519_standby bash scripts/standby_pull_inventory.sh
#
# 环境变量（都有合理默认值）：
#   PRIMARY_HOST / PRIMARY_USER / KEY / STATE_DIR / REMOTE_DIR / LOG_DIR / FILES

set -uo pipefail

PRIMARY_HOST="${PRIMARY_HOST:-100.111.221.105}"
PRIMARY_USER="${PRIMARY_USER:-ops}"
KEY="${KEY:-$HOME/.ssh/id_ed25519_standby}"
STATE_DIR="${STATE_DIR:-$HOME/.local/state/fleet-ops}"
REMOTE_DIR="${REMOTE_DIR:-.local/state/fleet-ops}"
LOG_DIR="${LOG_DIR:-$STATE_DIR/standby-pull}"
LOG="$LOG_DIR/pull.log"
FILES="${FILES:-service-inventory.json state.json task-inventory.json}"

DRY_RUN=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) sed -n '2,45p' "$0"; exit 0 ;;
  esac
done

mkdir -p "$LOG_DIR" 2>/dev/null || true

log() {
  echo "[$(date -u +%FT%TZ)] $*" >> "$LOG" 2>/dev/null || true
}

# 本地 mtime（macOS 与 Linux 取法不同，先探测一次）
if stat -f %m /dev/null >/dev/null 2>&1; then
  mtime_of() { stat -f %m "$1" 2>/dev/null || echo ""; }
else
  mtime_of() { stat -c %Y "$1" 2>/dev/null || echo ""; }
fi

if [ ! -f "$KEY" ]; then
  log "[skip] 没有私钥 ${KEY}（备用机没有采集凭据 ⇒ 保持最后已知快照）"
  exit 0
fi

SSH_OPTS=(-n -i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes
          -o ConnectTimeout=12 -o StrictHostKeyChecking=accept-new)

ok=0; skipped=0; failed=0

for f in $FILES; do
  # 同目录临时文件 ⇒ 最后的 mv 是**同文件系统原子替换**
  tmp="$STATE_DIR/.pull-tmp-$f"
  err="$LOG_DIR/.pull-err-$f"
  rm -f "$tmp" "$err" 2>/dev/null || true
  mkdir -p "$STATE_DIR" 2>/dev/null || true

  # 远端：stat 的输出走 stderr，内容走 stdout ⇒ 一次连接拿到 mtime + 内容
  if ! ssh "${SSH_OPTS[@]}" "$PRIMARY_USER@$PRIMARY_HOST" \
        "stat -c %Y '$REMOTE_DIR/$f' >&2 2>/dev/null; cat '$REMOTE_DIR/$f'" \
        2>"$err" >"$tmp"; then
    log "[skip] ${f}：SSH 失败（$(head -1 "$err" 2>/dev/null | tr -d '\r')）"
    rm -f "$tmp" "$err" 2>/dev/null || true
    skipped=$((skipped+1))
    continue
  fi

  rm_t="$(grep -E '^[0-9]+$' "$err" 2>/dev/null | tail -1)"
  rm -f "$err" 2>/dev/null || true

  if [ ! -s "$tmp" ]; then
    log "[skip] ${f}：远端为空（文件不存在或读不到）"
    rm -f "$tmp" 2>/dev/null || true
    skipped=$((skipped+1))
    continue
  fi

  lm_t="$(mtime_of "$STATE_DIR/$f")"
  if [ -n "$rm_t" ] && [ -n "$lm_t" ] && [ "$rm_t" -le "$lm_t" ]; then
    log "[skip] ${f}：远端不比本地新（remote=$rm_t local=${lm_t}）"
    rm -f "$tmp" 2>/dev/null || true
    skipped=$((skipped+1))
    continue
  fi

  if ! python3 -c 'import json,sys; json.load(open(sys.argv[1], encoding="utf-8"))' "$tmp" >/dev/null 2>&1; then
    log "[FAIL] ${f}：远端副本 JSON 解析失败 ⇒ 保留本地旧文件（不污染现网）"
    rm -f "$tmp" 2>/dev/null || true
    failed=$((failed+1))
    continue
  fi

  size="$(wc -c < "$tmp" | tr -d ' ')"
  if [ "$DRY_RUN" = "1" ]; then
    log "[dry-run] ${f}：将用远端副本替换本地（size=$size remote_mtime=${rm_t:-?}）"
    rm -f "$tmp" 2>/dev/null || true
    ok=$((ok+1))
    continue
  fi

  if mv "$tmp" "$STATE_DIR/$f" 2>/dev/null; then
    chmod 0644 "$STATE_DIR/$f" 2>/dev/null || true
    # 保留远端 mtime ⇒ 下一轮判定「远端不比本地新」不会重复写盘
    if [ -n "$rm_t" ]; then
      _t="$(date -r "$rm_t" +%Y%m%d%H%M.%S 2>/dev/null || date -d "@$rm_t" +%Y%m%d%H%M.%S 2>/dev/null)"
      [ -n "$_t" ] && touch -m -t "$_t" "$STATE_DIR/$f" 2>/dev/null || true
    fi
    log "[ok] ${f}：已更新（size=$size remote_mtime=${rm_t:-?}）"
    ok=$((ok+1))
  else
    log "[FAIL] ${f}：替换失败（mv 出错）"
    rm -f "$tmp" 2>/dev/null || true
    failed=$((failed+1))
  fi
done

log "小结：更新 $ok / 跳过 $skipped / 失败 $failed"

# 日志滚动（保持安静，不刷屏）
if [ -f "$LOG" ]; then
  _l="$(wc -l < "$LOG" | tr -d ' ')"
  if [ "$_l" -gt 500 ]; then
    tail -n 250 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
  fi
fi

exit 0
