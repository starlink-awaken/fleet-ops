#!/usr/bin/env bash
# harden_unit_mac04_authorized_keys.sh —— 把 authorized_keys 里**指定 key-id** 那一行
#   收口成「restrict + 强制命令守卫」, 并把守卫脚本幂等地下发到节点; 其它行**逐字节原样保留**。
#
# 为什么是「restrict + command=」而不是「from=」(2026-12-06 真机实测, unit-mac-04 / unit-mac-03 同款):
#   本机 sshd 是 Apple 的 OpenSSH_10.5p1。实测: authorized_keys 里写
#   `from="203.0.113.1"`(故意写错) **仍然放行** ⇒ **本机 sshd 不强制 from=**(装饰性的)。
#   同一份被改过的文件里 `command="..."` **生效**(执行的确实是强制命令)、
#   `restrict` **生效**(-tt 报 "PTY allocation request failed")。
#   ⇒ 真正的控制只有 **restrict + command=**; from= 只能作为纵深防御保留, 不能是唯一控制。
#
# 为什么需要它:
#   unit-mac-04 的 ~/.ssh/authorized_keys 共 7 行, 只有第 3 行是裸的:
#     第 1 行  个人钥匙 xiamingxing725@gmail.com —— 故意无限制(人的 break-glass 口), 不许动
#     第 3 行  fleet-ops-M6(= 中枢 unit-mac-03 的机器钥匙)—— 无 from=、无强制命令
#              ⇒ 任何拿到这把私钥的机器都能在 04 上拿全 shell
#     第 4~7 行 都有 from= 白名单(第 4 行还带强制命令)
#   缺口只有第 3 行 ⇒ 修它就够, 不必重写整个文件。
#
# 守卫脚本(本仓真源): hosts/unit-mac-04/ssh/collector-guard.sh
#   落地路径: ~/.local/share/fleet-ops/collector-guard.sh(0755, 原子写)
#   它只放行 fleet-ops 采集器与 work-agent 巡检真实下发的 8 条命令形状, 其余拒绝(退出码 126),
#   并把每次调用(放行与拒绝都记)审计到 ~/.local/state/fleet-ops/ssh-guard.log。
#
# 设计约束(下面每条实现都由它决定):
#   ① **只按 key-id(行尾 comment 精确匹配)定位**, 绝不按行号猜 ⇒ 找不到/有歧义就报错退出,
#      一个字节都不改。
#   ② **其它行逐字节原样保留** ⇒ 个人 break-glass 钥匙(第 1 行)与第 4~7 行一个字符都不动。
#   ③ **幂等**: 目标行已合规 ⇒ --apply 不备份、不改文件, 直接退出 0(守卫也不重复下发)。
#   ④ **只动这两个文件**: authorized_keys + 守卫脚本。不碰 sshd_config、不重启 sshd。
#   ⑤ **原子替换**: temp 文件 + mv ⇒ sshd 不会读到写了一半的 authorized_keys
#      (StrictModes 下半截文件会被**静默忽略** ⇒ 带外/采集通道直接断)。
#   ⑥ **备份可回滚**: <文件>.bak-<UTC 时间戳>(8 位日期 + 连字符 + 6 位时间,
#      与 scripts/prune_omlx_backups.sh 的命名一致), authorized_keys 与守卫脚本各一份。
#
# 用法:
#   harden_unit_mac04_authorized_keys.sh --check    --key-id fleet-ops-M6 --allow-from 100.93.88.38,192.168.77.203 --host unit-mac-04
#   harden_unit_mac04_authorized_keys.sh --apply    --key-id fleet-ops-M6 --allow-from 100.93.88.38,192.168.77.203 --host unit-mac-04
#   harden_unit_mac04_authorized_keys.sh --rollback --key-id fleet-ops-M6 --allow-from 100.93.88.38,192.168.77.203 --host unit-mac-04
#   harden_unit_mac04_authorized_keys.sh --check    --key-id fleet-ops-M6 --allow-from 100.93.88.38,192.168.77.203 --file /tmp/ak
#                                          # --file = 本地文件(演练/单测); --host = 走 ssh, 远端改 ~/.ssh/authorized_keys
#   harden_unit_mac04_authorized_keys.sh --apply    --key-id fleet-ops-M6 --allow-from 100.93.88.38,192.168.77.203 --file /tmp/ak --guard-file /tmp/ak-guard.sh
#                                          # --guard-file = 守卫脚本的落地路径(默认 ~/.local/share/fleet-ops/collector-guard.sh)
#
# 退出码: 0 = 正常/无漂移; 1 = 有漂移(--check); 2 = 参数错; 3 = 运行错(找不到 key-id 等)。
set -euo pipefail
export LC_ALL=C

