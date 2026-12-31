#!/bin/sh
# sync-fleet-repo.sh —— **节点侧仓同步器**: 把本机仓副本追到远端真源(origin/main),
#                     且**绝不覆盖任何在途改动**。
#
# 背景(2026-12-11 实测, 台账 §0.81):
#   control-01(mini-home-01)的仓副本停在 `41fedbe`(2026-12-03)⇒ ⇒ 比 origin/main **落后 343 个提交**
#   ⇒ ⇒ 它生成的 `generated/ssh_config.fleet` 里 studio-01 还指着**改址前的旧 IP**
#   (100.74.244.58)⇒ ⇒ 「Studio 配置归档备份」连续 6 天空窗(备份脚本 rsync 到一个
#   不再存在的地址 ⇒ 超时 ⇒ 没有产物 ⇒ 没有告警)。
#   ⇒ ⇒ 根因不是「忘了跑某个脚本」, 而是**这台机器的仓副本根本没有同步机制**
#   ⇒ ⇒ 手工 pull 只能解一时 ⇒ ⇒ 每一次仓里的清单/工具改动都会再次漂移。
#
# 为什么不是照抄兄弟脚本 `tools/sync-fleet-inventory.sh`:
#   那个脚本同步的是**清单 + 派生工件**(窄), 源机是 MBP 的 origin/main。
#   本脚本同步的是**整个仓**(宽): 代码、测试、清单、派生产物一起走 git。
#   ⇒ ⇒ 两者互补, 不是替代: 窄的那条负责「清单先行」的快速对齐, 宽的这条负责
#   「工具本身别落后」。**门禁口径一致**(见下), 所以窄的那条仍可留在中枢。
#
# ── 安全闸(逐条 fail-closed, 顺序不可换)────────────────────────────────────
#   G1 源必须是 **origin/main**(远端真源)⇒ ⇒ 绝不读任何人的工作区。
#      (台账 §0.70 的实测事故: 源是源机工作区 ⇒ ⇒ 把中枢清单往回拖了 49 个提交。)
#   G2 **防回退**: 本机 HEAD 必须在 origin/main 的**祖先链**上 ⇒ ⇒ 否则拒绝。
#      (origin/main 落后 ⇒ ⇒ 同步会把本机往回拖 ⇒ ⇒ 宁可不同步。)
#   G3 **在途改动保护**(本脚本的核心): 每个脏路径做**三方判定**——
#        规则1  本地内容 == origin/main 同路径 blob         ⇒ 已在上游 ⇒ 可丢
#        规则2  本地内容 == 上游**某个祖先提交**的同路径 blob ⇒ 只是旧版本复活 ⇒ 可丢
#        规则3  路径在 `generated/` 下                        ⇒ 派生产物 ⇒ 可丢(会重生成)
#        其它                                                ⇒ **真·在途** ⇒ **阻断**
#      ⇒ ⇒ 只有**机器判定可丢**的路径才会被丢弃 ⇒ ⇒ 真·在途改动**逐字节留在原地**。
#      ⇒ ⇒ 未跟踪文件: 上游没有同路径 ⇒ ⇒ 视为真·在途 ⇒ ⇒ 阻断(不删)。
#   G4 **写前备份**: 动任何东西之前先落 tar(带 sha256)+ patch + git 分支 ⇒ ⇒ 可回滚。
#   G5 **写前探依赖**: 生成器/解释器不可用 ⇒ ⇒ 写入前就拒绝 ⇒ ⇒ 绝不留下错位。
#   G6 **合并只快进**: 只 `git merge --ff-only` ⇒ ⇒ 不产生本机提交 ⇒ ⇒ 仓仍是「真源的派生」。
#   G7 **派生工件本机重生成**: 合并后由本机 `tools/inventory_gen.py --check` 复核 ⇒ ⇒
#      不一致 ⇒ ⇒ **回滚到合并前** ⇒ ⇒ 绝不留「清单新、工件旧」。
#
# ── 退出码(调用方据此判定, 别只看成功/失败)───────────────────────────────
#   0  已同步 / 无需同步 / 远端瞬时不可达(跳过, 不是失败)
#   2  BLOCKED: 有**真·在途改动** ⇒ ⇒ 已保护, 未覆盖 ⇒ ⇒ 需要人工裁决
#   3  BLOCKED: 防回退(本机 HEAD 不在 origin/main 祖先链上)
#   4  BLOCKED: 依赖不可用(不是 git 仓 / 无 origin / 远端不可达且要求严格 / 解释器缺 tomllib)
#   5  BLOCKED: 合并后自检不通过(已回滚到合并前)
#   6  FAIL:    合并或重生成失败(已回滚到合并前)
#
# 用法:
#   tools/sync-fleet-repo.sh [--repo DIR] [--dry-run] [--json]
#
#   --repo DIR   目标仓(默认取本脚本所在仓的根)
#   --dry-run    只判定不落盘(打印将要做什么)
#   --json       以 JSON 输出结果摘要(给巡检/告警面读)
#
# ⚠ 本脚本**默认只在本机仓上工作** ⇒ ⇒ 绝不去改别人的工作区。
# ⚠ 输出只打到 stdout ⇒ ⇒ 持久化交给调用方(cron/launchd 的重定向)。
set -u

