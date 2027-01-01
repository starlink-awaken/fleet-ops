"""中枢守护 conf 与 local-ops 模型策略的一致性测试。

背景(2026-12-08 口径裁决)：**模型策略的 SSOT 收在 local-ops 仓**
(`config/lms_identifiers.toml` —— 业务 identifier + context + parallel + ttl)。
fleet-ops 侧的中枢守护 conf(`hosts/unit-mac-03/conf/lmstudio-resident-models.conf`)
里的 `MODEL_*_IDENTIFIER` / `MODEL_*_CONTEXT` 改为**按它生成** ⇒ 两边不再各自漂移。

本文件锁住三件事:
  1. 仓内 conf 的 IDENTIFIER / CONTEXT 与**镜像策略**逐条一致(按 modelKey 对齐);
  2. 生成脚本 `scripts/sync_lms_policy.py` 可用: `--check` 返回 0、`--write` 幂等、
     漂移能被发现、策略缺模型时报错退出非 0;
  3. 镜像策略与 **local-ops 真源**(机器上有 local-ops 仓时)取值一致。

⚠ 镜像(`hosts/unit-mac-03/conf/lms-model-policy.toml`)只是**可校验的镜像**,
  真源永远是 local-ops 的 `config/lms_identifiers.toml` —— 部署时以真源为准。

⚠ 用例**不执行真的 lms load**, 也不连任何生产机器: 只读文件 + 跑本地生成脚本。
"""
import os
import shutil
import subprocess
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
HOST_DIR = REPO / "hosts" / "unit-mac-03"
CONF = HOST_DIR / "conf" / "lmstudio-resident-models.conf"
MIRROR = HOST_DIR / "conf" / "lms-model-policy.toml"
GENERATOR = REPO / "scripts" / "sync_lms_policy.py"
README = HOST_DIR / "README.md"

# 真源候选(local-ops 仓)。CI 上没有 local-ops 仓 ⇒ 相关用例跳过。
REAL_SOURCE_CANDIDATES = (
    REPO.parent / "local-ops" / "config" / "lms_identifiers.toml",
    Path.home() / "local-ops" / "config" / "lms_identifiers.toml",
)


def read_conf(path: Path) -> dict:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip()
    return out


def load_toml_models(path: Path) -> dict:
    """读策略文件 ⇒ {modelKey: {"identifier":…, "context":…, "parallel":…}}。

    ⚠ 仓内**没有 PyYAML**, 但 TOML 用标准库 `tomllib`(3.11+)。
    """
    try:
        import tomllib
    except ModuleNotFoundError:  # pragma: no cover
        raise unittest.SkipTest("解释器没有 tomllib")
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    out = {}
    for key, entry in (data.get("models") or {}).items():
        if isinstance(entry, dict):
            out[key] = {
                "identifier": entry.get("identifier"),
                "context": entry.get("context"),
                "parallel": entry.get("parallel"),
                # ⚠ ttl 缺省 = 常驻(键不存在)⇒ 这里存 None, 与「键存在但非法」区分。
                "ttl": entry.get("ttl"),
            }
    # ⚠ 旧结构 `[identifiers]`(只有 identifier)也能读 ⇒ 与真源比对时两种格式都认。
    for key, value in (data.get("identifiers") or {}).items():
        if isinstance(key, str) and isinstance(value, str):
            out.setdefault(key.strip(), {"identifier": value.strip(), "context": None,
                                         "parallel": None, "ttl": None})
    return out


def real_source_has_shape(source: Path) -> bool:
    """真源是否已经是新结构 `[models.*]`(带 context)。

    ⚠ 真源还停在旧格式(只有 `[identifiers]`)时, 它**表达不了** context
      ⇒ 生成器会明确报错(那是正确行为)⇒ 相关比对用例跳过, 而不是假装绿。
    """
    return any(entry.get("context") for entry in load_toml_models(source).values())


def real_source() -> Path | None:
    for candidate in REAL_SOURCE_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


def run_generator(*args) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(GENERATOR), *args],
        capture_output=True, text=True, cwd=str(REPO),
    )