SELF="$0"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MODE=""
KEY_ID=""
ALLOW_FROM=""
TARGET_FILE=""
HOST=""
GUARD_FILE=""
GUARD_SRC=""
STAT_STYLE="bsd"
NEWFILE=""
STAGEFILE=""
MATFILE=""
ONETMP=""
TMPDIR_LOCAL=""

# ---------- 小工具 ----------

say() { printf '%s\n' "$*"; }

cleanup() {
  if [ -n "$NEWFILE" ]; then rm -f -- "$NEWFILE"; fi
  if [ -n "$STAGEFILE" ]; then rm -f -- "$STAGEFILE"; fi
  if [ -n "$MATFILE" ]; then rm -f -- "$MATFILE"; fi
  if [ -n "$ONETMP" ]; then rm -f -- "$ONETMP"; fi
  if [ -n "$TMPDIR_LOCAL" ]; then rm -rf -- "$TMPDIR_LOCAL"; fi
  return 0
}
trap cleanup EXIT

# 单引号包裹一个字符串(内部单引号用 '\'' 收尾再续), 用于拼远端命令行。
sq() {
  printf "'%s'" "$(printf '%s' "$1" | sed "s|'|'\\\\''|g")"
}

# stat 的两种方言: BSD(macOS)是 -f, GNU(Linux)是 -c。
file_mode()  { if [ "$STAT_STYLE" = gnu ]; then stat -c '%a' "$1"; else stat -f '%Lp' "$1"; fi; }
file_owner() { if [ "$STAT_STYLE" = gnu ]; then stat -c '%U' "$1"; else stat -f '%Su' "$1"; fi; }
file_group() { if [ "$STAT_STYLE" = gnu ]; then stat -c '%G' "$1"; else stat -f '%Sg' "$1"; fi; }

usage() {
  sed -n '2,44p' "$0"
}

# ---------- 参数 ----------