REPO_DEFAULT="$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)"
REPO="${FLEET_REPO:-$REPO_DEFAULT}"
REMOTE="${FLEET_REMOTE:-origin}"
BRANCH="${FLEET_BRANCH:-main}"
DRY_RUN=0
AS_JSON=0
STATE_DIR="${FLEET_OPS_STATE:-$HOME/.local/state/fleet-ops}/repo-sync"
BACKUP_DIR="$STATE_DIR/backups"
mkdir -p "$BACKUP_DIR" 2>/dev/null || true

while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO="${2:-}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --json) AS_JSON=1; shift ;;
    -h|--help) sed -n '2,50p' "$0"; exit 0 ;;
    *) printf '未知参数: %s\n' "$1" >&2; exit 4 ;;
  esac
done

stamp() { date -u +%FT%TZ; }
say() { [ "$AS_JSON" = "1" ] || printf '%s %s\n' "$(stamp)" "$*"; }
say_json() { [ "$AS_JSON" = "1" ] && printf '%s\n' "$*"; }

# 远端不可达默认允许瞬时跳过 24h（可用 FLEET_REPO_SYNC_STALE_SEC 覆盖）；超过后升级为 BLOCKED(exit 4)。
STALE_SEC="${FLEET_REPO_SYNC_STALE_SEC:-86400}"
FETCH_OK_FILE="$STATE_DIR/last-fetch-ok.epoch"
STATE_FILE="$STATE_DIR/state.json"
TARGET_SHA=""

read_last_fetch_ok() {
  _ts=""
  if [ -f "$FETCH_OK_FILE" ]; then
    _ts=$(cat "$FETCH_OK_FILE" 2>/dev/null || echo "")
  fi
  case "$_ts" in ''|*[!0-9]*) _ts="" ;; esac
  if [ -z "$_ts" ]; then
    # 首次升级无 marker：用本地远端引用最后提交时间近似上次成功 fetch 时间，不把历史欠账清零
    _ts=$(git log -1 --format=%ct "$REMOTE/$BRANCH" 2>/dev/null || true)
    case "$_ts" in ''|*[!0-9]*) _ts=$(date +%s) ;; esac
  fi
  printf '%s' "$_ts"
}

