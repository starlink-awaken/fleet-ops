#!/bin/sh
# 中枢健康自检包装 —— 只在 ISSUES 时告警（正常不吵），OK 时 **resolve 旧告警**。
#
# ## 为什么需要 resolve（2026-12-13 修）
# 原版只在异常时 send，正常时什么都不做 ⇒ 一旦某次报过警，**告警永远挂着**，
# 即使问题已修好。实测：修好 VIP 观测受限后，`unit-mac-03/selfcheck` 仍
# 以 warn 持续存在，每次运行都刷新 age，永远不会自己消失。
# ⇒ 自检类告警必须"异常 send、正常 resolve"，否则它本身就是噪音源。
cd "$HOME/Project/fleet-ops" || exit 0
OUT=$(/opt/homebrew/bin/python3.13 tools/ops_selfcheck.py 2>&1)
if printf '%s' "$OUT" | grep -q "结论: OK"; then
  # 正常 ⇒ 清掉可能残留的告警（幂等；没有则无副作用）
  /opt/homebrew/bin/python3.13 tools/notify.py resolve \
    --host unit-mac-03 --check selfcheck 2>/dev/null || true
else
  MSG=$(printf '%s' "$OUT" | grep "✗" | head -3 | tr '\n' ';')
  /opt/homebrew/bin/python3.13 tools/notify.py send \
    --host unit-mac-03 --check selfcheck --severity warn \
    --msg "健康自检异常: $MSG" 2>/dev/null || true
fi