MODE_COUNT=0
while [ $# -gt 0 ]; do
  case "$1" in
    --check)    MODE="check";    MODE_COUNT=$((MODE_COUNT + 1)); shift ;;
    --apply)    MODE="apply";    MODE_COUNT=$((MODE_COUNT + 1)); shift ;;
    --rollback) MODE="rollback"; MODE_COUNT=$((MODE_COUNT + 1)); shift ;;
    --key-id)
      [ $# -ge 2 ] || { say "--key-id 需要取值" >&2; exit 2; }
      KEY_ID="$2"; shift 2 ;;
    --allow-from)
      [ $# -ge 2 ] || { say "--allow-from 需要取值" >&2; exit 2; }
      ALLOW_FROM="$2"; shift 2 ;;
    --file)
      [ $# -ge 2 ] || { say "--file 需要取值" >&2; exit 2; }
      TARGET_FILE="$2"; shift 2 ;;
    --guard-file)
      [ $# -ge 2 ] || { say "--guard-file 需要取值" >&2; exit 2; }
      GUARD_FILE="$2"; shift 2 ;;
    --host)
      [ $# -ge 2 ] || { say "--host 需要取值" >&2; exit 2; }
      HOST="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) say "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [ "$MODE_COUNT" -ne 1 ]; then
  say "--check / --apply / --rollback 三选一(互斥), 当前给了 $MODE_COUNT 个" >&2
  exit 2
fi
if [ -z "$KEY_ID" ]; then say "--key-id 必填(行尾 comment 精确匹配)" >&2; exit 2; fi
if [ -z "$ALLOW_FROM" ]; then say "--allow-from 必填(形如 100.93.88.38,192.168.77.203)" >&2; exit 2; fi
if [ -n "$HOST" ] && [ -n "$TARGET_FILE" ]; then
  say "--file(本地文件) 与 --host(ssh) 互斥" >&2
  exit 2
fi
if [ -z "$HOST" ] && [ -z "$TARGET_FILE" ]; then
  say "--file <本地路径> 必填(--host 模式走远端 ~/.ssh/authorized_keys)" >&2
  exit 2
fi

# ---------- --allow-from 校验(必须是 IP 或 CIDR 的逗号分隔列表) ----------
# 用 awk 切分: bash 的 IFS=',' 不会按逗号切(逗号不是空白字符) ⇒ 只能靠 awk。
if ! printf '%s' "$ALLOW_FROM" | awk '
function is_ipv4(s,   a, n, i) {
  n = split(s, a, ".")
  if (n != 4) return 0
  for (i = 1; i <= n; i++) {
    if (a[i] !~ /^[0-9]+$/) return 0
    if (length(a[i]) > 3) return 0
    if (a[i] + 0 > 255) return 0
    if (length(a[i]) > 1 && substr(a[i], 1, 1) == "0") return 0
  }
  return 1
}
function is_ipv6(s,   has_dbl, left, right, groups, n, i, g, cnt, arr, m) {
  if (s == "" || s !~ /^[0-9A-Fa-f:.]+$/) return 0
  has_dbl = 0; left = s; right = ""
  if (index(s, "::") > 0) {
    has_dbl = 1
    left = substr(s, 1, index(s, "::") - 1)
    right = substr(s, index(s, "::") + 2)
    if (index(right, "::") > 0) return 0
    if (right != "" && substr(right, 1, 1) == ":") return 0
    if (left != "" && substr(left, length(left), 1) == ":") return 0
  }
  cnt = 0; m = 0
  if (left != "") { n = split(left, groups, ":"); for (i = 1; i <= n; i++) arr[++m] = groups[i] }
  if (right != "") { n = split(right, groups, ":"); for (i = 1; i <= n; i++) arr[++m] = groups[i] }
  for (i = 1; i <= m; i++) {
    g = arr[i]
    if (g == "") return 0
    if (index(g, ".") > 0) {
      if (i != m) return 0
      if (!is_ipv4(g)) return 0
      cnt += 2
      continue
    }
    if (g !~ /^[0-9A-Fa-f]{1,4}$/) return 0
    cnt++
  }
  if (has_dbl) return (cnt <= 7)
  return (cnt == 8)
}
function valid_entry(s,   p, n, addr) {
  n = index(s, "/")
  if (n == 0) return (is_ipv4(s) || is_ipv6(s))
  p = substr(s, n + 1)
  if (p !~ /^[0-9]+$/) return 0
  addr = substr(s, 1, n - 1)
  if (is_ipv4(addr)) return (p + 0 <= 32)
  if (is_ipv6(addr)) return (p + 0 <= 128)
  return 0
}
BEGIN { FS = ","; seen = 0 }
{
  seen = 1
  for (i = 1; i <= NF; i++) {
    if ($i == "") { print "--allow-from 第 " i " 项为空(形如 100.93.88.38,192.168.77.203)" > "/dev/stderr"; exit 1 }
    if (!valid_entry($i)) { print "--allow-from 非法项: " $i "(必须是 IP 或 CIDR)" > "/dev/stderr"; exit 1 }
  }
}
END { if (!seen) { print "--allow-from 不能为空" > "/dev/stderr"; exit 1 } }
'; then
  exit 2
fi

# ---------- 守卫脚本的来源与落地路径 ----------
# 本机模式: 真源在仓内; ssh 模式: 真源由本地先送到远端临时路径(AK_GUARD_SRC)。
if [ -n "${AK_GUARD_SRC:-}" ] && [ -f "$AK_GUARD_SRC" ]; then
  GUARD_SRC="$AK_GUARD_SRC"
else
  GUARD_SRC="$REPO_ROOT/hosts/unit-mac-04/ssh/collector-guard.sh"
fi
if [ -z "$GUARD_FILE" ]; then
  GUARD_FILE="$HOME/.local/share/fleet-ops/collector-guard.sh"
fi
# shellcheck disable=SC2088  # 有意: "~" 就是要留到运行时由本脚本展开
case "$GUARD_FILE" in
  "~/"*) GUARD_FILE="$HOME/${GUARD_FILE#\~/}" ;;