write_state() {
  # write_state <status> <reason> [附加 JSON 字段片段，须自带前导逗号]
  _st="$1"; _why="${2:-}"; _extra="${3:-}"
  [ "${DRY_RUN:-0}" = "1" ] && return 0
  mkdir -p "$STATE_DIR" 2>/dev/null || return 0
  _why_esc=$(printf '%s' "$_why" | sed 's/\\/\\\\/g; s/"/\\"/g' | tr '\n' ' ')
  _head_sha=$(git rev-parse HEAD 2>/dev/null || echo "")
  _now=$(date +%s)
  _lfo=$(cat "$FETCH_OK_FILE" 2>/dev/null || echo "")
  case "$_lfo" in ''|*[!0-9]*) _lfo="$_now" ;; esac
  _behind=0; _ahead=0
  if [ -n "${TARGET_SHA:-}" ] && git rev-parse --verify "$REMOTE/$BRANCH" >/dev/null 2>&1; then
    _behind=$(git rev-list --count "HEAD..$REMOTE/$BRANCH" 2>/dev/null || echo 0)
    _ahead=$(git rev-list --count "$REMOTE/$BRANCH..HEAD" 2>/dev/null || echo 0)
  fi
  _tmp="$STATE_FILE.tmp.$$"
  cat > "$_tmp" <<EOF
{"ts":$_now,"iso":"$(date -u +%FT%TZ)","host":"$(hostname -s 2>/dev/null || echo unknown)","head":"$_head_sha","target":"${TARGET_SHA:-}","behind":$_behind,"ahead":$_ahead,"status":"$_st","reason":"$_why_esc","last_fetch_ok":$_lfo${_extra}}
EOF
  if ! mv -f "$_tmp" "$STATE_FILE" 2>/dev/null; then
    rm -f "$_tmp" 2>/dev/null || true
  fi
  return 0
}

blocked() {
  # blocked <退出码> <一句话> [细节...]
  _rc="$1"; shift
  _why="$1"; shift
  say "[BLOCK] $_why"
  for _d in "$@"; do say "        $_d"; done
  say_json "{\"status\":\"blocked\",\"reason\":\"$_why\",\"rc\":$_rc,\"detail\":$(printf '%s\n' "$@" | sed 's/\\/\\\\/g; s/"/\\"/g' | awk 'BEGIN{printf "["}{printf "%s\"%s\"", (NR>1?",":""), $0}END{print "]"}')}"
  write_state "blocked" "$_why" || true
  exit "$_rc"
}

# ── 前置: 仓、git、远端 ───────────────────────────────────────────────────
[ -d "$REPO/.git" ] || [ -f "$REPO/.git" ] || blocked 4 "不是 git 仓: $REPO"
command -v git >/dev/null 2>&1 || blocked 4 "git 不在 PATH"
cd "$REPO" || blocked 4 "进不去仓目录: $REPO"

# 解释器门禁提前到 fetch 之前：下面的 fetch 硬超时与进程组清理直接复用 $PY。
# ⚠ FLEET_PYTHON 一旦指定就**只用它**(exclusive)⇒ ⇒ 「指定了解释器却偷偷用别的」
#   是最坏的一种行为(以为在验 A, 实际验的是 B)⇒ ⇒ 指定的解释器不合格 ⇒ ⇒ 直接拒绝。
PY=""
if [ -n "${FLEET_PYTHON:-}" ]; then
  if ! "$FLEET_PYTHON" -c 'import tomllib' >/dev/null 2>&1; then
    blocked 4 "FLEET_PYTHON 指定的解释器($FLEET_PYTHON)不带 tomllib ⇒ ⇒ 门禁不可用 ⇒ ⇒ 拒绝"
  fi
  PY="$FLEET_PYTHON"
else
  for _cand in /opt/homebrew/bin/python3 /opt/homebrew/bin/python3.13 \
               /opt/homebrew/bin/python3.12 /usr/local/bin/python3 python3; do
    command -v "$_cand" >/dev/null 2>&1 || continue
    if "$_cand" -c 'import tomllib' >/dev/null 2>&1; then PY="$_cand"; break; fi
  done
fi
[ -n "$PY" ] || blocked 4 "找不到带 tomllib 的 python3(≥3.11)⇒ ⇒ 门禁不可用 ⇒ ⇒ 拒绝"

