#!/bin/bash
# 把 standby 采集公钥追加到各机的 authorized_keys（F4 接班前置）
#
# 背景：unit-mac-04 作为备用中枢，没有 SSH 私钥 ⇒ 主中枢故障时无法自采，
#      只能读旧快照 ⇒「SLO 与恢复责任成立」这一 L4 要素不成立。
#
# 设计（按 SERVICE-OPS 的纪律）：
#   1. **独立 key**，不复用主中枢私钥 —— 可单独吊销（删一行即可），故障域隔离；
#   2. 幂等：已存在则不重复追加；
#   3. **先备份** authorized_keys，回执里记录备份路径；
#   4. 只追加、不覆盖；只碰 authorized_keys，不动其他文件；
#   5. 逐台报告结果，失败不中断（汇总在末尾）。
#
# 用法：
#   bash tools/distribute-standby-key.sh            # 干跑：只报告会改哪些
#   bash tools/distribute-standby-key.sh --apply    # 实际执行
#   bash tools/distribute-standby-key.sh --revoke   # 从各机移除该 key（可逆）

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KEYMARK="standby-collector@unit-mac-04"
PUB_FILE="${STANDBY_PUB:-/tmp/standby.pub}"
MODE=plan
[[ "${1:-}" == "--apply"  ]] && MODE=apply
[[ "${1:-}" == "--revoke" ]] && MODE=revoke

[ -f "$PUB_FILE" ] || { echo "[FAIL] 缺少公钥文件 $PUB_FILE" >&2; exit 2; }
PUB=$(tr -d '\n' < "$PUB_FILE")
[ -n "$PUB" ] || { echo "[FAIL] 公钥为空" >&2; exit 2; }

# 目标清单：从 inventory 取（与采集器同源，避免两份名单）
LIST=$(python3 - "$REPO" <<'PY'
import sys, tomllib, pathlib
repo = pathlib.Path(sys.argv[1])
d = tomllib.loads((repo/"inventory"/"hosts.toml").read_text(encoding="utf-8"))
for h in d.get("host", []):
    if h.get("status") in ("retired", "proposed", "unregistered"):
        continue
    ip, user, cid = h.get("tailnet_ip"), h.get("ssh_user"), h.get("id")
    if not ip:
        continue
    print(f"{cid}\t{user or ''}\t{ip}")
PY
)

total=0; ok=0; added=0; skipped=0; failed=0
declare -a FAILED_LIST=()

while IFS=$'\t' read -r cid user ip <&3; do
    [ -z "$cid" ] && continue
    total=$((total+1))
    dest="$ip"; [ -n "$user" ] && dest="$user@$ip"

    # 探测是否已有该 key
    have=$(ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=8 "$dest" \
           "grep -cF '$KEYMARK' ~/.ssh/authorized_keys 2>/dev/null || true" 2>/dev/null | tr -d '[:space:]')
    if [ "$have" = "" ]; then
        failed=$((failed+1)); FAILED_LIST+=("$cid(不可达)"); continue
    fi

    if [ "$MODE" = revoke ]; then
        if [ "$have" -gt 0 ] 2>/dev/null; then
            if ssh -o BatchMode=yes -o ConnectTimeout=10 "$dest" \
               "cp ~/.ssh/authorized_keys ~/.ssh/authorized_keys.bak-revoke-\$(date +%s); \
                grep -vF '$KEYMARK' ~/.ssh/authorized_keys > /tmp/ak.new && \
                mv /tmp/ak.new ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys" 2>/dev/null; then
                echo "  [REVOKED] $cid"; ok=$((ok+1))
            else
                failed=$((failed+1)); FAILED_LIST+=("$cid(revoke失败)")
            fi
        else
            skipped=$((skipped+1))
        fi
        continue
    fi

    if [ "$have" -gt 0 ] 2>/dev/null; then
        skipped=$((skipped+1)); continue
    fi

    if [ "$MODE" = plan ]; then
        echo "  [WOULD-ADD] $cid ($dest)"; added=$((added+1)); continue
    fi

    # SC2337: pipefail 下 `ssh | tail | grep -q` 的 grep 提前退出会让 ssh/tail 收到
    # SIGPIPE(141) ⇒ 整个管道判失败, 明明加成功了却报 [FAIL]。先收全量再判断。
    _key_count=$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$dest" \
       "mkdir -p ~/.ssh && chmod 700 ~/.ssh && \
        cp ~/.ssh/authorized_keys ~/.ssh/authorized_keys.bak-standby-\$(date +%Y%m%d-%H%M%S) 2>/dev/null; \
        printf '%s\n' '$PUB' >> ~/.ssh/authorized_keys && \
        chmod 600 ~/.ssh/authorized_keys && \
        grep -cF '$KEYMARK' ~/.ssh/authorized_keys" 2>/dev/null | tail -1)
    if grep -q '^[1-9]' <<<"$_key_count"; then
        echo "  [ADDED] $cid"; ok=$((ok+1)); added=$((added+1))
    else
        echo "  [FAIL]  $cid"; failed=$((failed+1)); FAILED_LIST+=("$cid")
    fi
done 3<<< "$LIST"

echo
echo "=== 汇总（模式=$MODE）==="
echo "  目标=$total  已加=$added  已存在=$skipped  失败=$failed"
[ ${#FAILED_LIST[@]} -gt 0 ] && echo "  失败清单: ${FAILED_LIST[*]}"
echo
echo "回滚：bash $0 --revoke"
[ "$MODE" = plan ] && echo "（当前是干跑；加 --apply 才真正执行）"
exit 0