esac
# 守卫路径会被写进 authorized_keys 的 command= ⇒ 必须是绝对路径。
GUARD_PARENT="$(dirname -- "$GUARD_FILE")"
if [ -d "$GUARD_PARENT" ]; then
  GUARD_FILE="$(cd "$GUARD_PARENT" && pwd)/$(basename -- "$GUARD_FILE")"
else
  case "$GUARD_FILE" in
    /*) : ;;
    *) GUARD_FILE="$PWD/$GUARD_FILE" ;;
  esac
fi

# ---------- --host 模式: 把本脚本与守卫真源送到远端跑同一份实现 ----------
if [ -n "$HOST" ]; then
  if [ ! -f "$SELF" ]; then say "找不到脚本自身: $SELF" >&2; exit 3; fi
  if [ ! -f "$GUARD_SRC" ]; then say "找不到守卫脚本真源: $GUARD_SRC" >&2; exit 3; fi
  REMOTE_TMP="/tmp/.harden-ak-$$.sh"
  REMOTE_GUARD="/tmp/.collector-guard-$$.sh"
  # ① 守卫真源先送到远端临时路径(远端没有仓内副本可比对/下发)
  RC=0
  ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" "cat > $(sq "$REMOTE_GUARD")" < "$GUARD_SRC" || RC=$?
  if [ "$RC" -ne 0 ]; then say "守卫脚本真源下发失败(rc=$RC)" >&2; exit 3; fi
  # ② 本脚本送到远端并执行(AK_GUARD_SRC 指向刚落地的真源)
  REMOTE_CMD="cat > $(sq "$REMOTE_TMP") && AK_GUARD_SRC=$(sq "$REMOTE_GUARD") bash $(sq "$REMOTE_TMP")"
  REMOTE_CMD="$REMOTE_CMD $(sq "--$MODE") --key-id $(sq "$KEY_ID") --allow-from $(sq "$ALLOW_FROM")"
  # shellcheck disable=SC2088  # 有意: 远端自己展开 "~"(远端用户的家目录)
  REMOTE_CMD="$REMOTE_CMD --file $(sq '~/.ssh/authorized_keys') --guard-file $(sq "$GUARD_FILE")"
  REMOTE_CMD="$REMOTE_CMD; rc=\$?; rm -f $(sq "$REMOTE_TMP") $(sq "$REMOTE_GUARD"); exit \$rc"
  say "在 $HOST 上执行 --$MODE(key-id=$KEY_ID, allow-from=$ALLOW_FROM)"
  RC=0
  ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" "$REMOTE_CMD" < "$SELF" || RC=$?
  exit "$RC"
fi

# ---------- 本地模式: 解析路径 ----------
# shellcheck disable=SC2088  # 有意: "~" 就是要留到运行时由本脚本展开
case "$TARGET_FILE" in
  "~/"*) TARGET_FILE="$HOME/${TARGET_FILE#\~/}" ;;
esac
if [ ! -f "$TARGET_FILE" ]; then say "找不到 authorized_keys: $TARGET_FILE" >&2; exit 3; fi
if [ ! -w "$TARGET_FILE" ]; then say "authorized_keys 不可写: $TARGET_FILE" >&2; exit 3; fi

if stat -c '%a' "$TARGET_FILE" >/dev/null 2>&1; then
  STAT_STYLE="gnu"
else
  STAT_STYLE="bsd"
fi

DIR="$(dirname -- "$TARGET_FILE")"
BASE="$(basename -- "$TARGET_FILE")"

TMPDIR_LOCAL="$(mktemp -d "${TMPDIR:-/tmp}/.harden-ak.XXXXXX")"
NEWFILE="$TMPDIR_LOCAL/new"

# ---------- awk: authorized_keys 解析/改写 ----------
# 两种模式(走 ENVIRON 传参: -v 会做转义展开, key-id 里可能有特殊字符):
#   AK_MODE=transform 读原文件 ⇒ 输出加固后的内容
#   AK_MODE=extract   读原文件 ⇒ 输出每行的 "keytype base64"(给 ssh-keygen 逐行校验)
#
# 解析要点:
#   · 选项段是逗号分隔的一串, 值里可以带引号和逗号(command="...")⇒ 切分要认引号。
#   · 公钥行 = [选项] keytype base64 [comment]; comment = base64 之后的全部内容。
#   · 改写只动目标行: 选项重算成
#       restrict,command="<守卫脚本路径>",from="<白名单>"  (+ 原有选项里其余的)
#     公钥与 comment 原样保留。
#   ⚠ 本机 sshd **不强制 from=** ⇒ from= 只是纵深防御, 真正的控制是 restrict + command=。
# shellcheck disable=SC2016  # 有意: 单引号 ⇒ awk 源码里的 $ 不会被 shell 展开
AWK_PROG='
BEGIN {
  mode     = ENVIRON["AK_MODE"]
  kid      = ENVIRON["AK_KEY_ID"]
  allow    = ENVIRON["AK_ALLOW_FROM"]
  guard    = ENVIRON["AK_GUARD_CMD"]
  total    = ENVIRON["AK_TOTAL"] + 0
  final_nl = ENVIRON["AK_FINAL_NL"] + 0
  matched  = 0
}
function emit(s) {
  if (NR == total && final_nl == 0) printf "%s", s
  else print s
}
function tokenize(s,   i, c, n, cur, inq) {
  n = 0; cur = ""; inq = 0
  for (i = 1; i <= length(s); i++) {
    c = substr(s, i, 1)
    if (inq) { cur = cur c; if (c == "\"") inq = 0; continue }
    if (c == "\"") { inq = 1; cur = cur c; continue }
    if (c == " " || c == "\t") {
      if (cur != "") { n++; TOK[n] = cur; TOKEND[n] = i - 1; cur = "" }
      continue
    }
    cur = cur c
  }
  if (cur != "") { n++; TOK[n] = cur; TOKEND[n] = length(s) }
  return n
}
function split_opts(s,   i, c, n, cur, inq) {
  n = 0; cur = ""; inq = 0
  for (i = 1; i <= length(s); i++) {
    c = substr(s, i, 1)
    if (inq) { cur = cur c; if (c == "\"") inq = 0; continue }
    if (c == "\"") { inq = 1; cur = cur c; continue }
    if (c == ",") { n++; OPT[n] = cur; cur = ""; continue }
    cur = cur c
  }
  n++; OPT[n] = cur
  return n
}
{
  line = $0
  if (line ~ /^[ \t]*$/ || line ~ /^[ \t]*#/) {
    if (mode != "extract") emit(line)
    next
  }
  n = tokenize(line)
  if (n < 2) { if (mode != "extract") emit(line); next }
  idx = 1; opts = ""
  if (TOK[1] !~ /^(ssh|ecdsa|sk)-/) {
    if (n < 3) { if (mode != "extract") emit(line); next }
    opts = TOK[1]; idx = 2
  }
  if (n < idx + 1) { if (mode != "extract") emit(line); next }
  keytype = TOK[idx]; b64 = TOK[idx + 1]
  comment = substr(line, TOKEND[idx + 1] + 1)
  sub(/^[ \t]+/, "", comment)
  sub(/[ \t]+$/, "", comment)
  if (mode == "extract") { print keytype " " b64; next }
  if (comment != kid) { emit(line); next }
  matched++
  if (matched > 1) {
    print "authorized_keys 里有 " matched " 行 comment = " kid " ⇒ 不知道该改哪一行, 已放弃" > "/dev/stderr"
    exit 4
  }
  nopt = 0
  if (opts != "") nopt = split_opts(opts)
  keep = ""
  for (i = 1; i <= nopt; i++) {
    o = OPT[i]
    if (o == "" || o == "restrict") continue
    if (substr(o, 1, 5) == "from=") continue
    if (substr(o, 1, 8) == "command=") continue
    keep = keep (keep == "" ? "" : ",") o
  }
  newopts = "restrict,command=\"" guard "\",from=\"" allow "\""
  if (keep != "") newopts = newopts "," keep
  out = newopts " " keytype " " b64
  if (comment != "") out = out " " comment
  emit(out)
  next
}
END {
  if (mode != "extract" && matched == 0) {
    print "authorized_keys 里找不到 comment = " kid " 的行 ⇒ 一个字节都不改" > "/dev/stderr"
    exit 3
  }
}
'

# 文件末尾有没有换行要原样保住(authorized_keys 一般有, 但不假设)。
TOTAL_RECORDS="$(wc -l < "$TARGET_FILE" | tr -d ' ')"
FINAL_NL=1
if [ -s "$TARGET_FILE" ] && [ "$(tail -c 1 -- "$TARGET_FILE" | wc -l | tr -d ' ')" -eq 0 ]; then
  FINAL_NL=0
  TOTAL_RECORDS=$((TOTAL_RECORDS + 1))
fi

# ---------- 备份 / 恢复的小工具 ----------

# 造一个不撞名的备份路径: <basename>.bak-<UTC 时间戳>(8 位日期 + 连字符 + 6 位时间)。
new_backup_path() {
  _i=0
  while :; do
    _stamp="$(date -u +%Y%m%d-%H%M%S)"
    _cand="$1.bak-$_stamp"
    if [ ! -e "$_cand" ]; then printf '%s\n' "$_cand"; return 0; fi
    _i=$((_i + 1))
    if [ "$_i" -gt 3 ]; then return 1; fi
    sleep 1
  done
}

# 最近一份符合命名形状的备份(按文件名里的时间戳倒序, 与备份产生顺序一致)。
latest_backup() {
  _latest=""
  for _f in "$1".bak-*; do
    [ -f "$_f" ] || continue
    _b="${_f##*/}"
    case "$_b" in
      "${1##*/}".bak-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9]) ;;
      *) continue ;;
    esac
    if [ -z "$_latest" ] || [ "$_b" \> "${_latest##*/}" ]; then _latest="$_f"; fi
  done
  [ -n "$_latest" ] || return 1
  printf '%s\n' "$_latest"
}