# ── 单实例原子锁（防 cron */30 在慢 fetch/慢合并时叠跑）─────────────────────────
# 锁占用时直接 exit 0（不改 state.json、不碰工作树、不装 EXIT trap），绝不误删他人锁目录。
mkdir -p "$STATE_DIR" 2>/dev/null || blocked 4 "建不出状态目录: $STATE_DIR"
LOCK_DIR="$STATE_DIR/sync.lock.d"
_acquire_lock() {
  if mkdir "$LOCK_DIR" 2>/dev/null; then return 0; fi
  _lpid=$(cat "$LOCK_DIR/pid" 2>/dev/null || echo "")
  _dead=0
  if [ -n "$_lpid" ] && kill -0 "$_lpid" 2>/dev/null; then
    _dead=0
  elif [ -n "$_lpid" ]; then
    _dead=1
  fi
  # 超龄(>30min)或持锁 PID 已死 ⇒ 原子 mv 到唯一墓碑后重抢（防多实例同时清锁）
  if [ "$_dead" = "1" ] || [ -n "$(find "$LOCK_DIR" -mmin +30 2>/dev/null)" ]; then
    _tomb="$LOCK_DIR.stale.$$"
    if mv "$LOCK_DIR" "$_tomb" 2>/dev/null; then
      rm -f "$_tomb/pid" 2>/dev/null || true
      rmdir "$_tomb" 2>/dev/null || true
      mkdir "$LOCK_DIR" 2>/dev/null || return 1
      return 0
    fi
  fi
  return 1
}
if ! _acquire_lock; then
  _holder=$(cat "$LOCK_DIR/pid" 2>/dev/null || echo "?")
  say "[skip] 另一实例持有同步锁(pid=${_holder}) ⇒ ⇒ 本次不并发执行"
  say_json "{\"status\":\"skipped\",\"reason\":\"lock held\"}"
  exit 0
fi
printf '%s\n' "$$" > "$LOCK_DIR/pid" 2>/dev/null || true
trap 'rm -f "$LOCK_DIR/pid" 2>/dev/null || true; rmdir "$LOCK_DIR" 2>/dev/null || true' 0
trap 'exit 1' 1 2 15

# ⚠ 「没配这个远端」与「远端暂时够不着」是两件事, 处置不同:
#   · 没配 ⇒ ⇒ 机器配置有问题 ⇒ ⇒ 阻断(退出码 4)⇒ ⇒ 否则会永远静默跳过,
#     而「永远静默跳过」正是 §0.37 那族病(没产出不产生告警)。
#   · 配了但够不着 ⇒ ⇒ 24h 内属瞬时 ⇒ ⇒ 跳过(退出码 0)并写 state.json 供巡检按 last_fetch_ok 判陈旧；
#     超过 24h（FLEET_REPO_SYNC_STALE_SEC）持续不可达 ⇒ ⇒ 阻断(退出码 4)⇒ ⇒ 杜绝「13 天静默停摆」。
git remote get-url "$REMOTE" >/dev/null 2>&1 || blocked 4 "没配远端 '$REMOTE' ⇒ ⇒ 机器配置有问题 ⇒ ⇒ 拒绝(不是瞬时故障)"

# ⚠⚠ **每次都要 fetch** ⇒ ⇒ 否则本地 origin/main 引用永远停在装机那一刻 ⇒ ⇒
#   本脚本会一直报「已是最新」⇒ ⇒ 而远端早就前进了 ⇒ ⇒ 又一次静默漂移。
#   ⚠ fetch 只更新**引用**, 不动工作树 ⇒ ⇒ 不影响在途改动。
#   ⚠ 显式 refspec ⇒ ⇒ 不依赖「按分支名 fetch 会不会顺带更新远端跟踪引用」的实现差异。
# fetch 必须有硬超时 + 有界重试（2026-12-31 实测 mac-03 到 github.com:443 约半数 TCP SYN 被中间设备
# 秒回但 TLS ClientHello 被黑洞：单次握手 0.2s~3s 与 6s+ 超时交替出现，单次 fetch 成功率近似抛硬币）。
# 有界重试把单次 ~50% 成功率提升为 1-(0.5)^N；每次尝试用 Python start_new_session + 超时 killpg
# 整组 SIGKILL（不留孤儿 ssh/git），并加 http.lowSpeed 防慢速滴漏卡死。全失败才走下方 skipped/blocked。
FETCH_TIMEOUT="${FLEET_REPO_SYNC_FETCH_TIMEOUT:-20}"
FETCH_ATTEMPTS="${FLEET_REPO_SYNC_FETCH_ATTEMPTS:-3}"
case "$FETCH_ATTEMPTS" in ''|*[!0-9]*) FETCH_ATTEMPTS=3 ;; esac
[ "$FETCH_ATTEMPTS" -lt 1 ] && FETCH_ATTEMPTS=1
if [ -z "${GIT_SSH_COMMAND:-}" ]; then
  GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=2"
  export GIT_SSH_COMMAND
