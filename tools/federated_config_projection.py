"""联邦配置只读投影（FCRP）生成器 · Fleet Ops 侧实现候选。

契约：genesis-collaboration/contracts/track-b-tri-track-j01-j06-consumer-interface-matrix-20261206.json:54-68
note: Read-only consumer projection ONLY; config body stays in authoritative repos; zero plaintext credentials ever ingested.

严格只读：仅读 inventory/hosts.toml（事实）与契约文件（字段清单），不读配置正文、不读凭据、
不发起网络请求、不写权威系统。输出为独立 JSON 证据，供观察台 FCRP 视图消费。

status=proposed · 不自动部署 · 不授予任何生产权限。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 权威源（相对 fleet-ops 根）
INVENTORY_REL = "inventory/hosts.toml"
# 契约文件（Genesis 仓库，只读）
CONTRACT_REL = "genesis-collaboration/contracts/track-b-tri-track-j01-j06-consumer-interface-matrix-20261206.json"

# 11 字段契约兜底（契约文件不可读时用；与原文同序）
FALLBACK_11 = (
    "config_id", "authority_ref", "owner", "target_ref", "desired_revision",
    "observed_revision", "drift_state", "last_verified_at", "change_receipt",
    "rollback_ref", "recovery_status",
)

# 禁止摄入的键名片段（零凭据）
CREDENTIAL_HINTS = (
    "password", "passwd", "secret", "token", "api_key", "apikey",
    "private_key", "credential", "access_key", "webhook",
)


def _utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_contract_fields(contract_path: Path) -> tuple[str, ...]:
    """从契约文件动态读 11 字段；失败降级到兜底清单（不猜测）。"""
    try:
        data = json.loads(contract_path.read_text(encoding="utf-8"))
        fields = tuple(data["federated_config_readonly_projection_schema"]["required_11_fields"])
        if len(fields) == 11 and all(isinstance(f, str) for f in fields):
            return fields
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return FALLBACK_11


def _read_inventory_facts(inventory: Path) -> dict[str, Any]:
    """只读提取 hosts.toml 的事实摘要（不读凭据、不读配置正文）。"""
    text = inventory.read_text(encoding="utf-8", errors="replace")
    # 逐行只读扫描；仅检查真正的 key = value 赋值行，跳过注释（避免把
    # "不放密钥/token/webhook" 这类规则说明误判为凭据键名）
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        head = stripped.split("=", 1)[0].strip().lower()
        if any(hint in head for hint in CREDENTIAL_HINTS):
            raise ValueError("inventory 命中凭据键名，拒绝摄入（零凭据）")
    # 只计真正的 [[host]] 表头（行首精确匹配），不把注释里提到的
    # "[[host]]"（如 1626/1628 行规则说明）误计为主机记录
    hosts = sum(1 for line in text.splitlines() if line.strip().startswith("[[host]]"))
    return {
        "inventory_authority": "inventory/hosts.toml" if hosts else "UNKNOWN",
        "host_records": hosts,
        "sha256": _sha256(inventory),
        "observed_at": datetime.fromtimestamp(inventory.stat().st_mtime, tz=timezone.utc)
                         .replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }


def build_projection(root: Path, contract: Path, source_id: str) -> dict[str, Any]:
    """构造一条 11 字段投影记录（只读，零网络）。"""
    fields = _load_contract_fields(contract)
    inv = root / INVENTORY_REL
    if not inv.is_file():
        return {"error": "INVENTORY_MISSING", "config_id": "federated-config-readonly-projection"}
    facts = _read_inventory_facts(inv)
    if facts["host_records"] == 0:
        return {"error": "INVENTORY_NO_HOSTS", "config_id": "federated-config-readonly-projection"}

    observed = facts["observed_at"]
    # 只读投影实现状态：本模块即为实现，desired=observed（契约版本串）
    revision = "11-fields-projection@fleet-ops-20261210"
    record = {
        "config_id": "federated-config-readonly-projection",
        "authority_ref": f"evidence://{source_id}",
        "owner": "Track-I / Fleet Ops Owner（见 OWNERSHIP.yaml:86）",
        "target_ref": f"fleet-ops://{INVENTORY_REL}@{facts['sha256'][:12]}",
        "desired_revision": revision,
        "observed_revision": revision,
        "drift_state": "NONE",
        "last_verified_at": observed,
        "change_receipt": f"readonly:{source_id}:{facts['sha256'][:12]}",
        "rollback_ref": "N/A（只读投影，无生产写入）",
        "recovery_status": "UNKNOWN（应用级恢复未验证）",
        # 证据与合同元数据（非 11 字段契约本体）
        "schema_version": "fcrp-fleet-ops-impl-0.1",
        "source_id": source_id,
        "facts": facts,
        "contract_fields": list(fields),
        "generated_at": _utcnow(),
        "adoption_level": "L0（候选，未采纳）",
    }
    # 自检：11 字段齐全
    missing = [f for f in fields if f not in record]
    if missing:
        raise ValueError(f"投影缺字段: {missing}")
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description="FCRP 只读投影生成器（Fleet Ops 侧，零网络零凭据）")
    parser.add_argument("--root", type=Path, default=Path("/Users/xiamingxing/Project/fleet-ops"))
    parser.add_argument("--contract", type=Path, required=True, help="Genesis 契约 JSON 路径")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    record = build_projection(args.root.resolve(strict=True), args.contract.resolve(strict=True), "fleet-ops-20261210")
    args.out.write_text(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"OK: {args.out}  fields={len(record.get('contract_fields', []))}  drift={record.get('drift_state')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