# 原子落盘: 同目录 temp 文件 + chmod/chown + mv(rename 原子替换)。
install_atomic() {
  # $1=源文件 $2=目标 $3=权限
  _src="$1"; _dst="$2"; _mode="$3"
  _owner="$(file_owner "$_dst" 2>/dev/null || printf '%s' "$(id -un)")"
  _group="$(file_group "$_dst" 2>/dev/null || printf '%s' "$(id -gn)")"
  mkdir -p "$(dirname -- "$_dst")"
  _stage="$(mktemp "$(dirname -- "$_dst")/.$(basename -- "$_dst").stage.XXXXXX")"
  cat "$_src" > "$_stage"
  chmod "$_mode" "$_stage"
  if ! chown "$_owner:$_group" "$_stage" 2>/dev/null; then
    _now="$(file_owner "$_stage")"
    if [ "$_now" != "$_owner" ]; then
      rm -f -- "$_stage"
      say "无法把属主还原为 $_owner(需要 root)⇒ 放弃写入 $_dst" >&2
      return 1
    fi
  fi
  mv -f -- "$_stage" "$_dst"
  return 0
}

# ---------- --rollback: 同时还原 authorized_keys 与守卫脚本 ----------
if [ "$MODE" = "rollback" ]; then
  LATEST=""
  LATEST="$(latest_backup "$DIR/$BASE")" || {
    say "找不到可回滚的 authorized_keys 备份($DIR/$BASE.bak-<时间戳>)" >&2
    exit 3
  }
  cp -p -- "$LATEST" "$NEWFILE"
  install_atomic "$NEWFILE" "$TARGET_FILE" 600 || exit 3
  say "已从备份恢复 authorized_keys: $LATEST"

  GUARD_BACKUP=""
  GUARD_BACKUP="$(latest_backup "$GUARD_FILE")" || GUARD_BACKUP=""
  if [ -n "$GUARD_BACKUP" ]; then
    install_atomic "$GUARD_BACKUP" "$GUARD_FILE" 0755 || exit 3
    say "已从备份恢复守卫脚本: $GUARD_BACKUP"
  elif [ -f "$GUARD_FILE" ]; then
    rm -f -- "$GUARD_FILE"
    say "守卫脚本原本不存在 ⇒ 已删除: $GUARD_FILE"
  else
    say "守卫脚本本就不存在, 无需还原"
  fi
  say "  目标: $TARGET_FILE"
  exit 0
