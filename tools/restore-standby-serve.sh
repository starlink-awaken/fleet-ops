#!/bin/bash
# 从备份恢复 unit-mac-04 的 tailscale serve 配置
#
# ⚠⚠ 历史快照（2026-12-17 标注，属主裁定 P1）⚠⚠
#   本脚本是 2026-12-14 的一次性运维快照（对应当时的 /tmp/serve-backup.json），
#   当时观测栈五件套 + ops-console 还在 unit-mac-04 上以 VIP 发布。
#   2026-12-15 观测栈主实例迁至 genesis-obs-01（unit-ops-02），下列 6 条 VIP 已
#   陈旧，2026-12-17 从本脚本列表删除：
#     svc:genesis-alert-sink / svc:genesis-alertmanager / svc:genesis-grafana
#     svc:genesis-loki / svc:genesis-prometheus / svc:ops-console
#   照旧快照重发会与 genesis-obs-01 主实例重名冲突（如 svc:genesis-grafana）。
#   ⇒ 恢复 unit-mac-04 的 serve 请优先用注册表驱动的工具：
#       python3 tools/apply_tailscale_services.py --check   # 只比对
#       python3 tools/apply_tailscale_services.py --apply   # 下发
#   本脚本仅在「确认 serve 异常且注册表工具不可用」时使用，且必须交互确认或显式 --yes。
#
# ## 背景（2026-12-14）
# 备用机的 `OperatorUser = None` ⇒ serve 配置能写能读，但 tailscaled
# **不真的创建监听**。修复路径：
#   1 `tailscale set --operator=xiamingxing`
#   2 `serve reset`（清掉所有失效配置）
#   3 **逐条重新下发**（此时才真正监听）
# ⇒ 本脚本做第 3 步。reset 会清空全部服务，所以必须恢复完整。
#
# 用法：bash tools/restore-standby-serve.sh [--dry-run] [--yes]

set -uo pipefail
STB="xiamingxing@100.106.3.109"
TS="/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock"
DRY=0
YES=0
for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY=1 ;;
        --yes) YES=1 ;;
        -h|--help) echo "用法：bash tools/restore-standby-serve.sh [--dry-run] [--yes]"; exit 0 ;;
        *) echo "未知参数: $arg" >&2; exit 2 ;;
    esac
done

# service|port|backend —— 仅保留 2026-12-17 实测仍有效、且不与 genesis-obs-01 冲突的 4 条
# （原 10 条中 6 条陈旧 VIP 已于 2026-12-17 删除，见文件头说明）
SERVICES='
svc:cockpit|80|http://127.0.0.1:8090
svc:genesis-metrics-exporter|9100|http://127.0.0.1:9100
svc:kos|80|http://127.0.0.1:8766
svc:omlx-gateway|80|http://127.0.0.1:4000
'

# ── 执行前确认（2026-12-17 加，属主裁定 P1）────────────────────────────
if [ "$DRY" -eq 0 ] && [ "$YES" -eq 0 ]; then
    if [ -t 0 ]; then
        echo "⚠ 历史快照脚本：将向 $STB 重发以下 VIP："
        printf '%s\n' "$SERVICES" | sed '/^$/d' | sed 's/^/    /'
        read -r -p "确认继续？输入 yes 继续: " ANSWER
        if [ "$ANSWER" != "yes" ]; then
            echo "已取消（未改动任何 serve）"
            exit 1
        fi
    else
        echo "拒绝执行：非交互环境必须显式传 --yes（这是历史快照脚本，先核对 unit-mac-04 serve 现况）" >&2
        exit 1
    fi
fi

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
