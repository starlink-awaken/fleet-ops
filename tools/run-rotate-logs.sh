#!/bin/bash
# rotate_logs.py 的启动选择器 —— 让同一个 launchd plist 在所有节点通用。
#
# 三个实测原因决定了这里的选法：
#   1. `rotate_logs.py` 是纯 stdlib（只 import 同目录本地模块）；
#   2. `uv run --script` 会先准备环境，实测本机 dry-run 超时（>150s 无输出），
#      而 `python3 rotate_logs.py --dry-run` 数秒完成 ⇒ 优先 python3；
#   3. 各机 python3 版本不一：unit-mac-04 的 `python3` 是 **3.9.6**
#      （无 tomllib，fleetlib 直接 ImportError），但同机有
#      ~/.local/bin/python3.13 与 /opt/homebrew/bin/python3(3.15)；
#      而 launchd/ssh 的 PATH 未必包含它们。
#
# 所以不靠 `command -v` 猜，而是**按能力挑**：第一个能 `import tomllib` 的胜出。

set -uo pipefail

# 自定位优先：按本脚本所在仓库解析 REPO，这样无论装在本仓还是隔离目录
# (fleet-ops-logrotate) 都能找到同级的 tools/rotate_logs.py。
REPO="${FLEET_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
SCRIPT="$REPO/tools/rotate_logs.py"

[[ -f "$SCRIPT" ]] || { echo "找不到 $SCRIPT" >&2; exit 2; }

candidates() {
    # 显式路径优先（不依赖 PATH）
    printf '%s\n' \
        "$HOME/.local/bin/python3.13" \
        "$HOME/.local/bin/python3.12" \
        "$HOME/.local/bin/python3.11" \
        /opt/homebrew/bin/python3.13 \
        /opt/homebrew/bin/python3.12 \
        /opt/homebrew/bin/python3.11 \
        /opt/homebrew/bin/python3 \
        /usr/local/bin/python3 \
        /usr/bin/python3
    # 再补 PATH 上的
    for c in python3.13 python3.12 python3.11 python3; do
        command -v "$c" 2>/dev/null || true
    done
}

for py in $(candidates | awk '!seen[$0]++'); do
    [[ -x "$py" ]] || continue
    if "$py" -c 'import tomllib' >/dev/null 2>&1; then
        exec "$py" "$SCRIPT" "$@"
    fi
done

# 都不满足时给出可诊断的信息，而不是静默失败
echo "找不到带 tomllib 的 python3（需 >= 3.11）。已尝试：" >&2
candidates | awk '!seen[$0]++' | sed 's/^/  /' >&2
command -v uv >/dev/null 2>&1 && exec uv run --script "$SCRIPT" "$@"
exit 3
