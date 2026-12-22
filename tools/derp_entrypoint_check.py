#!/usr/bin/env python3
"""只读检查 DERP 审计工具的解释器入口与配置可读性。

仓内部分 DERP 工具依赖 Python 3.11+ 标准库 ``tomllib``。直接使用 macOS
系统 ``python3`` 可能落到 3.9，随后会把解释器问题伪装成配置或网络故障。
本工具只检查当前解释器、tomllib 和 DERP 期望值文件，不执行网络请求或服务动作。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "derp_map.toml"
MIN_PYTHON = (3, 11)


def inspect_runtime(config: str | Path = DEFAULT_CONFIG) -> dict[str, object]:
    """返回当前解释器和配置入口的可解释读数，不抛出环境异常。"""
    version = tuple(sys.version_info[:3])
    tomllib_available = importlib.util.find_spec("tomllib") is not None
    config_path = Path(config)
    config_exists = config_path.is_file()
    config_parseable = False
    config_error = None

    if tomllib_available and config_exists:
        try:
            import tomllib

            tomllib.loads(config_path.read_text(encoding="utf-8"))
            config_parseable = True
        except (OSError, UnicodeError, ValueError) as exc:
            config_error = f"{type(exc).__name__}: {exc}"
    elif not config_exists:
        config_error = "config_missing"
    elif not tomllib_available:
        config_error = "tomllib_unavailable"

    python_ok = version >= MIN_PYTHON
    if not python_ok or not tomllib_available:
        verdict = "UNSUPPORTED_INTERPRETER"
    elif not config_exists or not config_parseable:
        verdict = "CONFIG_UNJUDGEABLE"
    else:
        verdict = "OK"

    return {
        "schema_version": 1,
        "verdict": verdict,
        "python": {
            "executable": sys.executable,
            "version": ".".join(str(part) for part in version),
            "minimum": ".".join(str(part) for part in MIN_PYTHON),
            "ok": python_ok,
        },
        "tomllib_available": tomllib_available,
        "config": {
            "path": str(config_path),
            "exists": config_exists,
            "parseable": config_parseable,
            "error": config_error,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = inspect_runtime(args.config)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print(
            f"DERP entrypoint verdict={result['verdict']} "
            f"python={result['python']['version']} "
            f"tomllib={'OK' if result['tomllib_available'] else 'MISSING'}"
        )
        if result["config"]["error"]:
            print(f"config={result['config']['error']}", file=sys.stderr)
    return 0 if result["verdict"] == "OK" else 2


if __name__ == "__main__":
    raise SystemExit(main())
