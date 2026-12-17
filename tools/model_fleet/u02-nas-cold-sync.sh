#!/bin/bash
# u02→NAS 冷备同步（创造者 2026-12-17 裁定：冷备直接落 NAS 外置盘，链路最短）
#
# 背景：四层体系里冷备本就是 unit-nas-01:/mnt/@usb/sdb（13T USB 盘）。
#   X99 阶段2原呈报件设计 u02→X99→NAS 多一跳，经创造者裁定改为直接 u02→NAS。
#   X99 保持受限准入宿主（阶段1成果不动），不承担冷备中转。
#
# 三机无互信 SSH（u02↛NAS）⇒ MBP 编排 tar-over-ssh 流：u02 stdout → MBP → NAS stdin，
#   数据不落 MBP 磁盘，不改任何节点 authorized_keys。LAN 优先（192.168.77.x，实测 ~90MB/s）。
#
# 约束：源只读单向；失败即停；AppleDouble ._* 在目标端清理；按大小(du -sm)校验；幂等跳过；
#   append-only 日志到 evidence/model-fleet/u02-nas-cold-sync-*.log。
#
# 用法：
#   u02-nas-cold-sync.sh --list
#   u02-nas-cold-sync.sh --one <rel> [--apply]
#   u02-nas-cold-sync.sh --all [--apply]
#   u02-nas-cold-sync.sh --verify
set -u

MBP_KEY="$HOME/.ssh/id_ed25519_um870"
U02="xiamingxing@192.168.77.200"
NAS="xiamingxing@192.168.77.235"
SRC_ROOT="/Volumes/SHAREDMODEL/lmstudio"
NAS_ROOT="/mnt/@usb/sdb/model-fleet-cold"
EVID="/Users/xiamingxing/Project/fleet-ops/evidence/model-fleet"
LOG="$EVID/u02-nas-cold-sync-$(date -u +%Y%m%d).log"
mkdir -p "$EVID"

# ⚠ 必须加 -n：while-read 循环里 SSH 会吃 here-string stdin ⇒ 循环提前结束（实测）
SSH_U02="ssh -n -o BatchMode=yes -o ConnectTimeout=10 -F /dev/null -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $U02"
SSH_NAS="ssh -n -o BatchMode=yes -o ConnectTimeout=10 -F /dev/null -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $NAS"

log() { echo "$(date -u +%H:%M:%SZ) $1" | tee -a "$LOG"; }

list_models() {
  $SSH_U02 "cd $SRC_ROOT && for d in \$(find . -mindepth 2 -maxdepth 2 -type d ! -path './.hf-cache/*' ! -name '._*'); do s=\$(du -sm \"\$d\" 2>/dev/null | cut -f1); [ \"\${s:-0}\" -ge 10 ] && echo \"\${d#./}|\$s\"; done | sort" 2>/dev/null
}

clean_apple() {
  $SSH_NAS "find '$NAS_ROOT/$1' -name '._*' -delete 2>/dev/null; echo done" >/dev/null 2>&1
}

check_sizes() {
  local rel="$1" s n
  s=$($SSH_U02 "du -sm '$SRC_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  n=$($SSH_NAS "du -sm '$NAS_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  echo "${s:-0}|${n:-0}"
}

sync_one() {
  local rel="$1" pub="${rel%%/*}" model="${rel#*/}"
  local cur src_sz
  cur=$($SSH_NAS "du -sm '$NAS_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  src_sz=$($SSH_U02 "du -sm '$SRC_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  if [ "${cur:-0}" -ge "$src_sz" ] 2>/dev/null && [ "${cur:-0}" -gt 0 ]; then
    log "SKIP $rel (exists ${cur}MB >= src ${src_sz}MB)"; return 0
  fi
  log "COPY $rel (src ${src_sz}MB)"
  $SSH_NAS "mkdir -p '$NAS_ROOT/$pub'" >/dev/null 2>&1
  $SSH_U02 "cd '$SRC_ROOT/$pub' && tar cf - '$model' 2>/dev/null" 2>/dev/null | \
    $SSH_NAS "cd '$NAS_ROOT/$pub' && tar xf - 2>/dev/null && echo OK" 2>/dev/null
  local rc=${PIPESTATUS[1]}
  if [ "$rc" -ne 0 ]; then log "FAIL $rel (tar rc=$rc)"; return 1; fi
  clean_apple "$rel"
  local dst_sz tol=$(( src_sz * 1 / 100 + 8 ))
  dst_sz=$($SSH_NAS "du -sm '$NAS_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  if [ "${dst_sz:-0}" -ge $(( src_sz - tol )) ]; then
    log "OK $rel (src ${src_sz}MB / nas ${dst_sz}MB)"; return 0
  else
    log "MISMATCH $rel (src ${src_sz}MB / nas ${dst_sz}MB)"; return 1
  fi
}

mode="${1:---help}"; shift 2>/dev/null || true
apply=0; one=""
for a in "$@"; do [ "$a" = "--apply" ] && apply=1; done
[ "${mode}" = "--one" ] && [ "${1:-}" != "" ] && one="$1"

case "$mode" in
  --list) echo "rel|MB"; list_models ;;
  --one)
    [ -z "$one" ] && { echo "用法: $0 --one <rel> [--apply]"; exit 2; }
    if [ "$apply" -eq 1 ]; then sync_one "$one"; log "one-done $one"; else echo "DRY-RUN:"; check_sizes "$one"; fi ;;
  --all)
    local_models=$(list_models)
    log "=== START $(echo "$local_models" | grep -c '|') models apply=$apply ==="
    ok=0; fail=0
    while IFS='|' read -r rel sz <&3; do
      [ -z "$rel" ] && continue
      if [ "$apply" -eq 1 ]; then
        if sync_one "$rel"; then ok=$((ok+1)); else fail=$((fail+1)); fi
      else echo "plan $rel (${sz}MB)"; fi
    done 3<<< "$local_models"
    log "=== DONE ok=$ok fail=$fail ===" ;;
  --verify)
    local_models=$(list_models); bad=0; total=0
    while IFS='|' read -r rel sz <&3; do
      [ -z "$rel" ] && continue; total=$((total+1))
      sizes=$(check_sizes "$rel"); IFS='|' read -r s n <<< "$sizes"
      tol=$(( s * 1 / 100 + 8 ))
      if [ "$n" -ge $(( s - tol )) ] 2>/dev/null; then echo "OK   $rel (src=$s nas=$n)"; else echo "FAIL $rel (src=$s nas=$n)"; bad=$((bad+1)); fi
    done 3<<< "$local_models"
    echo "=== VERIFY total=$total bad=$bad ===" ;;
  *) echo "用法: $0 {--list|--one <rel>|--all|--verify} [--apply]"; exit 2 ;;
esac
