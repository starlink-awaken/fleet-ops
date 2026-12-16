#!/usr/bin/env python3
"""sync_lms_policy.py —— 从 local-ops 的模型策略生成中枢守护 conf 的 IDENTIFIER / CONTEXT。

为什么需要它(2026-12-08 口径裁决)：
  **模型策略的 SSOT 收在 local-ops 仓**(`config/lms_identifiers.toml`)——
  业务 identifier + context + parallel + ttl 全部以那一份为唯一真源。
  本仓(fleet-ops)的中枢守护配置 `hosts/unit-mac-03/conf/lmstudio-resident-models.conf`
  里那两列**不再手写**，改为「按它生成」⇒ 两边不会再各自漂移。

⚠ 字段归属边界(改之前先读)：
  · **由本脚本生成**(来自 local-ops 策略)：
      `MODEL_<序号>_IDENTIFIER` —— 对外业务 identifier(网关按这个 id 请求)
      `MODEL_<序号>_CONTEXT`    —— 上下文长度(lms load -c 的取值)
      `MODEL_<序号>_PARALLEL`   —— 并行度(lms load --parallel 的取值)；**未登记 ⇒ 空值**
      `MODEL_<序号>_TTL`        —— 空闲过期秒数(lms load --ttl 的取值)；**空值 = 常驻**
  · **属于 fleet-ops 侧，保留在 conf 里，本脚本不碰**：
      `MODEL_<序号>_KEY`                —— LM Studio 的 modelKey(lms load 的位置参数)
      `MODEL_<序号>_MIN_FREE_MB`         —— 载入前要求的最小可用内存(运维参数)
      `RESIDENT_REQUIRE_LOCAL`           —— 判定口径(是否只认本机 Device=Local)
      `RESIDENT_RELOAD_COOLDOWN`         —— 同一 identifier 两次载入的最小间隔(运维参数)

⚠ 镜像文件不是第二份真源：
  `hosts/unit-mac-03/conf/lms-model-policy.toml` 是 local-ops `config/lms_identifiers.toml`
  的**只读镜像**，只为让 CI(没有 local-ops 仓)也能校验。
  **真源永远是 local-ops 的 `config/lms_identifiers.toml`**；部署时以中枢上的真源为准。

用法：
  sync_lms_policy.py --check              # 只比对漂移(退出码 1 = 有漂移)，不写任何东西
  sync_lms_policy.py --write              # 按策略重写 conf 里的 IDENTIFIER / CONTEXT
  sync_lms_policy.py --policy <path> --conf <path> --check

⚠ 需要 Python 3.11+ 的标准库 `tomllib`(仓内不引第三方依赖)。
⚠ 生成是**按 modelKey 对齐**的：local-ops 策略的键 ↔ conf 的 `MODEL_<序号>_KEY`，
  两者必须一一对应；conf 里的某个模型在策略里查不到 ⇒ **报错退出非 0**(不许悄悄跳过)。
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - 只在 <3.11 的解释器上发生
    tomllib = None

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONF = REPO_ROOT / "hosts" / "unit-mac-03" / "conf" / "lmstudio-resident-models.conf"
# ⚠ 默认真源路径按仓内约定写成 ../local-ops/...；中枢上的实际部署路径是
#   ~/local-ops/config/lms_identifiers.toml ⇒ 部署时用 --policy / 环境变量显式指定。
DEFAULT_POLICY = REPO_ROOT.parent / "local-ops" / "config" / "lms_identifiers.toml"
POLICY_ENV = "LOCAL_OPS_LMS_POLICY"

GENERATED_FIELDS = ("IDENTIFIER", "CONTEXT", "PARALLEL", "TTL")
_FIELD_RE = re.compile(r"^(MODEL_(\d+)_(IDENTIFIER|CONTEXT|PARALLEL|TTL))=(.*)$")


def fail(message: str, code: int = 2) -> "None":
    print(f"!! {message}", file=sys.stderr)
    raise SystemExit(code)


def load_policy(path: Path) -> dict:
    """读 local-ops 的策略表 ⇒ {modelKey: {"identifier": str, "context": int|None, …}}。

    ⚠ 只认 `[models.<key>]` 新结构与旧的 `[identifiers]` 扁平表；
      旧结构没有 context ⇒ 调用方会明确报错(不能编一个上下文长度出来)。

    ⚠ 2026-12-09: 一并读 `parallel` 与 `ttl` ——
      `ttl` 缺省 = **常驻**(策略表语义: 不传 --ttl ⇒ 永不过期);
      `ttl` 键存在但取值非法 ⇒ 当「未登记」(调用方兜底)⇒ 与 local-ops 侧口径一致。
    """
    if tomllib is None:
        fail("需要 Python 3.11+ 的 tomllib(标准库)，当前解释器没有")
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except OSError as exc:
        fail(f"读不到策略文件 {path}: {exc}")
    except tomllib.TOMLDecodeError as exc:
        fail(f"策略文件解析失败 {path}: {exc}")

    out: dict = {}
    models = data.get("models")
    if isinstance(models, dict):
        for key, entry in models.items():
            if not isinstance(key, str) or not isinstance(entry, dict):
                continue
            key = key.strip()
            identifier = str(entry.get("identifier") or "").strip()
            if not key or not identifier:
                continue
            out[key] = {
                "identifier": identifier,
                "context": entry.get("context"),
                "parallel": entry.get("parallel"),
                # ⚠ ttl 缺省 = 常驻 ⇒ 这里存 None, 由 plan() 渲染成空值。
                "ttl": entry.get("ttl"),
            }
    legacy = data.get("identifiers")
    if isinstance(legacy, dict):
        for key, value in legacy.items():
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            key, value = key.strip(), value.strip()
            if not key or not value:
                continue
            out.setdefault(key, {"identifier": value, "context": None, "parallel": None, "ttl": None})
    return out


def read_conf(text: str) -> dict:
    """读 conf 的 KEY=VALUE ⇒ {键: 值}。"""
    out: dict = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip()
    return out


def model_entries(conf: dict) -> list:
    """conf 里的模型清单 ⇒ [(序号, modelKey)]（按 MODEL_COUNT 升序）。"""
    count_raw = conf.get("MODEL_COUNT", "")
    if not count_raw.isdigit():
        fail(f"conf 缺 MODEL_COUNT 或不是数字: {count_raw!r}")
    count = int(count_raw)
    entries = []
    for index in range(1, count + 1):
        model_key = conf.get(f"MODEL_{index}_KEY", "")
        if not model_key:
            fail(f"conf 缺 MODEL_{index}_KEY")
        entries.append((index, model_key))
    return entries


def plan(conf_text: str, policy: dict) -> dict:
    """算出每个序号该有的 IDENTIFIER / CONTEXT / PARALLEL / TTL。

    ⚠ **按 modelKey 对齐**：conf 的 `MODEL_<序号>_KEY` ⇒ 策略里的同名键。
      查不到 ⇒ 报错退出(不许悄悄沿用旧值 —— 那就是两份数据)。

    ⚠ 2026-12-09 起生成四列:
      · `IDENTIFIER` —— 对外业务 identifier
      · `CONTEXT`    —— 上下文长度(必须登记且为正整数，否则报错)
      · `PARALLEL`   —— 并行度；**未登记 ⇒ 空值**(守护跳过并行度核对)
      · `TTL`        —— 空闲过期秒数；**缺省 = 常驻 ⇒ 空值**(守护期望 ttlMs 为 null)
                        ⚠ 策略里 `ttl` 键存在但取值非法 ⇒ **报错退出**(不许与「常驻」混淆:
                          一个是"确定常驻", 一个是"不知道" ⇒ 对守护的动作完全不同)。
    """
    conf = read_conf(conf_text)
    planned: dict = {}
    missing: list = []
    conf_keys = {model_key for _index, model_key in model_entries(conf)}
    for index, model_key in model_entries(conf):
        entry = policy.get(model_key)
        if entry is None:
            missing.append(f"MODEL_{index}_KEY={model_key}")
            continue
        context = entry.get("context")
        if not isinstance(context, int) or isinstance(context, bool) or context <= 0:
            missing.append(f"MODEL_{index}_KEY={model_key}(策略里没有可用的 context)")
            continue
        parallel = entry.get("parallel")
        if parallel is not None and (isinstance(parallel, bool) or not isinstance(parallel, int) or parallel <= 0):
            parallel = None
        ttl = entry.get("ttl")
        if ttl is not None and (isinstance(ttl, bool) or not isinstance(ttl, int) or ttl <= 0):
            missing.append(f"MODEL_{index}_KEY={model_key}(策略里的 ttl 非法: {ttl!r})")
            continue
        planned[index] = {
            "IDENTIFIER": entry["identifier"],
            "CONTEXT": str(context),
            "PARALLEL": "" if parallel is None else str(parallel),
            "TTL": "" if ttl is None else str(ttl),
        }
    if missing:
        fail("策略里缺少这些模型 ⇒ 无法生成 conf 的 IDENTIFIER / CONTEXT / PARALLEL / TTL: " + "; ".join(missing))
    # ⚠ 2026-12-09 反向检查: 策略里登记了、**conf 里没有**的模型。
    #   ⇒ 它不会被中枢常驻守护加载 ⇒ 网关按那个 id 请求会 404 / 静默回落。
    #   ⇒ ⇒ 不许静默放过 ⇒ 报错退出非 0(两条路都要堵)。
    #   ⚠ 放在「正向」检查之后 ⇒ 这样「conf 里的模型策略没登记」仍先报原来那条错,
    #   只有正向齐了才报反向 ⇒ 错误信息指向最根本的那一条。
    extra = sorted(key for key in policy if key not in conf_keys)
    if extra:
        fail("策略里登记了这些模型, 但中枢 conf 的 MODEL_<序号>_KEY 里没有 ⇒ "
             "它们不会被常驻守护加载(网关按该 id 请求会 404): " + "; ".join(extra))
    return planned


def render(conf_text: str, planned: dict) -> str:
    """把 conf 里的 IDENTIFIER / CONTEXT 行换成生成值，其余行逐字保留。"""
    out = []
    for raw in conf_text.splitlines(keepends=True):
        body = raw.rstrip("\r\n")
        ending = raw[len(body):]
        match = _FIELD_RE.match(body)
        if match:
            index = int(match.group(2))
            field = match.group(3)
            if index in planned and field in planned[index]:
                body = f"{match.group(1)}={planned[index][field]}"
        out.append(body + ending)
    return "".join(out)


def diff_lines(conf_text: str, planned: dict) -> list:
    """当前 conf 与生成值的差异 ⇒ [说明, …]（空列表 = 无漂移）。

    ⚠ 2026-12-09: **区分「字段缺省」与「字段存在但取值为空」** ——
      `MODEL_<n>_TTL=`(空) = 常驻; `MODEL_<n>_TTL` 这一行整个不存在 = 未登记
      ⇒ 两者对守护的动作不同 ⇒ 缺省必须报成漂移(而不是与空值同论)。
    """
    current = read_conf(conf_text)
    lines = []
    for index in sorted(planned):
        for field in GENERATED_FIELDS:
            want = planned[index][field]
            key = f"MODEL_{index}_{field}"
            have = current.get(key)
            if have is None:
                lines.append(f"  {key}: 缺失 ⇒ 应为 {want!r}")
            elif have != want:
                lines.append(f"  {key}: 现在 {have!r} ⇒ 应为 {want!r}")
    return lines


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="从 local-ops 的模型策略生成/校验中枢守护 conf 的 IDENTIFIER / CONTEXT",
    )
    parser.add_argument("--policy", default=os.environ.get(POLICY_ENV) or str(DEFAULT_POLICY),
                        help="local-ops 策略文件路径(默认 ../local-ops/config/lms_identifiers.toml；"
                             "中枢上用 ~/local-ops/config/lms_identifiers.toml)")
    parser.add_argument("--conf", default=str(DEFAULT_CONF),
                        help="中枢守护 conf 路径(默认 hosts/unit-mac-03/conf/lmstudio-resident-models.conf)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只比对漂移，不写任何东西(默认)")
    mode.add_argument("--write", action="store_true", help="按策略重写 conf 里的 IDENTIFIER / CONTEXT")
    args = parser.parse_args(argv)

    policy_path = Path(args.policy).expanduser()
    conf_path = Path(args.conf).expanduser()
    if not policy_path.is_file():
        fail(f"找不到策略文件: {policy_path}")
    if not conf_path.is_file():
        fail(f"找不到 conf 文件: {conf_path}")

    conf_text = conf_path.read_text(encoding="utf-8")
    policy = load_policy(policy_path)
    planned = plan(conf_text, policy)

    if args.write:
        new_text = render(conf_text, planned)
        if new_text == conf_text:
            print(f"无漂移: {conf_path} 已是策略生成的结果(未写)")
            return 0
        tmp = conf_path.with_name(conf_path.name + ".tmp")
        tmp.write_text(new_text, encoding="utf-8")
        os.chmod(tmp, conf_path.stat().st_mode & 0o7777)
        tmp.replace(conf_path)
        print(f"已按策略生成: {conf_path}  (真源 {policy_path})")
        for line in diff_lines(conf_text, planned):
            print(line)
        return 0

    drift = diff_lines(conf_text, planned)
    if drift:
        print(f"漂移: {conf_path}  vs  策略 {policy_path}")
        for line in drift:
            print(line)
        return 1
    print(f"无漂移: {conf_path} 与策略 {policy_path} 一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
