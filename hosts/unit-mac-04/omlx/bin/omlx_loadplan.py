"""omlx_loadplan —— 按需加载的【内存预算】判定(纯函数, 无依赖)。

为什么需要它 —— 2026-12-04/05 unit-mac-04 七次内核 panic 的根因链:
    网关(LiteLLM :4000)把 8 个本地模型后端全部指向 :9000 按需自启代理;
    网关的健康探测与并发请求会让代理**同时** `omlx serve` 多个模型,
    而每个模型的权重是 24-35 GB(见 conf/models.json 的 size_gb):
        coding 24 · coding-fast 35 · coding-next · reasoning · reasoning-lite 10
        · vision · vision-large 10 · mythos · mythos-fast
    8 个并发加载 ⇒ 远超 128 GB 物理内存 ⇒ 压缩器 segments 打满 + swap 见底
    ⇒ watchdogd 断 checkin ⇒ 内核 panic。
    实测 7 次 panic 的报告签名逐字相同:
        "Compressor Info: 100% of segments limit (BAD) with 100 swapfiles and
         LOW swap space"
        "panic(cpu 15 …): watchdog timeout: no checkins from watchdogd in 93 seconds"

    oMLX 自身的内存上限(已在机侧收紧到 tier=custom / 80 GB)只能**兜底驱逐**,
    拦不住"同一时刻开 8 个"。⇒ 必须在**加载之前**先算账:
    已在内存的权重 + 要加的这一个 > 预算 ⇒ 拒绝加载(503), 而不是把机器推向 panic。

为什么单独成文件: 代理脚本在 import 期就打开外接卷上的配置并起服务, 没法被仓内
unittest 直接 import ⇒ 把判定逻辑拆成纯函数模块, 由代理调用, 由测试覆盖
(见 tests/test_omlx_loadplan.py)。

本文件还带一个 CLI 薄壳(文件末尾 _load_cli): 给 **shell 侧**用同一套判定。
理由: 常驻守护(run-resident.sh)也是一条 `omlx serve` 加载路径 —— 只让代理
过预算守卫, 等于留了一扇没锁的门(2026-12-05 panic 的根因形态就是"多路并发加载")。
守卫必须是**所有加载路径**的共同闸门, 否则它只防住了一半。
判定逻辑本身仍是上面的纯函数(无 I/O); CLI 只负责读配置、探端口、给退出码。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys

# 加载预算(GB)。与机侧 oMLX 的 memory_guard_custom_ceiling_gb=80 对齐:
# 权重预算留在上限之下, 剩下的留给 KV cache / 激活 / 压缩页。
DEFAULT_BUDGET_GB = 72.0


def model_size_gb(models: dict, key: str):
    """key 的权重体积(GB)。未知 key 或没登记 size_gb ⇒ None(不可盲信)。"""
    entry = (models or {}).get(key)
    if not isinstance(entry, dict):
        return None
    size = entry.get("size_gb")
    if isinstance(size, bool) or not isinstance(size, (int, float)) or size <= 0:
        return None
    return float(size)


def loaded_gb(models: dict, healthy_keys) -> float:
    """已在内存(端口健康)的模型的权重总和(GB)。体积未登记的不计(宁可低估也不要虚高)。"""
    total = 0.0
    for key in healthy_keys or ():
        size = model_size_gb(models, key)
        if size is not None:
            total += size
    return total


def plan_load(models: dict, healthy_keys, want_key: str,
              budget_gb: float = DEFAULT_BUDGET_GB) -> tuple[bool, str, dict]:
    """要不要为一个 key 加载模型 → (允许?, 原因, 明细)。

    判定顺序(任何一步不满足即拒绝, 全部拒绝都给出可读原因):
      1. key 不在模型表里            ⇒ 拒绝("未知 key")
      2. 该模型没登记 size_gb        ⇒ 拒绝("体积未登记, 拒绝盲加载")
      3. 预算未配置(<=0)             ⇒ 拒绝("加载预算未配置")
      4. 已在内存的权重 + 本模型 > 预算 ⇒ 拒绝("内存预算不足: …")
      5. 否则                        ⇒ 允许
    """
    detail = {
        "want_key": want_key,
        "loaded_gb": 0.0,
        "want_gb": None,
        "budget_gb": budget_gb,
        "after_gb": None,
        "loaded_keys": sorted(healthy_keys or ()),
    }

    if not (models or {}).get(want_key):
        return False, f"未知 key {want_key}", detail

    want = model_size_gb(models, want_key)
    if want is None:
        return False, f"{want_key} 未登记 size_gb, 拒绝盲加载", detail
    detail["want_gb"] = want

    if not isinstance(budget_gb, (int, float)) or isinstance(budget_gb, bool) or budget_gb <= 0:
        return False, "加载预算未配置(<=0), 拒绝加载", detail

    already = loaded_gb(models, healthy_keys)
    detail["loaded_gb"] = already
    after = already + want
    detail["after_gb"] = after

    if after > budget_gb:
        return False, (
            f"内存预算不足: 已加载 {already:.0f}GB + {want_key} {want:.0f}GB "
            f"= {after:.0f}GB > 预算 {budget_gb:.0f}GB —— 拒绝加载(否则会重演内核 panic)"
        ), detail

    return True, f"预算内: {already:.0f}GB + {want:.0f}GB = {after:.0f}GB <= {budget_gb:.0f}GB", detail


# ---------------------------------------------------------------------------
# CLI 薄壳 —— shell 侧(常驻守护)与代理共用同一把尺子。
# 退出码: 0 = 放行, 1 = 拒绝(理由打印在 stdout), 2 = 配置读不了。
# ---------------------------------------------------------------------------

def port_listening(host: str, port, timeout: float = 0.4) -> bool:
    """端口是否在监听(TCP 探测, 与 omlx CLI 的 port_open 同口径)。"""
    try:
        port = int(port)
    except (TypeError, ValueError):
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _pid_alive(pid: int) -> bool:
    """进程是否还活着(pid=0 信号探活; 权限不足也算活着)。"""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def loading_keys(run_dir) -> list:
    """有 pid 文件**且进程还活着**的 key —— 表示**正在加载**(权重还没进内存)。

    为什么需要这个信号(2026-12-06): `omlx serve` 是 Popen 之后**立刻**写 pid 文件,
    而端口要 60-90 秒后才监听(权重加载)。只按端口判定 ⇒ "正在加载"的那 90 秒里
    它**不占预算** ⇒ 两条加载路径(按需代理 + 常驻守护)会同时放行 ⇒ 内存峰值被低估
    ⇒ 正是 2026-12-04/05 内核 panic 的形态(多路并发加载把 128 GB 打死)。
    ⇒ 预算口径必须是 {端口在听} ∪ {正在加载}。

    pid 文件读不出/进程已死 ⇒ 不计入(否则陈旧 pid 文件会让预算虚高 ⇒ 误拒加载)。
    """
    out = []
    if not run_dir or not os.path.isdir(run_dir):
        return out
    try:
        names = sorted(os.listdir(run_dir))
    except OSError:
        return out
    for name in names:
        if not name.endswith(".pid"):
            continue
        try:
            with open(os.path.join(run_dir, name), encoding="utf-8") as fh:
                pid = int(fh.read().strip())
        except (OSError, ValueError):
            continue
        if _pid_alive(pid):
            out.append(name[:-4])
    return out


def load_state(models: dict, run_dir=None, host: str = "127.0.0.1",
               timeout: float = 0.4) -> tuple:
    """→ (已加载的 key 列表, 正在加载的 key 列表)

    已加载   = 端口在听(权重已进内存)
    正在加载 = 有 pid 文件且进程存活, 但端口还没开(权重还在加载, 要 60-90 秒)

    分账的意义: 只有分开看, 才知道"内存是被谁占着的":
    已加载的量 = 常驻压力; 正在加载的量 = **并发加载风暴的前兆**(12-04/05 panic 的形态)。
    """
    listening = set()
    for key, entry in (models or {}).items():
        if not isinstance(entry, dict):
            continue
        if port_listening(host, entry.get("port"), timeout):
            listening.add(key)
    pending = {k for k in loading_keys(run_dir)
               if k in (models or {}) and k not in listening}
    return sorted(listening), sorted(pending)


def occupied_keys(models: dict, run_dir=None, host: str = "127.0.0.1",
                  timeout: float = 0.4) -> list:
    """真正占用(或正在占用)内存的 key 集合 —— 预算计算的**唯一口径**。

    两个信号取并集:
      ① 端口在听            ⇒ 权重已在内存;
      ② pid 文件 + 进程存活 ⇒ 正在加载(端口还没开)。
    代理(:9000 按需自启)、常驻守护(run-resident.sh)、本模块的 CLI 共用这一份口径。
    """
    listening, pending = load_state(models, run_dir, host, timeout)
    return sorted(set(listening) | set(pending))


def report_lines(models: dict, run_dir=None, host: str = "127.0.0.1",
                 budget_gb: float = DEFAULT_BUDGET_GB) -> list:
    """采集面用的 key=value 行(探针片段原样转发)。

    ⚠ 口径与守卫完全一致(同一份 occupied_keys) ⇒ 面板上看到的"已占多少"
       就是守卫算账时看到的那个数, 不会出现"面板说没事、守卫在拒"的分裂。
    ⚠ 端口探测用短超时(0.15s): 23 个槽位全探一遍的最坏耗时必须压进探针片段
       的 3s 封顶里(回环上被拒绝的连接是瞬时的, 这里只是兜底)。
    """
    listening, pending = load_state(models, run_dir, host, timeout=0.15)
    occupied = set(listening) | set(pending)
    used = 0.0
    for key in occupied:
        size = model_size_gb(models, key)
        if size is not None:
            used += size
    return [
        "omlx_loaded_models=%d" % len(listening),
        "omlx_loading_models=%d" % len(pending),
        "omlx_loaded_gb=%.0f" % used,
        "omlx_budget_gb=%.0f" % budget_gb,
        "omlx_load_headroom_gb=%.0f" % (budget_gb - used),
    ]


def _load_cli(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="omlx_loadplan",
        description="按需加载的内存预算判定(与 :9000 代理同一把尺子)")
    ap.add_argument("--models", required=True, help="models.json 路径")
    ap.add_argument("--key", default="", help="要加载的模型 key(不给则配合 --report)")
    ap.add_argument("--budget-gb", type=float, default=DEFAULT_BUDGET_GB,
                    help=f"加载预算(GB), 默认 {DEFAULT_BUDGET_GB}")
    ap.add_argument("--host", default="127.0.0.1", help="模型后端监听地址")
    ap.add_argument("--run-dir", default="",
                    help="pid 文件目录(默认取 models.json 的 run_dir)")
    ap.add_argument("--loaded", default="",
                    help="逗号分隔的「已加载」 key; 不给就自己探测端口+pid 文件")
    ap.add_argument("--report", action="store_true",
                    help="只输出当前占用/预算的 key=value 行(采集面用), 不做判定")
    args = ap.parse_args(argv)

    try:
        with open(args.models, encoding="utf-8") as fh:
            conf = json.load(fh)
    except Exception as exc:      # 配置读不了 ⇒ fail closed(拒绝加载)
        print(f"读不了模型配置 {args.models}: {exc}", file=sys.stderr)
        return 2

    models = conf.get("models") or {}
    run_dir = args.run_dir or conf.get("run_dir")

    if args.report:
        for line in report_lines(models, run_dir, args.host, args.budget_gb):
            print(line)
        return 0

    if not args.key:
        ap.error("要么给 --key, 要么给 --report")

    if args.loaded.strip():
        loaded = [k for k in (s.strip() for s in args.loaded.split(",")) if k]
    else:
        loaded = occupied_keys(models, run_dir, args.host)

    ok, reason, _detail = plan_load(models, loaded, args.key, args.budget_gb)
    print(reason)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_load_cli())
