"""采集器的检查项覆盖契约(2026-12-10): 6 类检查项不许凭空消失。

为什么有这条: 并发会话正在**整段重写** tools/collect.py(实测 835 行 vs 本仓 2154 行),
而它那版**删掉了 6 类检查项**:
  · panic_count_24h —— 内核崩溃计数(2026-12-05 unit-mac-04 崩溃取证的第一入口)
  · omlx_load / omlx_loading —— oMLX 加载态
  · sshkey_perm —— SSH 授权层权限哨兵(§0.34)
  · ts_gui —— Tailscale 形态哨兵
  · 整条 VPS 专用观测路径(VPS_OBSERVER_TARGETS / load_vps_observer /
    probe_official_vps / parse_vps_observer)

⇒ ⇒ 其中「822 次的 sshkey_perm 红灯」在新版本里是**被删掉**而不是被修好 ⇒ ⇒
合入即静默瘦身告警面 ⇒ ⇒ 本用例让 CI 拦住它。

⇒ ⇒ 判据只做「在不在」, 不判实现细节; 有意删除检查项时, 必须同时在
    CHECK_COVERAGE 里写明替代信号(或显式接受该后果), 让删除是**有据可查**的。
"""
import re
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import collect  # noqa: E402

COLLECT_SRC = (ROOT / "tools" / "collect.py").read_text()

# 必须留在采集器里的检查项: 名字 → 判定依据(出现在 collect.py 源码里)
REQUIRED = {
    "panic_count_24h": "内核崩溃计数(崩溃取证的第一入口)",
    "omlx_loaded_gb": "oMLX 权重占用",
    "omlx_loading_models": "oMLX 同时加载模型数",
    "omlx_machine_ceiling_gb": "机侧 oMLX 内存上限漂移哨兵(§0.58)",
    "sshkey_perm_bad": "SSH 授权层权限/属主哨兵",
    "ts_gui_only": "Tailscale 形态哨兵(只有应用进程、没有守护进程)",
    "VPS_OBSERVER_TARGETS": "VPS 固定观察者目标表",
    "load_vps_observer": "VPS 观察者配置校验",
    "probe_official_vps": "VPS 固定观察者探针",
    "parse_vps_observer": "VPS 观察者输出解析",
}


class CheckCoverage(unittest.TestCase):
    def test_required_markers_present(self):
        missing = [name for name in REQUIRED if name not in COLLECT_SRC]
        self.assertEqual(missing, [],
                         f"采集器少了这些检查项: {missing} ⇒ ⇒ 合入前必须补回, "
                         f"或写明替代信号(理由见本文件头)")

    def test_metric_checks_still_in_the_threshold_list(self):
        """通用阈值表里那几项不许被摘掉(摘掉 = 该指标不再判告警)。"""
        m = re.search(r"for check, key, unit in \((.*?)\):", COLLECT_SRC, re.S)
        self.assertIsNotNone(m, "找不到 breaches() 的固定阈值列表")
        body = m.group(1)
        for key in ("panic_count_24h", "omlx_loaded_gb", "omlx_loading_models"):
            self.assertIn(key, body, f"通用阈值表里少了 {key}")

    def test_single_value_checks_still_emitted(self):
        for name in ("sshkey_perm", "ts_gui"):
            self.assertIn(f'out["{name}"]', COLLECT_SRC,
                          f"breaches() 里不再产出 {name} 检查项")

    def test_vps_observer_still_reachable(self):
        """VPS 观察路径不许只留常量不留调用(那是「看得见但跑不了」)。"""
        self.assertRegex(COLLECT_SRC, r"probe_official_vps\(",
                         "probe_official_vps 没有被调用 ⇒ VPS 观察路径悬空")


if __name__ == "__main__":
    unittest.main()
