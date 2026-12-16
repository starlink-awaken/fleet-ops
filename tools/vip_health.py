#!/usr/bin/env python3
"""VIP 服务健康巡检 —— 用侧车 API 拿真实端口，不再假设 80。

## 为什么需要这个工具（2026-12-13 血的教训）
本轨曾按 `http://<vip-name>.ts.net/`（默认 80 端口）探 17 个 VIP，
报出"5 个 genesis-* 全挂（000）"。**全是假阳性**：
它们的 VIP 定义端口是 3000/9090/3100/9093/9100/9099，从来不用 80。
改成按 VIP 定义里的 `ports` 逐个探之后，**全部活着**。

⇒ 又一次「观测方法错误」。判据必须来自权威定义（VIP 的 ports 字段），
   不能凭"web 服务就默认 80"的直觉。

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
        raise SystemExit(f"取 vipServices 失败 HTTP {st}（key 无效或过期？）")
    return json.loads(body).get("vipServices") or []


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
            # ★ 单次失败不判死：实测 genesis-alert-sink 偶发 000 但重试即 404。
            #   VPN 隧道上的瞬时抖动很常见，判死会制造假阳性告警。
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
    if not key:
        print(f"需要 {KEY_ENV} 环境变量或 ~/.config/fleet-ops/tskey", file=sys.stderr)
        return 2
    vips = fetch_vips(key)
    if args.only:
        vips = [v for v in vips if args.only in (v.get("name") or "")]
    results = [probe(v.get("name") or "", v.get("ports") or []) for v in vips]

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        dead = [r for r in results if not r["alive"]]
        print(f"=== VIP 健康（{len(results)} 个，按 VIP 定义端口探测）===")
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