class MirrorPolicyTests(unittest.TestCase):
    """镜像文件本身: 存在 / 合法 / 内容是 local-ops 策略的镜像。"""

    def test_mirror_file_exists(self):
        self.assertTrue(MIRROR.is_file(), f"缺少镜像策略 {MIRROR}")

    def test_mirror_declares_itself_a_mirror(self):
        text = MIRROR.read_text(encoding="utf-8")
        self.assertIn("镜像", text)
        self.assertIn("config/lms_identifiers.toml", text, "镜像必须写明真源在 local-ops 仓")

    def test_mirror_parses_and_covers_the_three_models(self):
        models = load_toml_models(MIRROR)
        self.assertEqual(
            set(models),
            {"qwen3-vl-4b-instruct-mlx", "gemma-4-e4b-it", "glm-ocr"},
        )
        self.assertEqual(models["gemma-4-e4b-it"]["context"], 65536)
        self.assertEqual(models["qwen3-vl-4b-instruct-mlx"]["context"], 32768)
        self.assertEqual(models["glm-ocr"]["context"], 32768)

    def test_mirror_ttl_is_absent_meaning_resident(self):
        # ⚠ ttl 缺省 = 常驻(不传 --ttl)。镜像里三个模型都不该出现 ttl 键。
        try:
            import tomllib
        except ModuleNotFoundError:  # pragma: no cover
            self.skipTest("解释器没有 tomllib")
        with MIRROR.open("rb") as handle:
            data = tomllib.load(handle)
        for key, entry in data["models"].items():
            self.assertNotIn("ttl", entry, f"{key} 不该带 ttl(缺省 = 常驻)")


class ConfMatchesPolicyTests(unittest.TestCase):
    """conf 的 IDENTIFIER / CONTEXT 与镜像策略**逐条一致**(按 modelKey 对齐)。"""

    def setUp(self):
        self.conf = read_conf(CONF)
        self.models = load_toml_models(MIRROR)

    def test_conf_models_are_aligned_by_model_key(self):
        count = int(self.conf["MODEL_COUNT"])
        keys = [self.conf[f"MODEL_{i}_KEY"] for i in range(1, count + 1)]
        self.assertEqual(set(keys), set(self.models), "conf 的 modelKey 必须与策略一一对应")

    def test_conf_identifiers_match_the_policy(self):
        count = int(self.conf["MODEL_COUNT"])
        for index in range(1, count + 1):
            model_key = self.conf[f"MODEL_{index}_KEY"]
            expected = self.models[model_key]["identifier"]
            self.assertEqual(
                self.conf[f"MODEL_{index}_IDENTIFIER"], expected,
                f"MODEL_{index}_IDENTIFIER 与策略({model_key})不一致",
            )

    def test_conf_contexts_match_the_policy(self):
        count = int(self.conf["MODEL_COUNT"])
        for index in range(1, count + 1):
            model_key = self.conf[f"MODEL_{index}_KEY"]
            expected = self.models[model_key]["context"]
            self.assertEqual(
                int(self.conf[f"MODEL_{index}_CONTEXT"]), expected,
                f"MODEL_{index}_CONTEXT 与策略({model_key})不一致",
            )

    def test_conf_parallels_match_the_policy(self):
        """⚠ 2026-12-09: 并行度也归策略表管(conf 的 PARALLEL 列由生成脚本写)。"""
        count = int(self.conf["MODEL_COUNT"])
        for index in range(1, count + 1):
            model_key = self.conf[f"MODEL_{index}_KEY"]
            expected = self.models[model_key].get("parallel")
            have = self.conf.get(f"MODEL_{index}_PARALLEL")
            self.assertIsNotNone(have, f"MODEL_{index}_PARALLEL 这一行必须存在(空=未登记)")
            if expected is None:
                self.assertEqual(have, "", f"MODEL_{index}_PARALLEL 未登记时必须是空值")
            else:
                self.assertEqual(int(have), expected,
                                 f"MODEL_{index}_PARALLEL 与策略({model_key})不一致")

    def test_conf_ttls_are_empty_meaning_resident(self):
        """⚠ 2026-12-09: conf 的 TTL 列 —— **空 = 常驻**(策略里 ttl 缺省)。

        ⚠ 空值与「字段不存在」是两件事: 空 = 确定常驻(守护期望 ttlMs 为 null);
          整个字段不存在 = 未登记(守护跳过 TTL 核对)⇒ 本仓这三个模型必须写空值。
        """
        count = int(self.conf["MODEL_COUNT"])
        for index in range(1, count + 1):
            key = f"MODEL_{index}_TTL"
            self.assertIn(key, self.conf, f"{key} 这一行必须存在(空=常驻)")
            self.assertEqual(self.conf[key], "", f"{key} 缺省即常驻 ⇒ 取值必须为空")
            model_key = self.conf[f"MODEL_{index}_KEY"]
            self.assertIsNone(self.models[model_key].get("ttl"),
                              f"策略({model_key})里 ttl 缺省 = 常驻 ⇒ conf 必须写空值")

    def test_fleet_side_fields_are_not_policy_owned(self):
        # ⚠ 字段归属边界: KEY / MIN_FREE_MB / RESIDENT_* 属于 fleet-ops 侧,
        #   生成脚本不得改写它们 ⇒ conf 里必须保留这些字段。
        conf = read_conf(CONF)
        self.assertIn("RESIDENT_REQUIRE_LOCAL", conf)
        self.assertIn("RESIDENT_RELOAD_COOLDOWN", conf)
        for index in range(1, int(conf["MODEL_COUNT"]) + 1):
            self.assertIn(f"MODEL_{index}_MIN_FREE_MB", conf)


