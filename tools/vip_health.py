#!/usr/bin/env python3
"""VIP 服务健康巡检 —— 优先按官方 API 的 VIP 定义端口探，API 不可用时降级用本地注册表端口清单。

## 为什么需要这个工具（2026-12-13 血的教训）
本轨曾按 `http://<vip-name>.ts.net/`（默认 80 端口）探 17 个 VIP，
报出"5 个 genesis-* 全挂（000）"。**全是假阳性**：
它们的 VIP 定义端口是 3000/9090/3100/9093/9100/9099，从来不用 80。
改成按 VIP 定义里的 `ports` 逐个探之后，**全部活着**。

⇒ 判据必须来自权威定义（VIP 的 `ports` / `vip_port` 字段），不能凭"web 服务就默认 80"的直觉。
⇒ 2026-12-31 补充：TSKEY 过期/401 时不再直接报错退 1 让自检变成 UNKNOWN，
   而是如实 stderr 提示并降级用仓内 `tailscale-service-registry.toml` 的 `vip_port`
   做真实探测；结果项带 `source` 字段标明 `tailscale-api` 或 `registry-fallback`。

## 用法
    python3 tools/vip_health.py            # 全部
    python3 tools/vip_health.py --json     # 机器可读
    python3 tools/vip_health.py --only genesis
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.tailscale.com/api/v2/tailnet/-"
KEY_ENV = "TSKEY"


def _http(url: str, headers: dict, timeout: float = 15.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read(65536)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def fetch_vips(key: str) -> list[dict]:
    st, body = _http(f"{API}/vip-services", {"Authorization": f"Bearer {key}"})
    if st != 200:
        raise RuntimeError(f"HTTP {st}（key 无效或过期？）")
    return json.loads(body).get("vipServices") or []


def load_vips_from_registry(registry_path: str) -> list[dict]:
    """从本地注册表汇总去重后的 VIP 真实端口（降级数据源）。"""
    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib  # type: ignore
    doc = tomllib.loads(Path(registry_path).read_text(encoding="utf-8"))
    by_vip: dict[str, list[str]] = {}
    for s in doc.get("service", []) or []:
        name = s.get("vip") or ""
        vp = s.get("vip_port")
        if not name.startswith("svc:") or not isinstance(vp, int):
            continue
        port_spec = f"tcp:{vp}"
        if port_spec not in by_vip.setdefault(name, []):
            by_vip[name].append(port_spec)
    return [{"name": k, "ports": v} for k, v in sorted(by_vip.items())]


def probe(name: str, ports: list[str], timeout: float = 8.0) -> dict:
    """按 VIP 定义里的**真实端口**探，不假设 80。"""
    host = f"{name.removeprefix('svc:')}.starling-lungfish.ts.net"
    out = {"name": name, "host": host, "tries": []}
    for spec in ports:
        scheme, _, port = spec.partition(":")
        if scheme != "tcp":
            continue
        url = f"https://{host}:{port}/" if port == "443" else f"http://{host}:{port}/"
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(url, timeout=timeout) as resp:
                out["tries"].append({"port": port, "http": resp.status, "alive": True})
        except urllib.error.HTTPError as exc:
            # 401/403/404/302 都说明**服务在应答** ⇒ alive
            out["tries"].append({"port": port, "http": exc.code, "alive": True})
        except Exception as exc:  # noqa: BLE001
            # ★ 单次失败不判死：VPN 隧道上的瞬时抖动很常见，重试后再判
            retry_ok, retry_http = False, 0
            for _ in range(2):
                try:
                    opener = urllib.request.build_opener(
                        urllib.request.ProxyHandler({}))
                    with opener.open(url, timeout=timeout) as resp:
                        retry_ok, retry_http = True, resp.status
                        break
                except urllib.error.HTTPError as exc2:
                    retry_ok, retry_http = True, exc2.code
                    break
                except Exception:  # noqa: BLE001
                    continue
            out["tries"].append(
                {"port": port, "http": retry_http, "alive": retry_ok,
                 "retried": True, "first_error": type(exc).__name__}
            )
    out["alive"] = any(t["alive"] for t in out["tries"]) if out["tries"] else False
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--registry",
                    default=str(Path(__file__).resolve().parent.parent / "config" / "tailscale-service-registry.toml"))
    args = ap.parse_args()

    # key 来源优先级：环境变量 > ~/.config/fleet-ops/tskey（600）
    # ★ 明文 key 绝不进仓库；本文件只读外部文件
    key = os.environ.get(KEY_ENV) or ""
    if not key:
        kp = os.path.expanduser("~/.config/fleet-ops/tskey")
        try:
            with open(kp, encoding="utf-8") as fh:
                key = fh.read().strip()
        except OSError:
            key = ""

    source = "tailscale-api"
    vips: list[dict] = []
    err_note = ""
    if key:
        try:
            vips = fetch_vips(key)
            if not vips:
                err_note = "API 返回空 vipServices"
        except Exception as exc:  # noqa: BLE001
            err_note = str(exc)
    else:
        err_note = f"缺少 {KEY_ENV} 或 tskey 文件"

    if not vips:
        source = "registry-fallback"
        print(f"[warn] 官方 API 取数不可用（{err_note}），降级使用本地注册表 VIP 端口清单探测",
              file=sys.stderr)
        vips = load_vips_from_registry(args.registry)

    if args.only:
        vips = [v for v in vips if args.only in (v.get("name") or "")]
    results = [{**probe(v.get("name") or "", v.get("ports") or []), "source": source} for v in vips]

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        dead = [r for r in results if not r["alive"]]
        src_cn = "官方 API" if source == "tailscale-api" else "本地注册表降级（TSKEY 不可用）"
        print(f"=== VIP 健康（{len(results)} 个，端口来源：{src_cn}）===")
        for r in results:
            mark = "OK  " if r["alive"] else "DEAD"
            detail = " ".join(
                f":{t['port']}={t['http']}" for t in r["tries"]
            )
            print(f"  [{mark}] {r['name']:<30} {detail}")
        print()
        if dead:
            print(f"结论: {len(dead)} 个无响应")
        else:
            print("结论: 全部有响应（401/403/404/302 均算活着）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