fi

# ---------- 守卫脚本是否已就位 ----------
guard_state() {
  # 输出 OK / 缺失 / 不可执行 / 与真源不一致
  if [ ! -f "$GUARD_FILE" ]; then printf '缺失'; return 0; fi
  if [ ! -x "$GUARD_FILE" ]; then printf '不可执行'; return 0; fi
  if [ -n "$GUARD_SRC" ] && [ -f "$GUARD_SRC" ] && ! cmp -s -- "$GUARD_SRC" "$GUARD_FILE"; then
    printf '与真源不一致'
    return 0
  fi
  printf 'OK'
}

# ---------- 算出加固后的内容(先算, 失败则一个字节都不写) ----------
RC=0
AK_MODE=transform AK_KEY_ID="$KEY_ID" AK_ALLOW_FROM="$ALLOW_FROM" AK_GUARD_CMD="$GUARD_FILE" \
  AK_TOTAL="$TOTAL_RECORDS" AK_FINAL_NL="$FINAL_NL" \
  awk "$AWK_PROG" "$TARGET_FILE" > "$NEWFILE" || RC=$?
if [ "$RC" -ne 0 ]; then
  say "定位/改写失败 ⇒ 原文件未做任何修改" >&2
  exit 3
fi

AK_DRIFT=0
if cmp -s -- "$TARGET_FILE" "$NEWFILE"; then
  AK_OK=1