class GeneratorTests(unittest.TestCase):
    """生成脚本 `scripts/sync_lms_policy.py` 的行为契约。"""

    def test_generator_script_exists(self):
        self.assertTrue(GENERATOR.is_file(), f"缺少生成脚本 {GENERATOR}")

    def test_check_mode_returns_zero_when_in_sync(self):
        proc = run_generator("--policy", str(MIRROR), "--conf", str(CONF), "--check")
        self.assertEqual(proc.returncode, 0, f"--check 应当返回 0: {proc.stdout}{proc.stderr}")

    def test_check_mode_is_read_only(self):
        before = CONF.read_text(encoding="utf-8")
        run_generator("--policy", str(MIRROR), "--conf", str(CONF), "--check")
        self.assertEqual(CONF.read_text(encoding="utf-8"), before, "--check 不得写任何东西")

    def test_write_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            conf = Path(temp) / "resident.conf"
            shutil.copy(CONF, conf)
            first = run_generator("--policy", str(MIRROR), "--conf", str(conf), "--write")
            self.assertEqual(first.returncode, 0, f"{first.stdout}{first.stderr}")
            text = conf.read_text(encoding="utf-8")
            second = run_generator("--policy", str(MIRROR), "--conf", str(conf), "--write")
            self.assertEqual(second.returncode, 0, f"{second.stdout}{second.stderr}")
            self.assertEqual(conf.read_text(encoding="utf-8"), text, "--write 必须幂等")

    def test_drift_is_detected_with_exit_code_one(self):
        with tempfile.TemporaryDirectory() as temp:
            conf = Path(temp) / "resident.conf"
            text = CONF.read_text(encoding="utf-8").replace("MODEL_2_CONTEXT=65536", "MODEL_2_CONTEXT=32768")
            conf.write_text(text, encoding="utf-8")
            proc = run_generator("--policy", str(MIRROR), "--conf", str(conf), "--check")
            self.assertEqual(proc.returncode, 1, "有漂移必须返回 1")
            self.assertIn("MODEL_2_CONTEXT", proc.stdout)

    def test_write_repairs_the_drift(self):
        with tempfile.TemporaryDirectory() as temp:
            conf = Path(temp) / "resident.conf"
            text = CONF.read_text(encoding="utf-8").replace("MODEL_2_CONTEXT=65536", "MODEL_2_CONTEXT=32768")
            conf.write_text(text, encoding="utf-8")
            proc = run_generator("--policy", str(MIRROR), "--conf", str(conf), "--write")
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}{proc.stderr}")
            self.assertIn("MODEL_2_CONTEXT=65536", conf.read_text(encoding="utf-8"))

    def test_policy_missing_a_model_fails_loudly(self):
        with tempfile.TemporaryDirectory() as temp:
            policy = Path(temp) / "policy.toml"
            policy.write_text('[models.other]\nidentifier = "x"\ncontext = 1\n', encoding="utf-8")
            proc = run_generator("--policy", str(policy), "--conf", str(CONF), "--check")
            self.assertNotEqual(proc.returncode, 0, "策略缺模型必须报错退出非 0")
            self.assertIn("缺少这些模型", proc.stderr)

    def test_policy_extra_model_is_rejected(self):
        """⚠ 2026-12-09: **反向**也要查 —— 策略里多登记的模型(conf 里没有)
        ⇒ 它不会被中枢常驻守护加载 ⇒ 网关按那个 id 请求会 404 / 静默回落。
        ⇒ ⇒ 不许静默放过 ⇒ 报错退出非 0。
        """
        with tempfile.TemporaryDirectory() as temp:
            policy = Path(temp) / "policy.toml"
            policy.write_text(
                MIRROR.read_text(encoding="utf-8")
                + '\n[models.extra-model]\nidentifier = "biz/extra"\ncontext = 4096\nparallel = 1\n',
                encoding="utf-8",
            )
            proc = run_generator("--policy", str(policy), "--conf", str(CONF), "--check")
            self.assertNotEqual(proc.returncode, 0, "策略多出模型必须报错退出非 0")
            self.assertIn("extra-model", proc.stderr)

    def test_missing_policy_file_fails_loudly(self):
        proc = run_generator("--policy", "/nonexistent/policy.toml", "--conf", str(CONF), "--check")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("找不到策略文件", proc.stderr)


