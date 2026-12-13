#!/bin/sh
# 中枢健康自检包装 —— 只在 ISSUES 时告警（正常不吵）
cd "$HOME/Project/fleet-ops" || exit 0
OUT=$(/opt/homebrew/bin/python3.13 tools/ops_selfcheck.py 2>&1)
if ! printf '%s' "$OUT" | grep -q "结论: OK"; then
  MSG=$(printf '%s' "$OUT" | grep "✗" | head -3 | tr '\n' ';')
  /opt/homebrew/bin/python3.13 tools/notify.py send \
    --host unit-mac-03 --check selfcheck --severity warn \
    --msg "健康自检异常: $MSG" 2>/dev/null || true
fi