else
  AK_OK=0
  AK_DRIFT=1
fi
GUARD_STATE="$(guard_state)"
if [ "$GUARD_STATE" != "OK" ]; then AK_DRIFT=1; fi

# ---------- --check: 报两项漂移 ----------
if [ "$MODE" = "check" ]; then
  say "守卫脚本  $GUARD_FILE"
  if [ "$GUARD_STATE" = "OK" ]; then
    say "  状态: OK(0755, 与真源一致)"
  else
    say "  状态: $GUARD_STATE"
  fi
  say "authorized_keys  $TARGET_FILE"
  if [ "$AK_OK" -eq 1 ]; then
    say "  状态: OK(目标行已是 restrict + 强制命令 + from= 纵深防御)"
  else
    say "  状态: 漂移(下面是差异, --apply 才会写):"
    diff -u "$TARGET_FILE" "$NEWFILE" \
      | sed -e "1s|^--- .*|--- $TARGET_FILE|" -e "2s|^+++ .*|+++ $TARGET_FILE (加固后)|" || true
  fi
  if [ "$AK_DRIFT" -ne 0 ]; then exit 1; fi
  say "OK   无漂移"
  exit 0
fi

# ---------- --apply: 先下发守卫脚本 → 再改 authorized_keys ----------
if ! command -v ssh-keygen >/dev/null 2>&1; then
  say "找不到 ssh-keygen ⇒ 无法校验公钥, 拒绝写入" >&2
  exit 3