class RealSourceTests(unittest.TestCase):
    """镜像与 **local-ops 真源** 的一致性(机器上有 local-ops 仓时才跑)。"""

    def setUp(self):
        self.source = real_source()
        if self.source is None:
            self.skipTest("这台机器上没有 local-ops 仓(CI 常态)")

    def test_mirror_identifiers_match_the_real_local_ops_source(self):
        mirror = load_toml_models(MIRROR)
        source = load_toml_models(self.source)
        self.assertEqual(set(mirror), set(source), "镜像与真源的模型集合不一致")
        for key, entry in mirror.items():
            self.assertEqual(
                entry["identifier"], source[key]["identifier"],
                f"镜像里 {key} 的 identifier 与真源 {self.source} 不一致 ⇒ 需要重新同步镜像",
            )

    def test_mirror_contexts_match_the_real_local_ops_source(self):
        if not real_source_has_shape(self.source):
            self.skipTest("本机 local-ops 真源还是旧格式(无 context) ⇒ 上下文比对跳过")
        mirror = load_toml_models(MIRROR)
        source = load_toml_models(self.source)
        for key, entry in mirror.items():
            self.assertEqual(entry["context"], source[key]["context"], f"{key} 的 context 与真源不一致")

    def test_mirror_parallels_and_ttls_match_the_real_local_ops_source(self):
        """⚠ 2026-12-09: 并行度与 ttl 也归真源管 ⇒ 镜像必须逐字一致。"""
        if not real_source_has_shape(self.source):
            self.skipTest("本机 local-ops 真源还是旧格式(无 context) ⇒ 并行度/ttl 比对跳过")
        mirror = load_toml_models(MIRROR)
        source = load_toml_models(self.source)
        for key, entry in mirror.items():
            self.assertEqual(entry["parallel"], source[key]["parallel"],
                             f"{key} 的 parallel 与真源 {self.source} 不一致")
            self.assertEqual(entry["ttl"], source[key]["ttl"],
                             f"{key} 的 ttl 与真源 {self.source} 不一致")

    def test_check_against_the_real_source_returns_zero(self):
        if not real_source_has_shape(self.source):
            self.skipTest("本机 local-ops 真源还是旧格式(无 context) ⇒ 生成器会明确报错, 跳过")
        proc = run_generator("--policy", str(self.source), "--conf", str(CONF), "--check")
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}{proc.stderr}")


class ReadmeTests(unittest.TestCase):
    """README 必须写清 SSOT 方向与字段归属边界(避免又造出两份数据)。"""

    def setUp(self):
        self.text = README.read_text(encoding="utf-8")

    def test_readme_names_local_ops_as_the_single_source(self):
        self.assertIn("local-ops", self.text)
        self.assertIn("config/lms_identifiers.toml", self.text)

    def test_readme_states_the_field_ownership_boundary(self):
        self.assertIn("MODEL_", self.text)
        self.assertIn("KEY", self.text)
        self.assertIn("MIN_FREE_MB", self.text)

    def test_readme_documents_the_generator(self):
        self.assertIn("sync_lms_policy", self.text)


if __name__ == "__main__":
    unittest.main()