fi
_fetch_once() {
  "$PY" -B -c '
import os, signal, subprocess, sys
to = float(sys.argv[1])
p = subprocess.Popen(sys.argv[2:], start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    sys.exit(p.wait(timeout=to))
except subprocess.TimeoutExpired:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        p.wait(timeout=5)
    except Exception:
        pass
    sys.exit(124)
' "$FETCH_TIMEOUT" git -c http.lowSpeedLimit=1024 -c http.lowSpeedTime=10 fetch --quiet "$REMOTE" "+refs/heads/$BRANCH:refs/remotes/$REMOTE/$BRANCH"
}
_fetch_ok=0
_attempt=1
while [ "$_attempt" -le "$FETCH_ATTEMPTS" ]; do
  if _fetch_once; then
    _fetch_ok=1
    break
  fi
  if [ "$_attempt" -lt "$FETCH_ATTEMPTS" ]; then
    say "[warn] git fetch 第 ${_attempt}/${FETCH_ATTEMPTS} 次失败或超时(${FETCH_TIMEOUT}s)，2s 后重试"
    sleep 2
  fi
  _attempt=$((_attempt + 1))
done
if [ "$_fetch_ok" -ne 1 ]; then
  if git rev-parse --verify "$REMOTE/$BRANCH" >/dev/null 2>&1; then
    _now_epoch=$(date +%s)
    _lfo=$(read_last_fetch_ok)
    _age=$(( _now_epoch - _lfo ))
    [ "$_age" -lt 0 ] && _age=0
    if [ "$_age" -ge "$STALE_SEC" ]; then
      blocked 4 "远端 $REMOTE/$BRANCH 持续不可达已达 ${_age}s（阈值 ${STALE_SEC}s），不是瞬时抖动 ⇒ ⇒ 拒绝静默跳过" \
        "上次成功 fetch epoch=${_lfo}；请检查本机到 GitHub 的 SSH 代理/DNS/网络"
    fi
    say "[skip] 远端 $REMOTE/$BRANCH 不可达 ⇒ ⇒ 距上次成功 fetch ${_age}s(<${STALE_SEC}s 瞬时窗口) ⇒ ⇒ 本次跳过; 本地仍有上次取到的引用"
    say_json "{\"status\":\"skipped\",\"reason\":\"remote unreachable\",\"unreachable_age_s\":$_age,\"last_fetch_ok\":$_lfo}"
    write_state "skipped" "remote unreachable" ",\"unreachable_age_s\":$_age"
    exit 0
  fi
  blocked 4 "远端 $REMOTE/$BRANCH 不可达, 且本地连一个 $REMOTE/$BRANCH 引用都没有 ⇒ ⇒ 判据读不到 ⇒ ⇒ 拒绝(读不到 ≠ 没有)"
fi

if [ "${DRY_RUN:-0}" != "1" ]; then
  printf '%s\n' "$(date +%s)" > "$FETCH_OK_FILE.tmp.$$" 2>/dev/null && \
    mv -f "$FETCH_OK_FILE.tmp.$$" "$FETCH_OK_FILE" 2>/dev/null || true
fi

TARGET_SHA="$(git rev-parse "$REMOTE/$BRANCH" 2>/dev/null || echo '')"
[ -n "$TARGET_SHA" ] || blocked 4 "取不到 $REMOTE/$BRANCH 的 sha ⇒ ⇒ 判据读不到 ⇒ ⇒ 不猜"
HEAD_SHA="$(git rev-parse HEAD 2>/dev/null || echo '')"

# ── G2 防回退 ─────────────────────────────────────────────────────────────
if ! git merge-base --is-ancestor HEAD "$REMOTE/$BRANCH" 2>/dev/null; then
  blocked 3 "本机 HEAD($(git rev-parse --short HEAD 2>/dev/null)) 不在 $REMOTE/$BRANCH($(printf '%s' "$TARGET_SHA" | cut -c1-7)) 的祖先链上 ⇒ ⇒ 同步会把本机往回拖 ⇒ ⇒ 拒绝" \
    "本机 HEAD 有不在上游历史里的提交(有人在本机直接提交过)⇒ ⇒ 需要人工裁决"
fi

if [ "$HEAD_SHA" = "$TARGET_SHA" ]; then
  say "[ok] 本机 HEAD 已是 $REMOTE/$BRANCH($(printf '%s' "$TARGET_SHA" | cut -c1-7)) ⇒ ⇒ 无需同步"
  say_json '{"status":"in-sync"}'
  write_state "in-sync" "already up to date"
  exit 0
fi

BEHIND="$(git rev-list --count "HEAD..$REMOTE/$BRANCH" 2>/dev/null || echo '?')"
AHEAD="$(git rev-list --count "$REMOTE/$BRANCH..HEAD" 2>/dev/null || echo '?')"
say "[info] 本机落后 $BEHIND 个提交 / ahead $AHEAD ⇒ ⇒ 目标 $REMOTE/$BRANCH@$(printf '%s' "$TARGET_SHA" | cut -c1-7)"

# ── G4 写前备份(在**判定与丢弃之前**)─────────────────────────────────────
# ⚠ 为什么备份排在「在途改动判定」**之前**:
#   判定会以「阻断」收尾 ⇒ ⇒ 若备份排在判定之后 ⇒ ⇒ 被阻断的那一次**没有任何留存**
#   ⇒ ⇒ 而在途改动恰恰是最需要留存的时候 ⇒ ⇒ 所以备份必须无条件先落。
#   (已同步 ⇒ ⇒ 无事可做 ⇒ ⇒ 不产生备份目录, 免得噪声。)
TS="$(date -u +%Y%m%d-%H%M%S)"
BAK="$BACKUP_DIR/wip-$TS"
mkdir -p "$BAK/files" 2>/dev/null || blocked 4 "建不出备份目录: $BAK"
# -uall: 未跟踪目录展开到文件级，避免 ?? dir/ 既漏备份目录内文件、又在 G3 被整目录误判 KEEP。
ALL_DIRTY="$(git status --porcelain=v1 -uall | sed 's/^...//' | tr '\n' ' ')"
# shellcheck disable=SC2086
for _p in $ALL_DIRTY; do
  [ -e "$_p" ] || continue
  mkdir -p "$BAK/files/$(dirname "$_p")" 2>/dev/null
  cp -p "$_p" "$BAK/files/$_p" 2>/dev/null || true
done
git diff > "$BAK/worktree.patch" 2>/dev/null || true
git status --porcelain=v1 -uall > "$BAK/status.txt" 2>/dev/null || true
WIP_SHA="$(git stash create "repo-sync wip $TS" 2>/dev/null || true)"
if [ -n "$WIP_SHA" ]; then
  git branch "wip/repo-sync-$TS" "$WIP_SHA" >/dev/null 2>&1 && \
    say "[ok] 在途改动已存成 git 分支 wip/repo-sync-$TS($(printf '%s' "$WIP_SHA" | cut -c1-7))"
fi
if [ -d "$BAK/files" ]; then
  ( cd "$BAK/files" && find . -type f -exec sha256sum {} \; ) > "$BAK/files.sha256" 2>/dev/null || true
  tar -czf "$BAK/files.tar.gz" -C "$BAK/files" . 2>/dev/null || true
fi
say "[ok] 写前备份: $BAK (tar sha256=$(sha256sum "$BAK/files.tar.gz" 2>/dev/null | cut -c1-16))"

# ── G3 在途改动保护: 三方判定 ──────────────────────────────────────────────
DROP=""
KEEP=""

blob_of() { git hash-object "$1" 2>/dev/null || echo ''; }
upstream_blob() { git rev-parse "$REMOTE/$BRANCH:$1" 2>/dev/null || echo ''; }

# 规则2: 本地内容是否等于上游**某个祖先提交**的同路径内容
is_stale_upstream_version() {
  _p="$1"; _lb="$2"
  [ -n "$_lb" ] || return 1
  for _c in $(git log --format=%H "$REMOTE/$BRANCH" -- "$_p" 2>/dev/null | head -40); do
    _b="$(git rev-parse "$_c:$_p" 2>/dev/null || echo '')"
    if [ -n "$_b" ] && [ "$_b" = "$_lb" ]; then return 0; fi
  done
  return 1
}

git status --porcelain=v1 -uall | while IFS= read -r _line; do
  # ⚠ 不用 ${var:0:2}(bashism, dash 上不成立)⇒ ⇒ 用 cut 取状态与路径
  _st="$(printf '%s' "$_line" | cut -c1-2)"; _p="$(printf '%s' "$_line" | cut -c4-)"
  [ -n "$_p" ] || continue
  case "$_p" in *" -> "*) _p="${_p##* -> }" ;; esac
  case "$_st" in
    '??')
      _lb="$(blob_of "$_p")"
      _ub="$(upstream_blob "$_p")"
      if [ -n "$_ub" ] && [ "$_ub" = "$_lb" ]; then
        printf 'DROP_UNTRACKED@@%s@@(未跟踪但内容已在上游)\n' "$_p"
      elif is_stale_upstream_version "$_p" "$_lb"; then
        # ⚠ 未跟踪 + 内容 == 上游某个祖先版本 ⇒ ⇒ 也是「旧版本复活」⇒ ⇒ 可丢。
        #   (实测 2026-12-11: control-01 的 tools/service_inventory.py 就是这种形状 ——
        #    本地是未跟踪文件, 内容等于上游 41fedbe 时代的那一版 ⇒ ⇒ 丢掉不丢东西。)
        printf 'DROP_UNTRACKED@@%s@@(未跟踪, 但只是上游旧版本复活)\n' "$_p"
      else
        printf 'KEEP@@%s@@(未跟踪, 上游无同路径或内容不同)\n' "$_p"
      fi
      ;;
    'D '*|' D'*)
      printf 'KEEP@@%s@@(已删除, 不自动复活)\n' "$_p"
      ;;
    *)
      _lb="$(blob_of "$_p")"
      _ub="$(upstream_blob "$_p")"
      if [ -n "$_ub" ] && [ "$_ub" = "$_lb" ]; then
        printf 'DROP@@%s@@(内容已在 %s)\n' "$_p" "$REMOTE/$BRANCH"
      elif is_stale_upstream_version "$_p" "$_lb"; then
        printf 'DROP@@%s@@(只是上游旧版本复活)\n' "$_p"
      elif [ "${_p#generated/}" != "$_p" ]; then
        printf 'DROP@@%s@@(派生产物, 会由本机生成器重生成)\n' "$_p"
      else
        printf 'KEEP@@%s@@(真·在途改动)\n' "$_p"
      fi
      ;;
  esac
