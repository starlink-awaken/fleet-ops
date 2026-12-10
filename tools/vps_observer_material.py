#!/usr/bin/env python3
"""VPS 固定观察者的**本地材料**生成器(2026-12-10, 台账 §0.43)。

它造三样东西(都在**采集中枢**上, 采集器从它们读配置):
  ① 专用身份私钥 ~/.ssh/work-agent-observers/id_ed25519_fleet_vps_<id>
  ② 钉死主机的 known_hosts ~/.ssh/work-agent-observers/<id>-observer.known_hosts
     (内容**只有一行**: `<id>-observer ssh-ed25519 <base64>`)
  ③ 观察者配置 ~/.local/state/fleet-ops/vps-<id>-observer-profile.json
     (collector / user / identity_file / known_hosts_file)

为什么要有这个工具(而不是手工敲命令):
  · 采集器对这三样东西有**硬校验**(tools/collect.py 的 _load_fixed_observer_profile):
    known_hosts 必须**只有一行**、必须是 `<alias> ssh-ed25519 <base64>`、且它的
    SHA256 指纹必须**等于**观察者表里钉的那个 ⇒ ⇒ 手写容易踩坑, 而踩了的表现是
    `profile_invalid` ⇒ ⇒ 采集器拒收 ⇒ ⇒ 机器看起来「采不到」。
  · ⚠ 指纹必须与**已验证**的公钥配对 ⇒ ⇒ 本工具从**已验证的 known_hosts** 取公钥,
    再核对它的 SHA256 与钉的指纹一致 ⇒ ⇒ 不一致 ⇒ ⇒ **拒绝生成**(fail-closed)。
    ⇒ ⇒ 这就是「不是 TOFU」的机器保证。

用法:
  tools/vps_observer_material.py --host-id bwg2 \\
      --fingerprint R7Or4xryMs3Kl86jqGSDiQBidUQERZZ9LdLvw6X3UrE \\
      --known-hosts ~/.ssh/known_hosts --host-name bwg2 [--dry-run]

输出: 生成结果 + **要装到远端**的公钥 + 远端安装命令(机器恢复后再执行)。
⚠ 本工具**不碰远端**: 远端账号的创建需要能登进去, 而那正是「机器不可达」时做不到的事。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

OBSERVER_USER = "fleet-vps-observer"
# ⚠ 采集器要求材料路径是**规范的本机绝对路径**(collect.py 的 _observer_file:
#   路径必须是 resolved 后的绝对路径)⇒ ⇒ 这里统一 resolve ⇒ ⇒ 否则配置 JSON 里
#   记下的是符号链接路径 ⇒ ⇒ 采集器当场拒收(表现为 profile_invalid)。
KEY_DIR = (Path.home() / ".ssh" / "work-agent-observers").resolve()
STATE_DIR = (Path.home() / ".local" / "state" / "fleet-ops").resolve()
COLLECTOR = "unit-mac-03"
FINGERPRINT_RE_LEN = 43


def key_name(host_id: str) -> str:
    return f"id_ed25519_fleet_vps_{host_id.replace('-', '_')}"


def find_host_key(known_hosts: Path, host_name: str) -> str:
    """从 known_hosts 里取该主机的 ED25519 公钥(base64 部分)。"""
    try:
        out = subprocess.run(["ssh-keygen", "-F", host_name, "-f", str(known_hosts)],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"known_hosts 读不到: {exc}")
    if out.returncode != 0:
        raise SystemExit(f"known_hosts 里没有 {host_name} 的条目 ⇒ ⇒ 没有可钉的公钥")
    for line in out.stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) < 3 or fields[1] != "ssh-ed25519":
            continue
        return fields[2]
    raise SystemExit(f"known_hosts 里 {host_name} 没有 ED25519 条目")


def fingerprint_of(base64_key: str) -> str:
    try:
        digest = base64.b64encode(
            hashlib.sha256(base64.b64decode(base64_key, validate=True)).digest()).decode()
    except (ValueError, TypeError) as exc:
        raise SystemExit(f"公钥不是合法 base64: {exc}")
    return digest.rstrip("=")


def ensure_identity(path: Path) -> tuple[str, str]:
    """确保身份私钥存在。返回 (私钥路径, 公钥内容)。已存在则不重生成。"""
    if path.exists():
        pub = subprocess.run(["ssh-keygen", "-y", "-f", str(path)],
                             capture_output=True, text=True)
        if pub.returncode == 0:
            return str(path), pub.stdout.strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    gen = subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-C",
                          f"fleet-vps-observer@{host_id_of(path)}", "-f", str(path)],
                         capture_output=True, text=True)
    if gen.returncode != 0:
        raise SystemExit(f"身份私钥生成失败: {gen.stderr.strip()}")
    os.chmod(path, 0o600)
    pub = subprocess.run(["ssh-keygen", "-y", "-f", str(path)], capture_output=True, text=True)
    return str(path), pub.stdout.strip()


def host_id_of(path: Path) -> str:
    name = path.name
    return name[len("id_ed25519_fleet_vps_"):].replace("_", "-")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host-id", required=True)
    ap.add_argument("--fingerprint", required=True,
                    help="观察者表里钉的 ED25519 SHA256 指纹(43 位 base64, 无 '=')")
    ap.add_argument("--known-hosts", type=Path, default=Path.home() / ".ssh" / "known_hosts",
                    help="**已验证**的 known_hosts(公钥来源)")
    ap.add_argument("--host-name", default=None,
                    help="known_hosts 里的主机名(默认与 --host-id 相同)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if len(a.fingerprint) != FINGERPRINT_RE_LEN:
        raise SystemExit(f"指纹格式不对: 期望 {FINGERPRINT_RE_LEN} 位 base64, 实得 {len(a.fingerprint)}")

    host_name = a.host_name or a.host_id
    base64_key = find_host_key(a.known_hosts, host_name)
    actual = fingerprint_of(base64_key)
    if actual != a.fingerprint:
        # fail-closed: 钉的指纹与公钥对不上 ⇒ ⇒ 绝不放行(否则就是 TOFU)
        raise SystemExit(f"指纹对不上: 钉的是 {a.fingerprint}, 公钥算出来是 {actual} ⇒ ⇒ 拒绝生成")

    ident = KEY_DIR / key_name(a.host_id)
    kh = KEY_DIR / f"{a.host_id}-observer.known_hosts"
    profile = STATE_DIR / f"vps-{a.host_id}-observer-profile.json"

    if a.dry_run:
        print(json.dumps({"host_id": a.host_id, "identity_file": str(ident),
                          "known_hosts_file": str(kh), "profile": str(profile),
                          "known_hosts_line": f"{a.host_id}-observer ssh-ed25519 {base64_key}",
                          "fingerprint_verified": True}, ensure_ascii=False, indent=2))
        return 0

    ident_path, pubkey = ensure_identity(ident)
    kh.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(kh.parent, 0o700)
    kh.write_text(f"{a.host_id}-observer ssh-ed25519 {base64_key}\n", encoding="utf-8")
    os.chmod(kh, 0o600)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    profile.write_text(json.dumps({
        "collector": COLLECTOR, "user": OBSERVER_USER,
        "identity_file": ident_path, "known_hosts_file": str(kh),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(profile, 0o600)

    print(f"已生成 {a.host_id} 的观察者本地材料:")
    print(f"  身份私钥 : {ident_path}")
    print(f"  known_hosts: {kh}")
    print(f"  观察者配置: {profile}")
    print()
    print(f"⚠ 还差最后一步(需要能登进 {a.host_id}): 把下面的公钥装到远端 {OBSERVER_USER} 账号")
    print(f"  公钥: {pubkey}")
    print(f"  远端命令: sudo install -d -m 700 -o {OBSERVER_USER} -g {OBSERVER_USER} "
          f"/home/{OBSERVER_USER}/.ssh")
    print(f"            echo '{pubkey}' | sudo tee -a /home/{OBSERVER_USER}/.ssh/authorized_keys")
    print(f"            sudo chmod 600 /home/{OBSERVER_USER}/.ssh/authorized_keys")
    return 0


if __name__ == "__main__":
    sys.exit(main())
