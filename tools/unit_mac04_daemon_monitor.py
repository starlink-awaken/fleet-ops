#!/usr/bin/env python3
"""unit-mac-04 兼容入口（历史文件名，保留避免既有命令/文档失效）。

等价于通用监控器：
  /usr/bin/python3 tools/launchd_daemon_monitor.py \
    --manifest config/unit-mac04-launchd-migration.json

显式传入 --manifest 时按传入值执行；否则默认使用 unit-mac-04 清单。
通用实现与完整说明见 tools/launchd_daemon_monitor.py。
"""
from __future__ import annotations

import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
REPO = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from launchd_daemon_monitor import main

DEFAULT_MANIFEST = str(REPO / "config" / "unit-mac04-launchd-migration.json")


def run(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if "--manifest" not in args:
        args = ["--manifest", DEFAULT_MANIFEST, *args]
    return main(args)


if __name__ == "__main__":
    sys.exit(run())
