"""站网关**收口**脚本的契约(2026-12-10 实测, 台账 §0.61)。

⚠ 为什么要有这个脚本(实测断点):
  站网关判据要开, 需要**两侧**证据:
    ① 「长跑零误报」= 生产样本流 `station-gateway.jsonl` 的 **24 小时**窗口;
    ② 「不漏报」= **负对照演练**(`tools/station_gateway_rehearsal.py`)。
  ⚠ 演练产物原来落在 **/tmp** ⇒ ⇒ **重启即丢** ⇒ ⇒ 窗口填满那一刻产物没了,
    判据评估器就退回「不可判定」⇒ ⇒ 第三层**永远开不了**, 而且**没有告警会喊**
    (它只是"没有结论")⇒ ⇒ 这是一条**静默**的断点。
  ⇒⇒ 收口脚本: ① **当场重跑**演练(实时探针, 随时可跑)⇒ 产物永远新鲜;
    ② 产物落**耐久**状态目录 ⇒ 重启不丢; ③ 窗口不满 ⇒ 照实报未收口并**退非 0**。

契约:
  ① 演练产物必须落在**状态目录**(不是 /tmp)⇒ ⇒ 重启不丢。
  ② 收口必须把演练结论**喂给**判据评估器(两边合起来才是完整判据)。
  ③ 凭据**写不出来** ⇒ ⇒ 必须退非 0 ⇒ ⇒ 第三层保持关闭(绝不用半截数据开告警)。
  ④ 脚本必须**只读**生产样本流 ⇒ ⇒ 绝不清空/覆盖生产样本。
  ⑤ 脚本必须是 POSIX sh 且**无 tab**(中枢用的是 /bin/sh)。
"""
import re
import subprocess
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "hosts" / "unit-mac-03" / "bin" / "station-gateway-closeout.sh"


class StationGatewayCloseoutContract(unittest.TestCase):
    """①②③④⑤ 收口脚本的契约。"""

    @classmethod
    def setUpClass(cls):
        cls.text = SCRIPT.read_text()

    def test_script_exists_and_is_posix_sh_without_tabs(self):
        """⑤ POSIX sh + 无 tab ⇒ ⇒ 中枢的 /bin/sh 能跑, 且不违反仓库格式纪律。"""
        self.assertTrue(SCRIPT.exists(), "收口脚本必须在仓里")
        self.assertIn("#!/bin/sh", self.text.splitlines()[0])
        self.assertNotIn("\t", self.text, "不许有 tab")
        rc = subprocess.run(["/bin/sh", "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(rc.returncode, 0, rc.stderr)

    def test_rehearsal_artifact_goes_to_state_dir_not_tmp(self):
        """① 演练产物落**状态目录** ⇒ ⇒ 重启不丢(原来的 /tmp 断点)。"""
        m = re.search(r'^REHEARSAL="([^"]+)"', self.text, re.M)
        self.assertIsNotNone(m, "必须有 REHEARSAL 变量")
        path = m.group(1)
        self.assertIn("STATE_DIR", path, "演练产物必须落在状态目录下")
        self.assertNotIn("/tmp", path, "演练产物不许落 /tmp ⇒⇒ 重启即丢")

    def test_rehearsal_is_freshly_run_and_fed_to_the_criterion(self):
        """② 收口要**当场重跑**演练, 并把结论喂给评估器 ⇒ ⇒ 两侧证据齐全。"""
        self.assertIn("tools/station_gateway_rehearsal.py", self.text,
                      "必须跑演练(不能只吃现成产物)")
        self.assertIn("--state", self.text, "演练必须写出产物")
        self.assertIn("tools/station_gateway_criterion.py", self.text, "必须跑判据评估器")
        self.assertRegex(self.text, r"--rehearsal\s+\"\$REHEARSAL\"",
                         "评估器必须吃这次跑的演练结论")

    def test_missing_credential_is_a_nonzero_exit(self):
        """③ 凭据写不出来 ⇒ ⇒ 退非 0 ⇒ ⇒ 第三层保持关闭。"""
        self.assertRegex(self.text, r"if \[ ! -s \"\$CREDENTIAL\" \]",
                         "必须检查凭据是否真的写出来")
        self.assertRegex(self.text, r"if \[ ! -s \"\$CREDENTIAL\" \][\s\S]{0,400}?exit 1",
                         "凭据没写出来必须退非 0")

    def test_production_sample_stream_is_not_touched(self):
        """④ 只读生产样本流 ⇒ ⇒ 绝不清空/覆盖它。"""
        for bad in ("> \"$STATE_DIR/station-gateway.jsonl\"", "rm -f", "mv ", "truncate"):
            self.assertNotIn(bad, self.text,
                             f"收口脚本不许碰生产样本流: {bad!r}")

    def test_state_dir_default_is_durable(self):
        """⚠ 状态目录默认值必须在**家目录**下 ⇒ ⇒ 不是临时目录。"""
        m = re.search(r'^STATE_DIR="\$\{STATION_STATE_DIR:-([^"]+)\}"', self.text, re.M)
        self.assertIsNotNone(m, "必须有 STATE_DIR 默认值")
        self.assertIn("$HOME", m.group(1), "状态目录必须在 $HOME 下")


if __name__ == "__main__":
    unittest.main()