done > "$STATE_DIR/.classify.$$" 2>/dev/null || true

DROP="$(grep '^DROP@@' "$STATE_DIR/.classify.$$" 2>/dev/null | cut -d'@' -f3 || true)"
DROP_UNTRACKED="$(grep '^DROP_UNTRACKED@@' "$STATE_DIR/.classify.$$" 2>/dev/null | cut -d'@' -f3 || true)"
KEEP="$(grep '^KEEP@@' "$STATE_DIR/.classify.$$" 2>/dev/null | cut -d'@' -f3 || true)"
rm -f "$STATE_DIR/.classify.$$" 2>/dev/null || true

if [ -n "$KEEP" ]; then
  say "[BLOCK] 有真·在途改动 ⇒ ⇒ 不覆盖 ⇒ ⇒ 需要人工裁决"
  # ⚠ 刻意不加引号: $KEEP 是**路径列表**, 需要按空白拆开逐个处理
  # shellcheck disable=SC2086
  for _p in $KEEP; do say "        $_p"; done
  # ⚠ 刻意不加引号: $KEEP 是**路径列表**, 要按空白拆开逐个列进 JSON
  # shellcheck disable=SC2086
  _keep_json=$(printf '%s\n' $KEEP | awk 'BEGIN{printf "["}{printf "%s\"%s\"", (NR>1?",":""), $0}END{print "]"}')
  say_json "{\"status\":\"blocked\",\"reason\":\"in-flight local changes protected\",\"paths\":$_keep_json}"
  # shellcheck disable=SC2086
  write_state "blocked" "in-flight local changes protected" ",\"paths\":$_keep_json"
  exit 2
