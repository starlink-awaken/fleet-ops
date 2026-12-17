#!/bin/bash
# X99 阶段2 冷备同步：unit-mac-02 SHAREDMODEL(源只读) → X99 14TB → unit-nas-01
#
# 背景（2026-12-17 实测）：三机之间【无互信 SSH】（u02↛X99, X99↛NAS 均 publickey denied）。
#   故采用【MBP 编排 tar-over-ssh 流式同步】：数据从源机 tar 出，经 MBP stdout/stdin 中转，
#   直接流入目标机 tar 解包 —— 数据不落 MBP 磁盘，无需改任何节点的 authorized_keys。
#   LAN 优先：u02=192.168.77.200, X99=192.168.77.239, NAS=192.168.77.235，实测 ~90MB/s。
#
# 约束（呈报件 X99-ADMISSION-SIGNOFF-REQUEST §四/§五 + SPEC §1.4）：
#   - 源端只读单向；失败即停，不回滚阶段1，温备主库不受影响；
#   - AppleDouble ._* 在目标端清理，校验按大小(du -sm)而非文件数；
#   - 幂等：目标已存在且大小一致 ⇒ 跳过；
#   - append-only 日志到 evidence/model-fleet/x99-cold-sync-*.log；
#   - 1TB NVMe 故障盘仍隔离、不在 X99 跑推理、不接生产 VM。
#
# 用法：
#   x99-cold-sync.sh --list              # 列出待同步模型(源清单)
#   x99-cold-sync.sh --one <rel>         # 只同步一个模型(测试用)
#   x99-cold-sync.sh --all               # 全量同步(默认 dry-run 需 --apply)
#   x99-cold-sync.sh --all --apply       # 真实写入
#   x99-cold-sync.sh --verify            # 逐模型按大小校验(三端)
set -u

MBP_KEY="$HOME/.ssh/id_ed25519_um870"
U02="xiamingxing@192.168.77.200"
X99="root@192.168.77.239"
NAS="xiamingxing@192.168.77.235"
SRC_ROOT="/Volumes/SHAREDMODEL/lmstudio"
X99_ROOT="/mnt/x99-cold-archive/model-fleet-cold"
NAS_ROOT="/mnt/@usb/sdb/model-fleet-cold"
EVID="/Users/xiamingxing/Project/fleet-ops/evidence/model-fleet"
LOG="$EVID/x99-cold-sync-$(date -u +%Y%m%d).log"
mkdir -p "$EVID"

SSH_U02="ssh -o BatchMode=yes -o ConnectTimeout=10 -F /dev/null -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $U02"
SSH_X99="ssh -o BatchMode=yes -o ConnectTimeout=12 -i $MBP_KEY -F /dev/null -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $X99"
SSH_NAS="ssh -o BatchMode=yes -o ConnectTimeout=10 -F /dev/null -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $NAS"

log() { local m="$1"; echo "$(date -u +%H:%M:%SZ) $m" | tee -a "$LOG"; }

# 源端模型清单：mindepth2/maxdepth2 目录，排除 .hf-cache 与 AppleDouble，排除残缺占位(<10MB)
list_models() {
  $SSH_U02 "cd $SRC_ROOT && for d in \$(find . -mindepth 2 -maxdepth 2 -type d ! -path './.hf-cache/*' ! -name '._*'); do s=\$(du -sm \"\$d\" 2>/dev/null | cut -f1); [ \"\${s:-0}\" -ge 10 ] && echo \"\${d#./}|\$s\"; done | sort" 2>/dev/null
}

# 清理 AppleDouble（在目标端）
clean_apple() {
  local host_ssh="$1" root="$2" rel="$3"
  $host_ssh "find '$root/$rel' -name '._*' -delete 2>/dev/null; echo done" >/dev/null 2>&1
}

