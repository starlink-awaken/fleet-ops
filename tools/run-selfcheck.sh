#!/bin/sh
# 中枢健康自检包装 —— 只在 ISSUES 时告警（正常不吵），OK 时 **resolve 旧告警**。
#
# ## 为什么需要 resolve（2026-12-13 修）
# 原版只在异常时 send，正常时什么都不做 ⇒ 一旦某次报过警，**告警永远挂着**，
# 即使问题已修好。⇒ 自检类告警必须"异常 send、正常 resolve"。
#
# ## 为什么通知失败不能静默（2026-12-14 修，codex 第二轮 2.5）
# 原来两句都是 `>/dev/null 2>&1 || true`：
#   · notify.py 自身失败（key 过期、sink 不通、写盘失败）**完全不可见**
#   · 而自检的全部价值就是"发现问题→通知人"
#   ⇒ 通知链断了，等于自检白跑，且没有任何迹象。
# 修法：保留"失败不阻断主流程"，但**把错误写到 stderr**（cron 日志会收）。
cd "$HOME/Project/fleet-ops" || exit 0
PY=/opt/homebrew/bin/python3.13
OUT=$("$PY" tools/ops_selfcheck.py --json 2>&1)

run_notify() {
  # 参数: 子命令及后续参数。失败时 stderr 留痕，但仍返回 0（不阻断 cron）。
  if ! "$PY" tools/notify.py "$@" 2>/tmp/selfcheck-notify.err; then
    echo "[WARN] notify $1 失败: $(head -2 /tmp/selfcheck-notify.err 2>/dev/null | tr '\n' ' ')" >&2
    return 1
  fi
  return 0
}

# ⚠ 用 **verdict 字段**判定，不用文本匹配（codex 第三轮 2.4 的连带风险）：
#   文本 grep "结论: OK" 太脆 —— 输出格式一变就失效，且曾因 items=[] 假 OK
#   导致"问题还在但告警被清"。现在直接读 JSON 的 verdict。
VERDICT=$(printf '%s' "$OUT" | "$PY" -c '
import json,sys
s=sys.stdin.read()
i=s.find("{")
print(json.loads(s[i:]).get("verdict","ERR") if i>=0 else "ERR")
' 2>/dev/null)
if [ "$VERDICT" = "OK" ]; then
  # 正常 ⇒ 清掉可能残留的告警（幂等；没有则无副作用）
  run_notify resolve --host unit-mac-03 --check selfcheck || \
    echo "[WARN] selfcheck 结论 OK，但 resolve 失败 ⇒ 旧告警可能仍挂着" >&2
else
  MSG=$(printf '%s' "$OUT" | grep "✗" | head -3 | tr '\n' ';')
  run_notify send --host unit-mac-03 --check selfcheck --severity warn \
    --msg "健康自检异常: $MSG" || \
    echo "[ERROR] 自检发现异常但通知发送失败 ⇒ 无人知道（$MSG）" >&2
fi
