#!/usr/bin/env python3
"""SwiftBar 菜单栏"ssh 连接"动作: 查 hosts.toml 的 ssh 别名, 让 iTerm2 开新窗口连过去。

  open_ssh.py <host-id> [--print]    --print 只打印将执行的命令(自测用, 不弹窗)
与 tools/ 其他动作不同: 必须本机执行(弹的是本机 iTerm), 绝不能经 hub 转发。
"""
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(os.path.realpath(__file__)).parent.parent


def ssh_alias(hid: str) -> str:
    """hosts.toml 粗解析: 该 id 的 ssh_alias(无则回退 id 本身, 多数 id 即 ssh 别名)。py3.9 兼容。"""
    # 注入防护(review 2026-11-07): 结果要拼进 AppleScript, 非白名单字符直接拒绝
    import re
    if not re.fullmatch(r"[A-Za-z0-9._-]+", hid or ""):
        raise SystemExit(f"非法 host id: {hid!r}")
    cur_id = None
    try:
        for line in (REPO / "inventory" / "hosts.toml").read_text().splitlines():
            s = line.strip()
            if s.startswith('id = "'):
                cur_id = s.split('"')[1]
            elif cur_id == hid and s.startswith('ssh_alias = "'):
                return s.split('"')[1]
    except OSError:
        pass
    return hid


def main() -> int:
    dry = "--print" in sys.argv
    args = [a for a in sys.argv[1:] if a != "--print"]
    if not args:
        print("usage: open_ssh.py <host-id> [--print]")
        return 2
    target = ssh_alias(args[0])
    script = f'tell application "iTerm2" to create window with default profile command "ssh {target}"'
    if dry:
        print(f"DRY: osascript -e {script}")
        return 0
    return subprocess.run(["osascript", "-e", script], check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
