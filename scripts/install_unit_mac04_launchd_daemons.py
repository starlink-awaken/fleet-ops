#!/usr/bin/env python3
"""unit-mac-04 兼容入口（历史文件名，保留避免既有命令/文档失效）。

等价于通用安装器：
  /usr/bin/python3 scripts/install_launchd_daemons.py \
    --manifest config/unit-mac04-launchd-migration.json

显式传入 --manifest 时按传入值执行；否则默认使用 unit-mac-04 清单。
通用实现与完整说明见 scripts/install_launchd_daemons.py。
"""
from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from install_launchd_daemons import main

DEFAULT_MANIFEST = str(REPO / "config" / "unit-mac04-launchd-migration.json")


def run(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if "--manifest" not in args:
        args = ["--manifest", DEFAULT_MANIFEST, *args]
    return main(args)


if __name__ == "__main__":
    sys.exit(run())
