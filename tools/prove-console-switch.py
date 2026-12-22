#!/usr/bin/env python3
"""在网关 staging 配置里临时给 /console/ 开 auth（仅回环），用于真实路径切换验证。

设计约束：
- 只改 **staging** 文件（~/gateway/fleet-gateway.conf），不直接改 /etc
- 插入 `auth_basic off; allow 127.0.0.1; deny all;` —— **外部仍被拒**，只有网关本机能验
- 验证完由调用方恢复基线条

用法：
    python3 prove-console-switch.py --insert
    python3 prove-console-switch.py --restore
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

GW = "ops@100.127.82.84"
STAGE = "/home/ops/gateway/fleet-gateway.conf"
MARK = "# TEMP-PROOF-CONSOLE"
INS = ("        auth_basic off;              " + MARK + "\n"
       "        allow 127.0.0.1;\n"
       "        deny all;\n")


def ssh(cmd: str, timeout: int = 40) -> str:
    p = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12", GW, cmd],
        capture_output=True, text=True, timeout=timeout, errors="replace")
    return p.stdout


def insert() -> int:
    script = f'''
import re, pathlib
p = pathlib.Path("{STAGE}")
t = p.read_text()
if "{MARK}" in t:
    print("ALREADY"); raise SystemExit
t2 = t.replace("location /console/ {{\\n",
               "location /console/ {{\\n{INS}", 1)
if t2 == t:
    print("NOMATCH"); raise SystemExit
p.write_text(t2)
print("INSERTED")
'''
    out = ssh("python3 - <<'PYEOF'\n" + script + "\nPYEOF")
    print("  insert:", out.strip())
    return 0 if "INSERTED" in out else 1


def restore() -> int:
    script = f'''
import re, pathlib
p = pathlib.Path("{STAGE}")
t = p.read_text()
t2 = re.sub(r"[ \\t]*auth_basic off;\\s*{MARK}\\n[ \\t]*allow 127\\.0\\.0\\.1;\\n[ \\t]*deny all;\\n", "", t)
p.write_text(t2)
print("RESTORED" if "{MARK}" not in t2 else "STILL-THERE")
'''
    out = ssh("python3 - <<'PYEOF'\n" + script + "\nPYEOF")
    print("  restore:", out.strip())
    return 0 if "RESTORED" in out else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--insert", action="store_true")
    g.add_argument("--restore", action="store_true")
    a = ap.parse_args()
    return insert() if a.insert else restore()


if __name__ == "__main__":
    raise SystemExit(main())
