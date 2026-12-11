#!/bin/bash
# 部署 fleet-gateway 配置到 unit-net-01 —— 不需要 sudo，不需要人。
#
# 依赖 net-01 上已安装的自助重载器（deploy/net01/install.sh，一次性）：
#   /home/ops/gateway/fleet-gateway.conf    <- 本脚本写入（ops 可写）
#   fleet-gateway-reload.timer              <- root 每分钟校验并重载，失败自动回滚
#
# 用法:
#   tools/deploy-gateway.sh            # 部署并等待生效
#   tools/deploy-gateway.sh --status   # 只看状态
#   tools/deploy-gateway.sh --rollback # 回滚到 last-good

set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NET=ops@100.127.82.84
STAGED=/home/ops/gateway/fleet-gateway.conf
SRC="$REPO/config/fleet-gateway.conf"
TIMEOUT=${DEPLOY_TIMEOUT:-150}

sha() { sha256sum "$1" 2>/dev/null | cut -d' ' -f1; }

remote() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$NET" "$@"; }

case "${1:-}" in
    --status)
        remote '/usr/local/sbin/fleet-gateway-reload --status' || \
            remote 'echo "重载器未安装，请先: sudo bash ~/gateway/install.sh"'
        exit 0 ;;
    --rollback)
        remote 'sudo -n /usr/local/sbin/fleet-gateway-reload --rollback' 2>/dev/null || {
            echo "回滚需要 root：ssh $NET 'sudo /usr/local/sbin/fleet-gateway-reload --rollback'" >&2
            exit 1; }
        exit 0 ;;
esac

[[ -f "$SRC" ]] || { echo "[FAIL] 缺少 $SRC" >&2; exit 2; }
WANT=$(sha "$SRC")

if ! remote 'test -f '"$STAGED" 2>/dev/null; then
    echo "[FAIL] net-01 没有 $STAGED —— 请先一次性安装：" >&2
    echo "       ssh $NET 'sudo bash ~/gateway/install.sh'" >&2
    exit 3
fi

echo "1) 上传配置（$WANT 前 12 位）"
scp -q -o BatchMode=yes -o ConnectTimeout=10 "$SRC" "$NET:$STAGED" || {
    echo "[FAIL] 上传失败" >&2; exit 4; }

GOT=$(remote "sha256sum $STAGED | cut -d' ' -f1")
[[ "$GOT" == "$WANT" ]] || { echo "[FAIL] 上传后校验和不符: $GOT" >&2; exit 5; }
echo "   已上传，等待重载器（最长 ${TIMEOUT}s）"

echo "2) 等待生效"
for ((i = 0; i < TIMEOUT / 5; i++)); do
    APPLIED=$(remote "cat /var/lib/fleet-gateway/last-applied.sha256 2>/dev/null" 2>/dev/null || true)
    NGX=$(remote "systemctl is-active nginx 2>/dev/null" 2>/dev/null || true)
    if [[ "$APPLIED" == "$WANT" && "$NGX" == "active" ]]; then
        echo "   [OK] 已生效（nginx active）"
        remote '/usr/local/sbin/fleet-gateway-reload --status' 2>/dev/null | sed -n '1,6p'
        exit 0
    fi
    sleep 5
done

echo "[FAIL] ${TIMEOUT}s 内未生效 —— 很可能是新配置校验失败被拒（安全行为：nginx 仍跑旧配置）" >&2
remote '/usr/local/sbin/fleet-gateway-reload --status' 2>/dev/null | tail -12 >&2
exit 6
