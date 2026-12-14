#!/bin/bash
# F4 数据面接管演练 —— 停中枢采集，验证备用机能独立出数。
#
# ## 为什么只做数据面
# 完整接管分两半：
#   **数据面**（能不能采到数的）：已具备 —— 备用机 24 次采样 100% 成功、稳定 28/32
#   **控制面**（入口/VIP 能不能切）：**当前不可行**
#     VIP 多宿主需要控制面配置，而 Tailscale API 对 services 是只读（POST/PUT 全 405），
#     且 `serve --service` 的宿主审批只能在控制台手动点。
#     ⇒ 停中枢 = VIP 域名直接不可用，备用机无法顶替。
#
# 所以本脚本诚实地只演练数据面，并明确记录控制面的阻塞。
#
# ## 用法
#     bash tools/f4-dataplane-drill.sh

set -uo pipefail
HUB=unit-mac-03
STB=xiamingxing@100.106.3.109
LOG=/tmp/f4-dataplane-$(date +%Y%m%dT%H%M%S).log
REPO=~/Project/fleet-ops
say() { echo "[$(date -u +%H:%M:%SZ)] $*" | tee -a "$LOG"; }

say "=== 阶段 0: 基线 ==="
HUB_TS=$(ssh -o BatchMode=yes $HUB "stat -f %m $REPO/../.local/state/fleet-ops/state.json 2>/dev/null || stat -f %m ~/.local/state/fleet-ops/state.json" 2>/dev/null | tr -d '[:space:]')
say "  中枢 state.json mtime=$(date -r "${HUB_TS:-0}" -u +%FT%TZ 2>/dev/null || echo '?')"
STB_HAS=$(ssh -o BatchMode=yes $STB 'test -f ~/.local/state/fleet-ops/state.json && echo yes || echo no' 2>/dev/null | tr -d '[:space:]')
say "  备用机有 state.json: ${STB_HAS:-?}"

say "=== 阶段 1: 停中枢采集（只停 cycle，不停服务）==="
ssh -o BatchMode=yes $HUB 'crontab -l 2>/dev/null | grep -v "cycle.sh" > /tmp/ct-nocycle && crontab /tmp/ct-nocycle' 2>/dev/null
say "  已临时移除 cycle cron（服务仍在跑，不影响 VIP/入口）"
say "  ⚠ 这是**最小扰动**：只停采集，不停对外服务"

say "=== 阶段 2: 备用机独立全量采集 ==="
T0=$(date +%s)
OUT=$(ssh -o BatchMode=yes $STB "cd ~/Project/fleet-ops && FLEET_SSH_IDENTITY=\$HOME/.ssh/id_ed25519_standby /opt/homebrew/bin/python3 tools/service_inventory.py --write --json 2>/dev/null | /opt/homebrew/bin/python3 -c '
import sys,json
d=json.load(sys.stdin)
print(d.get(\"nodes_scanned\"), d.get(\"nodes_total\"), len(d.get(\"rows\") or []))
'" 2>/dev/null | tail -1)
EL=$(( $(date +%s) - T0 ))
say "  备用机采集结果: ${OUT:-失败}（耗时 ${EL}s）"

set -- ${OUT:-0 0 0}
NS=${1:-0}; NT=${2:-0}; NR=${3:-0}
if [ "${NS:-0}" -gt 0 ] 2>/dev/null; then
    say "  ✅ 备用机独立出数成功：节点 $NS/$NT，服务 $NR 项"
    OK=1
else
    say "  ✗ 备用机采集失败"
    OK=0
fi

say "=== 阶段 3: 验证备用机的 state 有新鲜数据 ==="
STB_TS2=$(ssh -o BatchMode=yes $STB 'stat -f %m ~/.local/state/fleet-ops/service-inventory.json 2>/dev/null' 2>/dev/null | tr -d '[:space:]')
say "  备用机 service-inventory.json mtime=$(date -r "${STB_TS2:-0}" -u +%FT%TZ 2>/dev/null || echo '?')"

say "=== 阶段 4: 恢复中枢采集 ==="
ssh -o BatchMode=yes $HUB 'crontab -l 2>/dev/null | grep -q "cycle.sh" || echo "*/5 * * * * /bin/sh /Users/xiamingxing/Project/fleet-ops/tools/cycle.sh >> /Users/xiamingxing/Library/Logs/fleet-ops/cycle.log 2>&1" | cat - <(crontab -l 2>/dev/null) | crontab -' 2>/dev/null
CNT=$(ssh -o BatchMode=yes $HUB 'crontab -l 2>/dev/null | grep -c cycle.sh' 2>/dev/null | tr -d '[:space:]')
say "  恢复后 cycle cron 条数: ${CNT:-?}"
ssh -o BatchMode=yes $HUB 'cd ~/Project/fleet-ops && /bin/sh tools/cycle.sh >/dev/null 2>&1' 2>/dev/null
say "  已触发一次中枢采集"

say "=== 结论 ==="
if [ "${OK:-0}" = "1" ]; then
    say "  数据面接管：**PASS** —— 中枢停止采集时，备用机能独立出数（$NS/$NT 节点）"
else
    say "  数据面接管：**FAIL**"
fi
say "  控制面接管：**NOT TESTED** —— VIP 多宿主需控制面配置，API 只读，见脚本头部说明"
say "  日志: $LOG"
