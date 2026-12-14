#!/bin/bash
# 从备份恢复 unit-mac-04 的 tailscale serve 配置
#
# ## 背景（2026-12-14）
# 备用机的 `OperatorUser = None` ⇒ serve 配置能写能读，但 tailscaled
# **不真的创建监听**。修复路径：
#   1 `tailscale set --operator=xiamingxing`
#   2 `serve reset`（清掉所有失效配置）
#   3 **逐条重新下发**（此时才真正监听）
# ⇒ 本脚本做第 3 步。reset 会清空全部服务，所以必须恢复完整。
#
# 用法：bash tools/restore-standby-serve.sh [--dry-run]

set -uo pipefail
STB="xiamingxing@100.106.3.109"
TS="/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock"
DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1

# service|port|backend —— 与 /tmp/serve-backup.json 一一对应
SERVICES='
svc:cockpit|80|http://127.0.0.1:8090
svc:genesis-alert-sink|9099|http://127.0.0.1:9099
svc:genesis-alertmanager|9093|http://127.0.0.1:9093
svc:genesis-grafana|3000|http://127.0.0.1:3000
svc:genesis-loki|3100|http://127.0.0.1:3100
svc:genesis-metrics-exporter|9100|http://127.0.0.1:9100
svc:genesis-prometheus|9090|http://127.0.0.1:9090
svc:kos|80|http://127.0.0.1:8766
svc:omlx-gateway|80|http://127.0.0.1:4000
svc:ops-console|80|http://127.0.0.1:18634
'

echo "=== 恢复 serve 配置（dry=$DRY）==="
# 先清掉刚才的测试配置（unit-mac-04:3000 那条不是 VIP）
if [ "$DRY" -eq 0 ]; then
    ssh -o BatchMode=yes "$STB" "$TS serve --http=3000 off 2>/dev/null" || true
fi

# ⚠ 必须用 here-string 而非管道：`... | while read` 时 ssh 会吞掉 stdin，
#   导致循环只跑第一条就结束（实测踩到）。
while IFS='|' read -r svc port backend; do
    [ -z "$svc" ] && continue
    printf "  %-30s :%-5s -> %s  " "$svc" "$port" "$backend"
    if [ "$DRY" -eq 1 ]; then echo "(dry)"; continue; fi
    # ⚠ 不用 `| head -2`：head 提前关闭管道会让 ssh 收到 SIGPIPE，
    #   在 `set -o pipefail` 下使整条命令非零、循环提前结束（实测只跑 1 条）。
    OUT=$(ssh -o BatchMode=yes "$STB" \
        "$TS serve --service=$svc --bg --http=$port $backend 2>&1" 2>&1)
    if printf '%s' "$OUT" | grep -qi "available within\|already\|Available"; then
        echo "OK"
    else
        echo "见输出: $(printf '%s' "$OUT" | sed -n '1p')"
    fi
done <<< "$SERVICES"

echo
echo "=== 验证监听 ==="
if [ "$DRY" -eq 0 ]; then
    ssh -o BatchMode=yes "$STB" \
        "netstat -an 2>/dev/null | grep '100.106.3.109\.' | grep LISTEN | awk '{print \"  \"\$4}' | head -14"
fi