fi

# shellcheck disable=SC2086
for _p in $DROP; do say "[ok] 可丢(机器判定): $_p"; done
# shellcheck disable=SC2086
# shellcheck disable=SC2086
for _p in $DROP_UNTRACKED; do say "[ok] 可丢(未跟踪但内容已在上游): $_p"; done

# ── G5 写前探依赖(PY 已在 fetch 前解析并通过 tomllib 门禁；此处查生成器)──
GEN="$REPO/tools/inventory_gen.py"
[ -f "$GEN" ] || blocked 4 "生成器不在本机($GEN)⇒ ⇒ 派生工件无法重生成 ⇒ ⇒ 拒绝"

if [ "$DRY_RUN" = "1" ]; then
  # shellcheck disable=SC2086
  say "[dry-run] 将丢弃: $(printf '%s ' $DROP $DROP_UNTRACKED)"
  say "[dry-run] 将快进到: $(printf '%s' "$TARGET_SHA" | cut -c1-7)"
  # shellcheck disable=SC2086
  say_json "{\"status\":\"dry-run\",\"drop\":$(printf '%s\n' $DROP | awk 'BEGIN{printf "["}{printf "%s\"%s\"", (NR>1?",":""), $0}END{print "]"}'),\"target\":\"$TARGET_SHA\"}"
  exit 0