# 校验大小：返回 "src|x99|nas"
check_sizes() {
  local rel="$1"
  local s x n
  s=$($SSH_U02 "du -sm '$SRC_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  x=$($SSH_X99 "du -sm '$X99_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  n=$($SSH_NAS "du -sm '$NAS_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  echo "${s:-0}|${x:-0}|${n:-0}"
}

# 同步单模型到 X99（MBP 编排 tar 流，u02→X99），幂等
sync_to_x99() {
  local rel="$1"
  local pub="${rel%%/*}" model="${rel#*/}"
  local cur
  cur=$($SSH_X99 "du -sm '$X99_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  local src_sz
  src_sz=$($SSH_U02 "du -sm '$SRC_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  if [ "${cur:-0}" -ge "$src_sz" ] 2>/dev/null && [ "${cur:-0}" -gt 0 ]; then
    log "SKIP x99 $rel (exists ${cur}MB >= src ${src_sz}MB)"
    return 0
  fi
  log "COPY x99 $rel (src ${src_sz}MB)"
  $SSH_X99 "mkdir -p '$X99_ROOT/$pub'" >/dev/null 2>&1
  # tar 流：u02 stdout → MBP → X99 stdin；stderr 丢弃 libarchive xattr 噪音
  $SSH_U02 "cd '$SRC_ROOT/$pub' && tar cf - '$model' 2>/dev/null" 2>/dev/null | \
    $SSH_X99 "cd '$X99_ROOT/$pub' && tar xf - 2>/dev/null && echo OK" 2>/dev/null
  local rc=${PIPESTATUS[1]}
  if [ "$rc" -ne 0 ]; then log "FAIL x99 $rel (tar rc=$rc)"; return 1; fi
  clean_apple "$SSH_X99" "$X99_ROOT" "$rel"
  local dst_sz
  dst_sz=$($SSH_X99 "du -sm '$X99_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  local tol=$(( src_sz * 1 / 100 + 8 ))
  if [ "${dst_sz:-0}" -ge $(( src_sz - tol )) ]; then
    log "OK x99 $rel (src ${src_sz}MB / x99 ${dst_sz}MB)"
    return 0
  else
    log "MISMATCH x99 $rel (src ${src_sz}MB / x99 ${dst_sz}MB)"
    return 1
  fi
}

# 同步单模型到 NAS（MBP 编排 tar 流，X99→NAS），幂等；源用 X99（已落盘），保持单向瀑布
sync_to_nas() {
  local rel="$1"
  local pub="${rel%%/*}" model="${rel#*/}"
  local cur
  cur=$($SSH_NAS "du -sm '$NAS_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  local src_sz
  src_sz=$($SSH_X99 "du -sm '$X99_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  [ "${src_sz:-0}" -eq 0 ] && { log "SKIP nas $rel (x99 source missing)"; return 1; }
  if [ "${cur:-0}" -ge "$src_sz" ] 2>/dev/null && [ "${cur:-0}" -gt 0 ]; then
    log "SKIP nas $rel (exists ${cur}MB >= x99 ${src_sz}MB)"
    return 0
  fi
  log "COPY nas $rel (x99 ${src_sz}MB)"
  $SSH_NAS "mkdir -p '$NAS_ROOT/$pub'" >/dev/null 2>&1
  $SSH_X99 "cd '$X99_ROOT/$pub' && tar cf - '$model' 2>/dev/null" 2>/dev/null | \
    $SSH_NAS "cd '$NAS_ROOT/$pub' && tar xf - 2>/dev/null && echo OK" 2>/dev/null
  local rc=${PIPESTATUS[1]}
  if [ "$rc" -ne 0 ]; then log "FAIL nas $rel (tar rc=$rc)"; return 1; fi
  clean_apple "$SSH_NAS" "$NAS_ROOT" "$rel"
  local dst_sz
  dst_sz=$($SSH_NAS "du -sm '$NAS_ROOT/$rel' 2>/dev/null | cut -f1" 2>/dev/null)
  local tol=$(( src_sz * 1 / 100 + 8 ))
  if [ "${dst_sz:-0}" -ge $(( src_sz - tol )) ]; then
    log "OK nas $rel (x99 ${src_sz}MB / nas ${dst_sz}MB)"
    return 0
  else
    log "MISMATCH nas $rel (x99 ${src_sz}MB / nas ${dst_sz}MB)"
    return 1
  fi
}

mode="${1:---help}"; shift 2>/dev/null || true
apply=0
one=""
for a in "$@"; do [ "$a" = "--apply" ] && apply=1; done
[ "${1:-}" != "" ] && [ "${mode}" = "--one" ] && one="$1"

case "$mode" in
  --list)
    echo "rel|MB"
    list_models
    ;;
  --one)
    [ -z "$one" ] && { echo "用法: $0 --one <rel> [--apply]"; exit 2; }
    if [ "$apply" -eq 1 ]; then
      sync_to_x99 "$one" && sync_to_nas "$one"
      log "one-done $one"
    else
      echo "DRY-RUN（加 --apply 才写入）:"; check_sizes "$one"
    fi
    ;;
  --all)
    models=$(list_models)
    cnt=$(echo "$models" | /usr/bin/grep -c '|' || echo 0)
    log "=== START all models=$cnt apply=$apply ==="
    ok=0; fail=0
    while IFS='|' read -r rel sz; do
      [ -z "$rel" ] && continue
      if [ "$apply" -eq 1 ]; then
        if sync_to_x99 "$rel" && sync_to_nas "$rel"; then ok=$((ok+1)); else fail=$((fail+1)); fi
      else
        echo "plan $rel (${sz}MB)"
      fi
    done <<< "$models"
    log "=== DONE ok=$ok fail=$fail ==="
    ;;
  --verify)
    models=$(list_models)
    bad=0; total=0
    while IFS='|' read -r rel sz; do
      [ -z "$rel" ] && continue
      total=$((total+1))
      sizes=$(check_sizes "$rel")
      IFS='|' read -r s x n <<< "$sizes"
      tol=$(( s * 1 / 100 + 8 ))
      if [ "$x" -ge $(( s - tol )) ] 2>/dev/null && [ "$n" -ge $(( s - tol )) ] 2>/dev/null; then
        echo "OK   $rel (src=$s x99=$x nas=$n)"
      else
        echo "FAIL $rel (src=$s x99=$x nas=$n)"; bad=$((bad+1))
      fi
    done <<< "$models"
    echo "=== VERIFY total=$total bad=$bad ==="
    ;;
  *)
    echo "用法: $0 {--list|--one <rel>|--all|--verify} [--apply]"; exit 2
    ;;
esac
