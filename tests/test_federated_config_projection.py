"""FCRP Fleet Ops 投影生成器测试（确定性、离线、零网络）。"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "tools"))
from federated_config_projection import FALLBACK_11, build_projection  # noqa: E402

CONTRACT = Path("/Users/xiamingxing/Documents/@WorldGenesis/world-genesis-v1.0/genesis-collaboration/contracts/track-b-tri-track-j01-j06-consumer-interface-matrix-20261206.json")


def test_11_fields_present() -> None:
    rec = build_projection(ROOT, CONTRACT, "test")
    assert all(f in rec for f in FALLBACK_11), [f for f in FALLBACK_11 if f not in rec]


def test_fields_match_contract_dynamically() -> None:
    rec = build_projection(ROOT, CONTRACT, "test")
    expected = json.loads(CONTRACT.read_text())["federated_config_readonly_projection_schema"]["required_11_fields"]
    assert tuple(rec["contract_fields"]) == tuple(expected)


def test_drift_none_and_honest_adoption() -> None:
    rec = build_projection(ROOT, CONTRACT, "test")
    assert rec["drift_state"] == "NONE"
    assert rec["adoption_level"].startswith("L0")
    assert "未采纳" in rec["adoption_level"]


def test_no_credentials_ingested() -> None:
    rec = build_projection(ROOT, CONTRACT, "test")
    blob = json.dumps(rec).lower()
    for hint in ("password=", "api_key=", "secret=", "webhook=", "bearer "):
        assert hint not in blob


def test_inventory_missing_degrades() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        rec = build_projection(Path(tmp), CONTRACT, "test")
    assert rec.get("error") == "INVENTORY_MISSING"


def test_contract_fallback_when_unreadable() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        bad = Path(tmp) / "bad.json"
        bad.write_text("{invalid")
        # 契约不可读时按兜底清单，不猜测
        import federated_config_projection as mod
        assert mod._load_contract_fields(bad) == FALLBACK_11


def test_host_records_ignores_comment_mentions() -> None:
    """回归：注释里提到的 [[host]] 不得被计为主机记录（MEDIUM-1）。"""
    rec = build_projection(ROOT, CONTRACT, "test")
    inventory = (ROOT / "inventory/hosts.toml").read_text().splitlines()
    real = sum(1 for line in inventory if line.strip().startswith("[[host]]"))
    assert rec["facts"]["host_records"] == real
    assert "[[host]]" in "\n".join(
        line for line in inventory if line.strip().startswith("#")
    ), "前提：hosts.toml 确有注释提到 [[host]]，否则本回归无意义"


def test_no_network_or_write_apis() -> None:
    src = (ROOT / "tools/federated_config_projection.py").read_text()
    for bad in ("urllib.request", "requests.", "socket.", "http.client", "subprocess"):
        assert bad not in src