fi

# ── 丢弃「机器判定可丢」的路径(真·在途的已经在上面被挡住了)───────────────
# shellcheck disable=SC2086
for _p in $DROP; do
  git checkout -- "$_p" 2>/dev/null && say "[ok] 已丢弃本地改动(内容已在上游): $_p"
done
# shellcheck disable=SC2086
for _p in $DROP_UNTRACKED; do
  # 移开而不是删 ⇒ ⇒ 合并时 git 才让位, 且原件仍在备份里
  mkdir -p "$BAK/moved/$(dirname "$_p")" 2>/dev/null
  mv "$_p" "$BAK/moved/$_p" 2>/dev/null && say "[ok] 未跟踪文件已移入备份(内容已在上游): $_p"
done

# ── G6 合并(只快进)────────────────────────────────────────────────────────
git merge --ff-only "$REMOTE/$BRANCH" >/dev/null 2>&1 || {
  git reset --hard "$HEAD_SHA" >/dev/null 2>&1 || true
  say "[FAIL] 快进合并失败 ⇒ ⇒ 已回滚到合并前($(printf '%s' "$HEAD_SHA" | cut -c1-7)) ⇒ ⇒ 树未被改动"
  say_json '{"status":"failed","reason":"ff-only merge failed","rolled_back":true}'
  write_state "failed" "ff-only merge failed" ",\"rolled_back\":true"
  exit 6
}
say "[ok] 已快进到 $(git rev-parse --short HEAD)"

# ── G7 派生工件本机重生成 + 自检 ───────────────────────────────────────────
if ! "$PY" -B "$GEN" --check >/dev/null 2>&1; then
  "$PY" -B "$GEN" --write >/dev/null 2>&1 || true
  if ! "$PY" -B "$GEN" --check >/dev/null 2>&1; then
    git reset --hard "$HEAD_SHA" >/dev/null 2>&1 || true
    say "[FAIL] 合并后派生工件自检不通过 ⇒ ⇒ 已回滚到合并前 ⇒ ⇒ 绝不留「清单新、工件旧」"
    say_json '{"status":"failed","reason":"generated artifacts inconsistent after merge","rolled_back":true}'
    exit 5
  fi
  say "[ok] 派生工件已由本机生成器重生成"
fi
say "[ok] 派生工件与清单同源自检通过"

# ── 状态文件(给巡检/告警面读)──────────────────────────────────────────────
NOW_BEHIND="$(git rev-list --count "HEAD..$REMOTE/$BRANCH" 2>/dev/null || echo 0)"
write_state "synced" "merged to target" ",\"backup\":\"$BAK\""
say "[ok] 状态写入 $STATE_DIR/state.json (behind=$NOW_BEHIND)"
say_json "{\"status\":\"synced\",\"head\":\"$(git rev-parse HEAD)\",\"behind\":$NOW_BEHIND,\"backup\":\"$BAK\"}"
exit 0
