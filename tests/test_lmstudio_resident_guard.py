"""中枢(unit-mac-03)LM Studio 常驻守护的仓内契约测试。

背景(2026-12-08 实测根因): 中枢 ~/.lmstudio/settings.json 的 developer.jitModelTTL
= {"enabled": true, "ttlSeconds": 1800} => JIT 载入的模型空闲 30 分钟自动卸载
=> 网关请求 google/gemma-4-e4b / qwen/qwen3-vl-4b 时, LM Studio 不报 400, 而是静默
回落到当时唯一在池的 glm-ocr => 复测拿到 http=200 但 system_fingerprint=glm-ocr
=> 路由名对, 模型错。

本文件锁住三件事:
  1. 守护脚本的**载入顺序**(先 qwen 再 gemma 再 glm-ocr)与**禁止批量卸载**;
  2. 三个 identifier 与各自上下文的**口径**, 并且与网关模板里的路由**逐字对齐**;
  3. launchd 模板与同步脚本的结构契约。

⚠ 用例**不执行真的 lms load**: 行为用例一律用假 lms(桩脚本)驱动, 静态用例只读文件。
⚠ 仓内**没有 PyYAML**: YAML 一律用手写子集解析器(见 parse_yaml_subset)。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOST_DIR = REPO / "hosts" / "unit-mac-03"
GUARD = HOST_DIR / "bin" / "lmstudio-resident-guard.sh"
CONF = HOST_DIR / "conf" / "lmstudio-resident-models.conf"
POLICY_MIRROR = HOST_DIR / "conf" / "lms-model-policy.toml"
PLIST = HOST_DIR / "launchd" / "com.fleetops.lmstudio-resident-guard.plist"
README = HOST_DIR / "README.md"
SYNC = REPO / "scripts" / "sync_unit_mac03.sh"
GATEWAY = REPO / "hosts" / "unit-mac-04" / "omlx" / "gateway" / "litellm-config.template.yaml"

# 网关(litellm)按这三个 id 请求中枢 —— 顺序即守护脚本的载入顺序。
EXPECTED_ORDER = ["qwen/qwen3-vl-4b", "google/gemma-4-e4b", "glm-ocr"]
EXPECTED_CONTEXT = {"qwen/qwen3-vl-4b": 32768, "google/gemma-4-e4b": 65536, "glm-ocr": 32768}
EXPECTED_KEY = {
    "qwen/qwen3-vl-4b": "qwen3-vl-4b-instruct-mlx",
    "google/gemma-4-e4b": "gemma-4-e4b-it",
    "glm-ocr": "glm-ocr",
}
# 网关路由名 -> 它请求的上游 model id(去掉 litellm 的 "openai/" 前缀)。
GATEWAY_ROUTES = {
    "mini-chat": "google/gemma-4-e4b",
    "ocr": "glm-ocr",
    "vision-lite": "qwen/qwen3-vl-4b",
}


# --------------------------------------------------------------------------- YAML 子集解析器

def _strip_yaml_comment(line: str) -> str:
    """去掉整行注释与行尾注释(引号内的 # 不算)。"""
    s = line.rstrip()
    if s.lstrip().startswith("#"):
        return ""
    out = []
    quote = None
    for ch in s:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            out.append(ch)
            continue
        if ch == "#" and (not out or out[-1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _yaml_scalar(text: str):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return text


def _yaml_map(lines, i, indent):
    """解析一层 map(键在缩进 indent 上), 返回 (dict, 下一行下标)。"""
    out = {}
    while i < len(lines) and lines[i][0] == indent:
        text = lines[i][1]
        if text.startswith("- "):
            break
        key, sep, val = text.partition(":")
        if not sep:
            i += 1
            continue
        key = key.strip()
        val = val.strip()
        i += 1
        if val:
            out[key] = _yaml_scalar(val)
        elif i < len(lines) and lines[i][0] > indent:
            child, i = _yaml_nodes(lines, i, lines[i][0])
            out[key] = child
        else:
            out[key] = None
    return out, i


def _yaml_nodes(lines, i, indent):
    """解析一层(map 或 list), 返回 (值, 下一行下标)。"""
    if i >= len(lines):
        return None, i
    if lines[i][1].startswith("- "):
        items = []
        while i < len(lines) and lines[i][0] == indent and lines[i][1].startswith("- "):
            body = lines[i][1][2:].strip()
            i += 1
            if ":" in body:
                key, _, val = body.partition(":")
                item = {key.strip(): _yaml_scalar(val)}
                child_indent = indent + 2
                extra, i = _yaml_map(lines, i, child_indent)
                item.update(extra)
                items.append(item)
            else:
                items.append(_yaml_scalar(body))
        return items, i
    return _yaml_map(lines, i, indent)


def parse_yaml_subset(text: str):
    """极简 YAML 子集解析器(仓内没有 PyYAML)。

    只支持本仓模板用到的形态: 2 空格缩进的 map / list / 标量, 行内注释。
    行内数组(coder: [mini-9b])按字符串原样保留 —— 本仓用例不需要它的结构。
    """
    lines = []
    for raw in text.splitlines():
        s = _strip_yaml_comment(raw)
        if not s.strip():
            continue
        lines.append((len(s) - len(s.lstrip()), s.strip()))
    if not lines:
        return {}
    value, _ = _yaml_nodes(lines, 0, lines[0][0])
    return value


# --------------------------------------------------------------------------- SSOT 读取

def read_conf(path: Path) -> dict:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def conf_order(conf: dict) -> list:
    count = int(conf["MODEL_COUNT"])
    return [conf[f"MODEL_{i}_IDENTIFIER"] for i in range(1, count + 1)]


def parse_policy_mirror(path: Path) -> dict:
    """读 local-ops 策略的**镜像** ⇒ {modelKey: {"identifier":…, "context":…}}。

    ⚠ 仓内**没有 PyYAML**, 但 TOML 用标准库 `tomllib`(3.11+)。
    ⚠ 镜像不是真源 —— 真源在 local-ops 仓 `config/lms_identifiers.toml`;
      这里只是让仓内能把「策略 → conf → 网关」这条口径链闭合校验。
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
            out[key] = {"identifier": entry.get("identifier"), "context": entry.get("context")}
    return out


def code_only(script: str) -> str:
    """去掉注释行(只保留可执行代码), 用于"脚本里没有任何卸载动作"这类断言。"""
    return "\n".join(
        line for line in script.splitlines()
        if not line.strip().startswith("#")
    )


# --------------------------------------------------------------------------- 假 lms 桩

STUB_LMS = """#!/bin/sh
# 假 lms: 只记录 load 调用, ps 返回预置的 JSON。
case "$1" in
  ps)
    if [ -n "$FAKE_PS_FILE" ] && [ -f "$FAKE_PS_FILE" ]; then cat "$FAKE_PS_FILE"; fi
    ;;
  load)
    printf '%s\\n' "$*" >> "$FAKE_LOAD_FILE"
    ;;
esac
exit 0
"""


def local_entry(ident, *, context_length=None, parallel=4, ttl_ms=None, device=None):
    """造一条**与真机 `lms ps --json` 同形**的实例记录。

    ⚠ 必带嵌套对象("quantization")—— 旧实现用 `RS = "}"` 切 JSON,
      嵌套对象的右花括号会把 identifier 与 deviceIdentifier 切到**不同的块**
      ⇒ 设备信息丢失 ⇒ 对端实例被误判成本机在位。回归用例必须带着它。
    ⚠ 设备字段用 **`deviceIdentifier`**(真机口径: 本机 = null, 对端 = peer 的设备 id)
      —— 旧实现找的是 `"device"`(只有表格输出里才有)⇒ JSON 路径下永远匹配不到。
    """
    return {
        "type": "llm",
        "modelKey": EXPECTED_KEY[ident],
        "identifier": ident,
        "quantization": {"name": "Q4_K_M", "bits": 4},
        "deviceIdentifier": device,
        "contextLength": EXPECTED_CONTEXT[ident] if context_length is None else context_length,
        "parallel": parallel,
        "ttlMs": ttl_ms,
        "status": "idle",
    }


class FakeLmsRun:
    def __init__(self, tmp: Path, resident=(), conf_text=None, entries=None):
        self.tmp = tmp
        self.stub = tmp / "lms"
        self.stub.write_text(STUB_LMS, encoding="utf-8")
        self.stub.chmod(0o755)
        self.ps_file = tmp / "ps.json"
        if entries is None:
            entries = [local_entry(ident) for ident in resident]
        self.ps_file.write_text(json.dumps(entries), encoding="utf-8")
        self.load_file = tmp / "loads.log"
        self.conf = tmp / "resident.conf"
        if conf_text is None:
            text = CONF.read_text(encoding="utf-8")
            # 内存闸门交给环境变量控制(见 GUARD_MIN_FREE_MB), 这里把模型自身门槛清零
            text = re.sub(r"^(MODEL_\d+_MIN_FREE_MB)=.*$", r"\1=0", text, flags=re.M)
            conf_text = text
        self.conf.write_text(conf_text, encoding="utf-8")
        self.log = tmp / "guard.log"
        self.lock = tmp / "guard.lock"
        self.state = tmp / "guard.state"

    def run(self, *, min_free_mb="0", extra_env=None, args=()):
        env = dict(os.environ)
        env.update({
            "GUARD_CONF": str(self.conf),
            "GUARD_LOG": str(self.log),
            "GUARD_LOCK": str(self.lock),
            "GUARD_STATE": str(self.state),
            "GUARD_LMS": str(self.stub),
            "GUARD_MIN_FREE_MB": str(min_free_mb),
            "FAKE_PS_FILE": str(self.ps_file),
            "FAKE_LOAD_FILE": str(self.load_file),
        })
        if extra_env:
            env.update(extra_env)
        proc = subprocess.run(
            ["/bin/bash", str(GUARD), *args],
            capture_output=True, text=True, env=env,
            # ⚠⚠⚥ 2026-12-10 实测(台账 §0.53): 这里**必须**断 stdin + 给 timeout。
            #   守护脚本在某条路径上会去读 stdin ⇒ ⇒ 旧写法让子进程继承父进程的 stdin
            #   ⇒ ⇒ 本地(交互式)跑时它读终端 ⇒ ⇒ **永久阻塞** ⇒ ⇒ 整轮单测挂死
            #   ⇒ ⇒ 而 CI 里 stdin 是 /dev/null ⇒ ⇒ CI 从来看不见这个坑 ⇒ ⇒ 只能靠本地跑撞上。
            #   ⇒ ⇒ 两条都补上: stdin 断开(不给它读的机会) + timeout(读了就当失败, 不用整轮陪葬)。
            stdin=subprocess.DEVNULL, timeout=120,
        )
        return proc

    def loads(self) -> list:
        if not self.load_file.exists():
            return []
        return [line for line in self.load_file.read_text(encoding="utf-8").splitlines() if line.strip()]

    def log_text(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""


# --------------------------------------------------------------------------- 用例

class FilesExist(unittest.TestCase):
    def test_all_files_present(self):
        for path in (README, GUARD, CONF, PLIST, SYNC):
            with self.subTest(path=str(path.relative_to(REPO))):
                self.assertTrue(path.is_file(), f"{path} 不在仓库里")

    def test_scripts_executable(self):
        for path in (GUARD, SYNC):
            with self.subTest(path=path.name):
                self.assertTrue(os.access(path, os.X_OK), f"{path} 不可执行")

    def test_guard_script_syntax_ok(self):
        if shutil.which("bash") is None:
            self.skipTest("本机没有 bash")
        proc = subprocess.run(["bash", "-n", str(GUARD)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"语法错: {proc.stderr}")

    def test_sync_script_syntax_ok(self):
        if shutil.which("bash") is None:
            self.skipTest("本机没有 bash")
        proc = subprocess.run(["bash", "-n", str(SYNC)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"语法错: {proc.stderr}")


class GuardContract(unittest.TestCase):
    """守护脚本的静态契约: 顺序 / 禁止批量卸载 / 不散落口径。"""

    def setUp(self):
        self.body = GUARD.read_text(encoding="utf-8")
        self.code = code_only(self.body)
        self.conf = read_conf(CONF)

    def test_no_unload_at_all_in_code(self):
        # 注释里可以写"为什么禁止批量卸载", 但代码里一个卸载动作都不能有:
        # lms 的批量卸载形态会连带卸载 LM Link 对端 y7000p 的模型。
        self.assertNotIn("unload", self.code.lower(), "守护脚本的代码里出现了 unload")
        self.assertNotIn("unload --all", self.body, "守护脚本里出现了批量卸载的调用形态")

    def test_load_order_is_qwen_then_gemma_then_glm_ocr(self):
        # 顺序的唯一真源是 SSOT 里的 MODEL_<序号> 升序; 脚本必须按序号升序遍历。
        self.assertEqual(conf_order(self.conf), EXPECTED_ORDER, "SSOT 里的顺序必须是 qwen -> gemma -> glm-ocr")
        self.assertRegex(self.code, r"for \(\( i = 1; i <= model_count; i\+\+ \)\)",
                         "脚本必须按 MODEL_<序号> 升序遍历(不得自带另一套顺序)")

    def test_identifiers_and_contexts_live_only_in_ssot(self):
        # 注释里可以说明这三个 id 是什么, 但代码里不能写死(SSOT 在 conf)。
        for ident, ctx in EXPECTED_CONTEXT.items():
            self.assertNotIn(ident, self.code, f"{ident} 不应写死在脚本代码里(SSOT 在 conf)")
            self.assertEqual(int(self.conf[f"MODEL_{EXPECTED_ORDER.index(ident) + 1}_CONTEXT"]), ctx)
        self.assertIn('-c "$ctx"', self.code, "上下文长度必须来自 SSOT 变量")
        self.assertNotRegex(self.code, r"-c\s+\d{4,}", "上下文长度不得写死在脚本里")

    def test_memory_gate_and_lock_present(self):
        self.assertIn("mem_available_mb", self.code, "必须有内存闸门")
        self.assertIn("mkdir \"$GUARD_LOCK\"", self.code, "必须有 mkdir 原子锁")
        self.assertIn("skip_low_memory", self.code, "内存不足必须跳过并记录")
        self.assertIn("set -u", self.code, "必须带 set -u")
        self.assertNotIn("set -e", self.code, "不能用 set -e(单次 lms 失败不应中断整轮)")

    def test_log_is_structured_and_greppable(self):
        self.assertIn("event=", self.code, "日志必须是可 grep 的 event= 结构")


class SsotContents(unittest.TestCase):
    def setUp(self):
        self.conf = read_conf(CONF)

    def test_three_models_with_expected_keys_and_contexts(self):
        self.assertEqual(int(self.conf["MODEL_COUNT"]), 3)
        for i, ident in enumerate(EXPECTED_ORDER, start=1):
            self.assertEqual(self.conf[f"MODEL_{i}_IDENTIFIER"], ident)
            self.assertEqual(self.conf[f"MODEL_{i}_KEY"], EXPECTED_KEY[ident])
            self.assertEqual(int(self.conf[f"MODEL_{i}_CONTEXT"]), EXPECTED_CONTEXT[ident])

    def test_context_of_gemma_is_not_the_metal_killer(self):
        # 131072 会打爆 Metal(实测致 LM Studio 崩溃) —— 口径必须锁在 65536。
        self.assertEqual(int(self.conf["MODEL_2_CONTEXT"]), 65536)

    def test_identifiers_match_gateway_routes(self):
        doc = parse_yaml_subset(GATEWAY.read_text(encoding="utf-8"))
        routes = {}
        for entry in doc["model_list"]:
            params = entry.get("litellm_params") or {}
            model = params.get("model") or ""
            routes[entry["model_name"]] = model.split("/", 1)[1] if model.startswith("openai/") else model
        for route, ident in GATEWAY_ROUTES.items():
            self.assertEqual(routes.get(route), ident, f"网关路由 {route} 的上游 id 与守护口径不一致")
        self.assertEqual(sorted(routes[route] for route in GATEWAY_ROUTES), sorted(conf_order(read_conf(CONF))))

    def test_gateway_routes_also_match_the_local_ops_policy(self):
        # ⚠ 2026-12-08: 口径链要闭合 —— **网关路由 ⇄ conf ⇄ local-ops 策略**。
        #   conf 的 IDENTIFIER / CONTEXT 现在是「按 local-ops 策略生成」的
        #   ⇒ 策略改了必须一路走到网关, 否则又是一份各自为政的数据。
        policy = parse_policy_mirror(POLICY_MIRROR)
        conf = read_conf(CONF)
        for route, ident in GATEWAY_ROUTES.items():
            model_key = EXPECTED_KEY[ident]
            self.assertIn(model_key, policy, f"策略镜像里没有 {model_key}")
            self.assertEqual(policy[model_key]["identifier"], ident,
                             f"网关路由 {route} 的上游 id 与 local-ops 策略({model_key})不一致")
            self.assertEqual(policy[model_key]["context"], EXPECTED_CONTEXT[ident],
                             f"{model_key} 的上下文与既定口径不一致")
            index = EXPECTED_ORDER.index(ident) + 1
            self.assertEqual(conf[f"MODEL_{index}_IDENTIFIER"], ident)
            self.assertEqual(int(conf[f"MODEL_{index}_CONTEXT"]), EXPECTED_CONTEXT[ident])


class PlistTemplate(unittest.TestCase):
    def setUp(self):
        self.text = PLIST.read_text(encoding="utf-8")

    def test_plist_parses_and_has_required_keys(self):
        import plistlib
        d = plistlib.loads(self.text.encode("utf-8"))
        self.assertEqual(d["Label"], "com.fleetops.lmstudio-resident-guard")
        self.assertTrue(d["RunAtLoad"])
        self.assertEqual(d["KeepAlive"], {"SuccessfulExit": False}, "KeepAlive 必须用 SuccessfulExit=false")
        self.assertGreaterEqual(d["StartInterval"], 60, "巡检周期至少 60 秒")
        self.assertGreaterEqual(d["ThrottleInterval"], 60)
        self.assertIn("__HOME__/.local/bin/lmstudio-resident-guard.sh", d["ProgramArguments"])
        self.assertTrue(d["StandardOutPath"].startswith("__HOME__/"))
        self.assertTrue(d["StandardErrorPath"].startswith("__HOME__/"))

    def test_placeholders_are_the_conventional_ones(self):
        found = set(re.findall(r"__[A-Z_]+__", self.text))
        self.assertTrue(found <= {"__HOME__", "__USER__"}, f"出现未知占位符: {found}")

    def test_user_domain_note_present(self):
        # 中枢是用户域 LaunchAgent(可写家目录), 与 unit-mac-04 的系统域不同 —— 注释里要写清。
        self.assertIn("用户域", self.text)
        self.assertIn("sudo", self.text)


class SyncScript(unittest.TestCase):
    def setUp(self):
        self.body = SYNC.read_text(encoding="utf-8")

    def test_check_mode_exists_and_signals_drift(self):
        self.assertIn("--check", self.body)
        self.assertIn('MODE="check"', self.body)
        self.assertRegex(self.body, r'exit "\$drift"', "有漂移时必须以 1 退出")

    def test_check_mode_is_read_only(self):
        # check 分支在 push 分支之前, 且 check 分支里没有写动作(scp / install / cp)。
        check_at = self.body.index('if [ "$MODE" = "check" ]; then')
        push_at = self.body.index('# ---------- push 模式 ----------')
        check_block = self.body[check_at:push_at]
        for token in ("scp ", "install ", "cp ", "rm ", "launchctl bootstrap"):
            self.assertNotIn(token, check_block, f"--check 分支里不能出现写动作: {token}")

    def test_no_interactive_sudo_is_faked(self):
        # 作业是用户域 LaunchAgent, 不需要 sudo; 若将来需要, 必须明确报"需要人工执行"。
        self.assertNotRegex(self.body, r"^\s*sudo\b", "脚本不得直接调用 sudo")
        self.assertIn("需要人工", self.body, "失败路径必须明确报出需要人工执行的那一步")

    def test_sync_covers_the_guard_and_its_ssot(self):
        self.assertIn("bin/lmstudio-resident-guard.sh", self.body)
        self.assertIn("conf/lmstudio-resident-models.conf", self.body)
        self.assertIn('JOB="com.fleetops.lmstudio-resident-guard"', self.body)
        self.assertIn("launchd/$JOB.plist", self.body)

    def test_sync_installs_the_local_ops_lms_resident_job(self):
        # ⚠ 2026-12-09(裁决 B: 形状纠正权归策略读取层): 中枢的形状纠正作业
        #   也必须由本脚本装 ⇒ 否则换盘/重装系统它就丢了(本轮之前是手工装的)。
        self.assertIn("com.local.lms-resident", self.body)
        self.assertIn("local-ops/launchd/unit-mac-03/com.local.lms-resident.plist", self.body)
        self.assertIn("local-ops/config/aictl/lms-resident.unit-mac-03.yaml", self.body)

    def test_the_plist_source_is_the_remote_local_ops_repo_not_a_local_copy(self):
        # ⚠ 本仓**不许**留第二份 plist(留副本 = 第二份真源 = 又一次口径分裂)
        #   ⇒ 真源在中枢的 local-ops 仓 ⇒ 脚本从 $REMOTE_HOME/$LMS_RESIDENT_PLIST_REL 取。
        local_plists = sorted(p.name for p in (HOST_DIR / "launchd").iterdir())
        self.assertNotIn("com.local.lms-resident.plist", local_plists,
                         "本仓不得留 lms-resident plist 的副本(真源在中枢的 local-ops 仓)")
        self.assertRegex(self.body, r"\$REMOTE_HOME/\$LMS_RESIDENT_PLIST_REL")

    def test_missing_remote_plist_fails_loudly_instead_of_faking_success(self):
        # ⚠ 中枢的 local-ops 若落后 ⇒ 那个仓里没这个 plist ⇒ 必须报错退出, 不许假成功。
        self.assertIn("中枢的 local-ops 仓里缺东西", self.body)
        self.assertIn("先在中枢上同步 local-ops", self.body)

    def test_idempotency_contract_is_explicit_for_all_jobs(self):
        # ⚠ 三个作业同一套口径: plist 内容一致且作业已加载 ⇒ **完全不动**
        #   ⇒ 连跑两次, 第二次一定无副作用(也不会打断正在跑的一轮 load)。
        #   三个作业 = resident-guard / local-ops lms-resident / 自然漂移证据采集器。
        self.assertEqual(self.body.count("已一致且已加载 ⇒ 不动(幂等)"), 3,
                         "三个作业都必须是幂等路径")
        self.assertIn("com.fleetops.lm-drift-pair", self.body)

    def test_file_delivery_is_idempotent_too(self):
        # ⚠⚠ 2026-12-09: 作业层幂等还不够 —— **文件下发层**也必须幂等:
        #   目标文件内容与已装的一致 ⇒ 不 scp、不写盘、不留 .bak
        #   ⇒ 连跑两次的第二个 run 在文件层也是零副作用(mtime 不变、.bak 不增)。
        #   ⇒ 两个落点: FILES 循环(守护脚本) + conf 落盘(按真源生成的那份)。
        self.assertEqual(self.body.count("已一致 ⇒ 不写(幂等)"), 2,
                         "FILES 循环与 conf 落盘都必须是「一致就不写」的路径")
        # 判据必须是 sha 比对(内容一致), 不能靠 mtime/时间戳。
        self.assertRegex(self.body, r"local_sha=.*\n.*cur_sha=.*\n.*if \[ \"\$cur_sha\" = \"\$local_sha\" \]",
                         "FILES 循环必须先比 sha 再决定写不写")
        self.assertRegex(self.body, r"conf_stage_sha=.*\n.*conf_cur_sha=.*\n.*if \[ \"\$conf_stage_sha\" = \"\$conf_cur_sha\" \]",
                         "conf 落盘必须先比 sha 再决定写不写")

    def test_file_write_path_is_still_reachable(self):
        # ⚠ 幂等不等于「永远不写」—— 变了必须真写, 且仍然留 .bak(可回滚)。
        self.assertIn("cp -p '$dst' '$dst.bak-$TS'", self.body)
        self.assertIn("cp -p '$REMOTE_CONF_FILE' '$REMOTE_CONF_FILE.bak-$TS'", self.body)

    def test_bak_is_only_left_when_content_actually_changed(self):
        # ⚠⚠ .bak 语义必须统一成「**内容真的变了**才留旧版」。
        #   否则「内容一致、只是作业没加载」这条补救路径会每次堆一个内容相同的 .bak
        #   ⇒ 既污染落点目录, 又让「幂等 ⇒ .bak 不增」这条判据站不住。
        self.assertIn("guard_changed", self.body)
        self.assertIn("lms_res_changed", self.body)
        self.assertRegex(self.body, r"if \[ '\$guard_changed' = 1 \]; then\n\s+if \[ -f '\$REMOTE_AGENTS/\$JOB\.plist' \]")
        self.assertRegex(self.body, r"if \[ '\$lms_res_changed' = 1 \]; then\n\s+if \[ -f '\$REMOTE_AGENTS/\$LMS_RESIDENT_JOB\.plist' \]")

    def test_unchanged_plist_is_not_rewritten_when_only_reloading(self):
        # ⚠⚠⚠ 「内容一致、只是作业没加载」⇒ 只需 bootout+bootstrap 把作业装回去,
        #   **不许重写 plist** ⇒ 否则白改 mtime(严格幂等就断了)。
        #   ⇒ plist 的写动作必须被 guard_changed / lms_res_changed 门住。
        body = self.body
        guard_write = body.index("cp /tmp/$JOB.plist '$REMOTE_AGENTS/$JOB.plist'")
        guard_guard = body.index("if [ '$guard_changed' = 1 ]; then", body.index("安装 launchd 作业"))
        self.assertLess(guard_guard, guard_write, "guard plist 的写动作必须在 guard_changed 门内")
        lms_write = body.index("cat '$lms_res_src' > '$REMOTE_AGENTS/$LMS_RESIDENT_JOB.plist'")
        lms_guard = body.index("if [ '$lms_res_changed' = 1 ]; then", body.index("安装 local-ops 作业"))
        self.assertLess(lms_guard, lms_write, "lms-resident plist 的写动作必须在 lms_res_changed 门内")

    def test_sync_never_loads_models(self):
        self.assertNotIn("lms load", code_only(self.body), "同步脚本不负责载入模型(那是守护脚本的事)")

    def test_sync_installs_the_drift_pair_collector(self):
        # ⚠ 2026-12-09: 自然漂移**没有固定时刻** ⇒ ⇒ 成对证据必须**无人值守**采集
        #   ⇒ ⇒ 采集器必须由本脚本装(否则换盘/重装系统它就丢了)。
        self.assertIn("com.fleetops.lm-drift-pair", self.body)
        self.assertIn("bin/lm-drift-pair.py", self.body)
        self.assertIn("launchd/$DRIFT_PAIR_JOB.plist", self.body)

    def test_drift_pair_collector_is_read_only(self):
        # ⚠⚠⚥ 采集器**绝不能制造漂移** —— 真实漂移刻意不在生产制造
        #   (制造它会让网关在窗口里落到错模型 = §0.19 的事故模式)
        #   ⇒ ⇒ 它只读两个日志、只写自己的证据文件 ⇒ ⇒ 不许碰模型。
        collector = (HOST_DIR / "bin" / "lm-drift-pair.py").read_text(encoding="utf-8")
        code = code_only(collector)
        for token in ("lms load", "lms unload", "lms ps", "subprocess", "os.system"):
            self.assertNotIn(token, code,
                             f"采集器只许读日志, 不许有任何模型/命令动作: {token}")
        # 它必须只写自己的证据文件与状态文件。
        self.assertIn("evidence_path()", collector)
        self.assertIn("state_path()", collector)

    def test_guard_rejects_error_text_as_instance_data(self):
        # ⚠⚠⚥ 2026-12-09: 实测中枢 `lms ps` 在 LM Link peer 超时时 rc=1 + stdout 空
        #   ⇒ ⇒ 正常走 `[ -n ]` 判失败 ⇒ ⇒ 整轮跳过(lms_ps_failed)⇒ ⇒ 不会误判漂移。
        #   ⚠ 但若某个 CLI 版本把错误写进 **stdout**, 表格回退会把它当实例表解析
        #   ⇒ ⇒ 形状全判 unknown ⇒ ⇒ 可能误判「漂移」或「不在位」⇒ ⇒ 须显式拒收。
        body = GUARD.read_text(encoding="utf-8")
        self.assertRegex(body, r"\*Error\*\|\*error\*\|\*ERROR\*\)",
                         "守护必须显式拒收错误文本当实例数据")
        self.assertIn("event=lms_ps_failed", body,
                      "读不到时必须报 lms_ps_failed 并整轮跳过")

    def test_guard_retries_the_instance_read(self):
        # ⚠⚠ 2026-12-09(中枢实测): `lms ps` 偶发失败并返回**空 stdout**
        #   (LM Link peer 保活超时 / 与并发 lms 调用撞车)
        #   ⚠ 实测**立即重试 100% 成功、间隔 0 秒** ⇒ ⇒ 故障是**瞬时抖动**
        #   ⇒ ⇒ 守护必须重试 ⇒ ⇒ 否则一次抖动就丢掉一整轮巡检
        #   ⇒ ⇒ 漂移撞上那一轮就观测不到 ⇒ ⇒ 与纠正动作配不成对。
        body = GUARD.read_text(encoding="utf-8")
        self.assertIn("GUARD_PS_ATTEMPTS", body, "守护必须有实例面读取的重试预算")
        self.assertRegex(body, r"for \(\( attempt = 1; attempt <= GUARD_PS_ATTEMPTS; attempt\+\+ \)\)",
                         "读取必须放进重试循环")
        self.assertIn("sleep 1", body, "重试之间要有一点退避")


class GuardBehaviour(unittest.TestCase):
    """用假 lms 驱动守护脚本 —— 真实机器上不会执行任何 lms load。"""

    def test_loads_missing_models_in_required_order(self):
        with tempfile.TemporaryDirectory() as td:
            run = FakeLmsRun(Path(td))
            proc = run.run()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            loads = run.loads()
            self.assertEqual(len(loads), 3, f"三个都缺时应载三个: {loads}")
            for line, ident in zip(loads, EXPECTED_ORDER):
                self.assertIn(f"--identifier {ident}", line)
                self.assertIn(f"-c {EXPECTED_CONTEXT[ident]}", line)
                self.assertIn(EXPECTED_KEY[ident], line)

    def test_no_load_when_all_resident(self):
        with tempfile.TemporaryDirectory() as td:
            run = FakeLmsRun(Path(td), resident=EXPECTED_ORDER)
            proc = run.run()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(run.loads(), [], "全都在位时不得重复载入")
            self.assertIn("event=resident", run.log_text())

    def test_only_missing_models_are_loaded(self):
        with tempfile.TemporaryDirectory() as td:
            run = FakeLmsRun(Path(td), resident=["glm-ocr"])
            proc = run.run()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            loads = run.loads()
            self.assertEqual(len(loads), 2, f"只该补两个: {loads}")
            self.assertIn("--identifier qwen/qwen3-vl-4b", loads[0])
            self.assertIn("--identifier google/gemma-4-e4b", loads[1])

    def test_low_memory_skips_round_without_loading(self):
        with tempfile.TemporaryDirectory() as td:
            run = FakeLmsRun(Path(td))
            proc = run.run(min_free_mb="999999")
            self.assertEqual(proc.returncode, 0, "内存不足是正常跳过, 返回 0(否则 launchd 会刷屏重拉)")
            self.assertEqual(run.loads(), [], "内存不足时不得硬塞")
            self.assertIn("event=skip_low_memory", run.log_text())

    def test_lock_prevents_concurrent_second_instance(self):
        with tempfile.TemporaryDirectory() as td:
            run = FakeLmsRun(Path(td))
            run.lock.mkdir(parents=True)
            (run.lock / "pid").write_text(str(os.getpid()), encoding="utf-8")  # 活着的 pid => 锁被占用
            proc = run.run()
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(run.loads(), [], "锁被占用时不得载入")
            self.assertIn("event=lock_busy", run.log_text())

    def test_stale_lock_is_reclaimed(self):
        with tempfile.TemporaryDirectory() as td:
            run = FakeLmsRun(Path(td))
            run.lock.mkdir(parents=True)
            (run.lock / "pid").write_text("999999", encoding="utf-8")  # 不存在的 pid => 残留锁
            proc = run.run()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("event=stale_lock", run.log_text())
            self.assertEqual(len(run.loads()), 3, "残留锁应被清掉后正常执行")

    def test_missing_conf_is_hard_error(self):
        with tempfile.TemporaryDirectory() as td:
            run = FakeLmsRun(Path(td))
            run.conf.unlink()
            proc = run.run()
            self.assertEqual(proc.returncode, 1, "SSOT 缺失属于硬错误")
            self.assertIn("event=conf_missing", run.log_text())

    def test_log_line_is_structured(self):
        with tempfile.TemporaryDirectory() as td:
            run = FakeLmsRun(Path(td))
            run.run()
            for line in run.log_text().splitlines():
                if not line.strip():
                    continue
                self.assertRegex(line, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z level=(INFO|WARN|ERROR) host=unit-mac-03 pid=\d+ event=")


class PeerDetectionRegression(unittest.TestCase):
    """⚠ 2026-12-09 回归: 对端 LM Link peer 的实例**不算本机在位**。

    旧实现有两个叠加的 bug:
      (1) `RS = "}"` 切 JSON ⇒ 嵌套对象把 identifier 与 deviceIdentifier 切到不同的块;
      (2) 找的是 `"device"`, 而真机 JSON 里是 **`deviceIdentifier`**。
    ⇒ 合起来: 对端实例被判成「本机在位」⇒ 守护不补本地副本
    ⇒ ⇒ 网关请求会落到对端实例(形状不同, 且对端会慢性掉线)。
    """

    def test_peer_only_identifier_triggers_local_reload(self):
        with tempfile.TemporaryDirectory() as td:
            entries = [local_entry("glm-ocr", device="120b7395cfa289d56d2cce7084c17b35")]
            run = FakeLmsRun(Path(td), entries=entries)
            proc = run.run()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("event=peer_only", run.log_text(), "对端实例必须被报成 peer_only")
            loads = run.loads()
            self.assertEqual(len(loads), 3, f"peer 只算半个 ⇒ 本地副本必须补齐: {loads}")
            self.assertIn("--identifier glm-ocr", loads[2])

    def test_local_instance_is_detected_as_local(self):
        with tempfile.TemporaryDirectory() as td:
            entries = [local_entry(ident) for ident in EXPECTED_ORDER]
            run = FakeLmsRun(Path(td), entries=entries)
            proc = run.run()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(run.loads(), [], "本机在位就不得重复载入")
            self.assertNotIn("event=peer_only", run.log_text())


class ShapeCheckTests(unittest.TestCase):
    """⚠ 2026-12-09: 形状核对(只观测, 不纠正)。

    §0.21 的事故: 常驻实例的形状被加载器按旧硬编码口径改成 ctx 32768 / parallel 1 /
    ttl 1800, 而守护**只按 identifier 判在位** ⇒ 形状被改坏了也看不出来。
    ⇒ 现在核对 ctx / parallel / ttl 三项, 漂移必须可见。
    """

    def test_shape_ok_when_all_three_match_the_ssot(self):
        with tempfile.TemporaryDirectory() as td:
            entries = [local_entry(ident) for ident in EXPECTED_ORDER]
            run = FakeLmsRun(Path(td), entries=entries)
            proc = run.run()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            log = run.log_text()
            self.assertNotIn("event=shape_drift", log)
            self.assertEqual(log.count("event=shape_ok"), 3, f"三个都该报 shape_ok: {log}")

    def test_shape_drift_on_context_parallel_and_ttl_is_reported(self):
        with tempfile.TemporaryDirectory() as td:
            entries = [
                local_entry("qwen/qwen3-vl-4b"),
                # ⚠ 这就是 §0.21 的现场形状: ctx 32768(SSOT 65536) / parallel 1(SSOT 4)
                #   / ttl 1800000ms(SSOT 常驻=无 ttl)
                local_entry("google/gemma-4-e4b", context_length=32768, parallel=1, ttl_ms=1800000),
                local_entry("glm-ocr"),
            ]
            run = FakeLmsRun(Path(td), entries=entries)
            proc = run.run()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            log = run.log_text()
            self.assertIn("event=shape_drift", log, "形状漂移必须可见")
            self.assertIn("drift=ctx parallel ttl", log, "三项漂移必须一次报全")
            self.assertIn("observed_ctx=32768", log)
            self.assertIn("expected_ctx=65536", log)
            self.assertIn("observed_parallel=1", log)
            self.assertIn("observed_ttl=1800000", log)
            self.assertIn("drifted=1", log, "summary 必须带漂移计数")

    def test_shape_drift_does_not_trigger_an_unload(self):
        # ⚠ 纠正需要卸载, 而本脚本的硬约束是「代码里不许出现任何卸载动作」
        #   (批量卸载会连带卸载 LM Link 对端 y7000p 的模型)
        #   ⇒ 形状核对**只上报**, 纠正权留给策略表的读取层。
        with tempfile.TemporaryDirectory() as td:
            entries = [
                local_entry("qwen/qwen3-vl-4b"),
                local_entry("google/gemma-4-e4b", context_length=32768),
                local_entry("glm-ocr"),
            ]
            run = FakeLmsRun(Path(td), entries=entries)
            run.run()
            self.assertEqual(run.loads(), [], "形状漂移不得触发重载(只观测)")
            self.assertNotIn("unload", run.log_text().lower(), "守护不得对实例做卸载动作")


if __name__ == "__main__":
    unittest.main()