fi

# ① 守卫脚本: 幂等下发(已就位且与真源一致 ⇒ 不备份、不改文件)
if [ "$GUARD_STATE" = "OK" ]; then
  say "守卫脚本已就位 $GUARD_FILE(与真源一致, 不重复下发)"
else
  if [ ! -f "$GUARD_SRC" ]; then say "找不到守卫脚本真源: $GUARD_SRC" >&2; exit 3; fi
  GUARD_BACKUP=""
  if [ -f "$GUARD_FILE" ]; then
    GUARD_BACKUP="$(new_backup_path "$GUARD_FILE")" || { say "守卫脚本备份名反复冲突, 放弃" >&2; exit 3; }
    cp -p -- "$GUARD_FILE" "$GUARD_BACKUP"
    say "已备份守卫脚本 $GUARD_BACKUP"
  fi
  install_atomic "$GUARD_SRC" "$GUARD_FILE" 0755 || exit 3
  say "已下发守卫脚本 $GUARD_FILE(0755, 原子写)"
fi

# ② authorized_keys: 备份 → 原子替换 → 逐行校验公钥
if [ "$AK_OK" -eq 1 ]; then
  say "幂等 $KEY_ID 已合规 ⇒ 未产生新备份, 文件未改动"
  exit 0
fi

BACKUP=""
BACKUP="$(new_backup_path "$DIR/$BASE")" || { say "备份名反复冲突, 放弃" >&2; exit 3; }
cp -p -- "$TARGET_FILE" "$BACKUP"
say "已备份 $BACKUP"

ORIG_OWNER="$(file_owner "$TARGET_FILE")"
ORIG_GROUP="$(file_group "$TARGET_FILE")"
ORIG_MODE="$(file_mode "$TARGET_FILE")"

install_atomic "$NEWFILE" "$TARGET_FILE" 600 || exit 3

# 逐行用 ssh-keygen 校验公钥可解析。
# ⚠ ssh-keygen -l -f 对**整份文件**里的坏行是静默跳过并返回 0 ⇒ 必须一行一个文件地验。
MATFILE="$TMPDIR_LOCAL/keys.txt"
ONETMP="$TMPDIR_LOCAL/one.pub"
AK_MODE=extract AK_KEY_ID="$KEY_ID" AK_ALLOW_FROM="$ALLOW_FROM" AK_GUARD_CMD="$GUARD_FILE" \
  awk "$AWK_PROG" "$TARGET_FILE" > "$MATFILE"
BAD=0
N=0
while IFS= read -r KEYLINE; do
  N=$((N + 1))
  printf '%s\n' "$KEYLINE" > "$ONETMP"
  if ! ssh-keygen -l -f "$ONETMP" >/dev/null 2>&1; then
    say "第 $N 行公钥无法解析: $KEYLINE" >&2
    BAD=1
    break
  fi
done < "$MATFILE"
if [ "$BAD" -ne 0 ]; then
  say "校验失败 ⇒ 从备份回滚" >&2
  cp -p -- "$BACKUP" "$TARGET_FILE"
  exit 3
fi

say "已加固 $TARGET_FILE"
say "  key-id: $KEY_ID   allow-from: $ALLOW_FROM"
say "  选项: restrict,command=\"$GUARD_FILE\",from=\"$ALLOW_FROM\"(本机 sshd 不强制 from=, 真正的控制是 restrict+command=)"
say "  权限 600, 属主 $ORIG_OWNER:$ORIG_GROUP(原 $ORIG_MODE), 已校验 $N 行公钥"
say "  备份: $BACKUP"
say "  回滚: scripts/harden_unit_mac04_authorized_keys.sh --rollback --key-id $KEY_ID --allow-from $ALLOW_FROM --host <host>"
