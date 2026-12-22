#!/opt/homebrew/bin/python3.13
# /// script
# requires-python = ">=3.11"
# ///
"""刷新 VIP→IP 静态映射，并（可选）分发到各巡检节点。

单位网节点 `CorpDNS=false`，systemd-resolved 未注入 tailnet DNS，
`socket.getaddrinfo("<svc>.starling-lungfish.ts.net")` 一律 gaierror。
`anycast_http_probe.py` 靠随包分发的 `config/vip_ip_map.json` 回退；VIP 会随
服务迁移变化，映射必须定期从 DNS 正常的节点重新生成并分发，否则回退会过期。

用法：
    python3 tools/refresh_vip_ip_map.py                    # 生成到仓库 config/
    python3 tools/refresh_vip_ip_map.py --output /tmp/x    # 指定输出
    python3 tools/refresh_vip_ip_map.py --distribute       # 生成并分发到 6 节点
"""
from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"
DEFAULT_OUTPUT = REPO / "config" / "vip_ip_map.json"
TAILNET_DOMAIN = "starling-lungfish.ts.net"

# 跳板链路：本机 --id_ed25519/root--> fleet-svc-b --id_ed25519_standby--> 单位网各节点
JUMP_TAILNET = "100.120.125.119"
JUMP_KEY = "/Users/xiamingxing/.ssh/id_ed25519"
STANDBY_KEY = "/root/.ssh/id_ed25519_standby"
DEPLOY_CONFIG = ".local/lib/fleet-ops-selfheal/config"
NODES = [
    ("fleet-svc-b", "local", "100.120.125.119"),
    ("unit-ops-01", "ops", "192.168.77.31"),
    ("unit-net-01", "ops", "192.168.77.237"),
    ("unit-hv-01", "root", "192.168.77.33"),
    ("unit-hv-03", "root", "192.168.77.35"),
]


def build_map() -> dict[str, str]:
    """从 registry 读所有在役 VIP，用本机 DNS 解析 100.x IP。"""
    if tomllib is None or not REGISTRY.exists():
        raise RuntimeError(f"registry 不可用: {REGISTRY}")
    cfg = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    failed: list[str] = []
    for s in cfg.get("service", []):
        name = s.get("vip")
        if not name or s.get("expected") == "stopped":
            continue
        fqdn = f"{name.removeprefix('svc:')}.{TAILNET_DOMAIN}"
        try:
            ip = str(socket.getaddrinfo(fqdn, None, proto=socket.IPPROTO_TCP)[0][4][0])
        except OSError:
            failed.append(name)
            continue
        if ip.startswith("100."):
            out[name] = ip
    if failed:
        print(f"[warn] DNS 解析失败 {len(failed)} 个: {', '.join(failed)}", file=sys.stderr)
    return dict(sorted(out.items()))


def _ssh_jump(script: str) -> subprocess.CompletedProcess:
    return subprocess.run([
        "ssh", "-F", "/dev/null", "-o", "StrictHostKeyChecking=accept-new",
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "User=root",
        "-o", f"IdentityFile={JUMP_KEY}", "-o", "IdentitiesOnly=yes",
        JUMP_TAILNET, "python3 -",
    ], input=script, capture_output=True, text=True, timeout=120)


def distribute(path: Path) -> list[str]:
    """经 fleet-svc-b 跳板把映射分发到 6 节点（含 LXC 100）。"""
    remote = f'''
import subprocess, pathlib
K = "{STANDBY_KEY}"
data = pathlib.Path("/tmp/vip_ip_map.incoming").read_text()
targets = [
    ("fleet-svc-b", "local", "100.120.125.119"),
    ("unit-ops-01", "ops", "192.168.77.31"),
    ("unit-net-01", "ops", "192.168.77.237"),
    ("unit-hv-01", "root", "192.168.77.33"),
    ("unit-hv-03", "root", "192.168.77.35"),
]
for name, user, ip in targets:
    dest = str(pathlib.Path.home() / ".local/lib/fleet-ops-selfheal/config/vip_ip_map.json")
    if user == "local":
        pathlib.Path(dest).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(dest).write_text(data)
        print(name, "OK")
    else:
        c = ["ssh", "-i", K, "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=accept-new",
             "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", f"{{user}}@{{ip}}",
             "mkdir -p ~/.local/lib/fleet-ops-selfheal/config && cat > ~/.local/lib/fleet-ops-selfheal/config/vip_ip_map.json"]
        p = subprocess.run(c, input=data, capture_output=True, text=True, timeout=20)
        print(name, "OK" if p.returncode == 0 else "FAIL " + p.stderr.strip()[:60])
# genesis-obs-01 (LXC 100 on 285h-01) 经 pct exec stdin 写入；目录须已存在
c = ["ssh", "-i", K, "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=accept-new",
     "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "root@192.168.77.33",
     "pct exec 100 -- sh -c 'cat > /root/.local/lib/fleet-ops-selfheal/config/vip_ip_map.json'"]
p = subprocess.run(c, input=data, capture_output=True, text=True, timeout=20)
print("genesis-obs-01", "OK" if p.returncode == 0 else "FAIL " + p.stderr.strip()[:60])
'''
    # 先把文件送到跳板
    subprocess.run([
        "scp", "-F", "/dev/null", "-o", "ConnectTimeout=10", "-o", "User=root", "-q",
        "-i", JUMP_KEY, str(path), f"{JUMP_TAILNET}:/tmp/vip_ip_map.incoming",
    ], check=True, timeout=60)
    r = _ssh_jump(remote)
    lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
    print("\n".join(lines), file=sys.stderr)
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description="刷新 VIP→IP 静态映射")
    ap.add_argument("--output", default=str(DEFAULT_OUTPUT), help="输出路径")
    ap.add_argument("--distribute", action="store_true", help="生成后分发到 6 节点")
    args = ap.parse_args()

    mapping = build_map()
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(mapping, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"[ok] 生成 {len(mapping)} 个 VIP 映射 -> {out}")
    if args.distribute:
        result = distribute(out)
        bad = [ln for ln in result if "FAIL" in ln]
        if bad:
            print(f"[FAIL] 分发失败: {bad}", file=sys.stderr)
            return 1
        print(f"[ok] 分发到 {len(result)} 个节点")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
