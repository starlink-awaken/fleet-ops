"""probes.d/*.sh 远端采集片段的全局模板契约（防吞后续片段与防无界阻塞）。

背景（均实测踩过）：
  - 片段按字母序拼进同一段远端 sh 一次执行，片段内裸 exit 会吞掉后续所有片段指标；
  - netstat 不加 -n 会在 DNS 上游阻塞时卡在接口 IP 反向解析（2026-12-30 unit-studio 实测）；
  - 外部 curl 不带 --max-time 可无限挂起吃光 40s 共享探针预算。
"""
from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PROBES_DIR = ROOT / "probes.d"


def _active_probe_files() -> list[Path]:
    return sorted(p for p in PROBES_DIR.glob("*.sh") if not p.name.startswith("_"))


def _code_lines(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        out.append(line)
    return out


class ProbesTemplateContractTests(unittest.TestCase):
    def test_probes_dir_has_fragments(self):
        self.assertGreater(len(_active_probe_files()), 5, "probes.d 现役片段异常减少")

    def test_every_fragment_passes_sh_n_syntax(self):
        for p in _active_probe_files():
            with self.subTest(probe=p.name):
                r = subprocess.run(["sh", "-n", str(p)], capture_output=True, text=True, timeout=10)
                self.assertEqual(r.returncode, 0, f"{p.name} sh -n 失败: {r.stderr}")

    def test_every_fragment_declares_shell_directive_for_shellcheck(self):
        # 防 SC2148：shellcheck 把 probes.d 片段当独立文件扫，无 shebang 时必须有 shell=sh 注释指令
        for p in _active_probe_files():
            with self.subTest(probe=p.name):
                first_lines = p.read_text(encoding="utf-8").splitlines()[:5]
                self.assertTrue(
                    any(l.startswith("#!") or l.strip() == "# shellcheck shell=sh" for l in first_lines),
                    f"{p.name} 前 5 行缺少 # shellcheck shell=sh（CI shellcheck 会报 SC2148）",
                )

    def test_no_bare_exit_swallowing_later_fragments(self):
        for p in _active_probe_files():
            with self.subTest(probe=p.name):
                for line in _code_lines(p.read_text(encoding="utf-8")):
                    # 仅检查行首语句位置的 exit（函数内的退出用 return，禁顶层 exit）
                    self.assertIsNone(
                        re.match(r"^\s*exit(\s|$)", line),
                        f"{p.name} 含行首裸 exit 会吞掉后续片段（改用 return 或条件块）: {line.strip()[:100]}",
                    )

    def test_netstat_always_numeric_n(self):
        for p in _active_probe_files():
            with self.subTest(probe=p.name):
                for line in _code_lines(p.read_text(encoding="utf-8")):
                    for m in re.finditer(r"netstat\s+(-[a-zA-Z]+)", line):
                        self.assertIn("n", m.group(1), f"{p.name} netstat 必须带 -n: {line.strip()}")

    def test_curl_always_has_max_time(self):
        for p in _active_probe_files():
            with self.subTest(probe=p.name):
                for line in _code_lines(p.read_text(encoding="utf-8")):
                    if re.search(r"(?:^|[\s(]|then )curl\s", line):
                        self.assertIn("--max-time", line, f"{p.name} curl 缺 --max-time: {line.strip()}")


if __name__ == "__main__":
    unittest.main()
