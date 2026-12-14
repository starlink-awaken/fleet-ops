"""FCRP Fleet Ops 投影生成器测试（确定性、离线、零网络）。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "tools"))
from federated_config_projection import FALLBACK_11, build_projection  # noqa: E402

# —— 契约文件解析：环境变量可覆盖 → 真仓真实契约 → 仓内 fixture ——
# 旧实现把真仓绝对路径写死在本文件里 ⇒ CI runner(ubuntu-latest)上没有该路径 ⇒
# pytest 入口下 test_fields_match_contract_dynamically 直接 FileNotFoundError。
# 现改为三段解析（断言强度不变）：
#   1) GENESIS_ROOT_ENV 指定的 Genesis 根（默认本机真仓）；
#   2) 该根下的真实契约文件存在 ⇒ 用**真实契约**（不降级、不放宽任何断言）；
#   3) 不存在 ⇒ 用仓内 fixture tests/fixtures/fcrp/…（CI 场景）。
# fixture 防腐由 test_fixture_contract_is_faithful_to_authority 保证：真仓可达时
# 逐字段比对 fixture 与真实契约的 required_11_fields。
GENESIS_ROOT_ENV = "FLEET_OPS_GENESIS_ROOT"
DEFAULT_GENESIS_ROOT = "/Users/xiamingxing/Documents/@WorldGenesis/world-genesis-v1.0"
CONTRACT_REL = (
    "genesis-collaboration/contracts/"
    "track-b-tri-track-j01-j06-consumer-interface-matrix-20261206.json"
)
FIXTURE_CONTRACT = (
    ROOT / "tests/fixtures/fcrp"
    / "track-b-tri-track-j01-j06-consumer-interface-matrix-20261206.json"
)


def _real_contract_path() -> Path:
    """真仓契约路径（可被 FLEET_OPS_GENESIS_ROOT 覆盖；指向不存在的根即视为真仓不可达）。"""
    root = os.environ.get(GENESIS_ROOT_ENV) or DEFAULT_GENESIS_ROOT
    return Path(root) / CONTRACT_REL


def _resolve_contract() -> tuple[Path, str]:
    real = _real_contract_path()
    if real.is_file():
        return real, "real"
    return FIXTURE_CONTRACT, "fixture"


CONTRACT, CONTRACT_SOURCE = _resolve_contract()


def _required_fields(contract: Path) -> list[str]:
    return json.loads(contract.read_text(encoding="utf-8"))[
        "federated_config_readonly_projection_schema"
    ]["required_11_fields"]


def test_11_fields_present() -> None:
    rec = build_projection(ROOT, CONTRACT, "test")
    assert all(f in rec for f in FALLBACK_11), [f for f in FALLBACK_11 if f not in rec]


def test_fields_match_contract_dynamically() -> None:
    rec = build_projection(ROOT, CONTRACT, "test")
    expected = json.loads(CONTRACT.read_text())["federated_config_readonly_projection_schema"]["required_11_fields"]
    assert tuple(rec["contract_fields"]) == tuple(expected)


def test_fixture_contract_is_faithful_to_authority() -> None:
    """守卫：仓内 fixture 不得悄悄腐化（fixture 化 ≠ 断言被架空）。

    - fixture 必须可解析、恰好 11 个非空字符串字段、且与工具兜底清单 FALLBACK_11 同序；
    - 真仓契约可达时：fixture 的 required_11_fields 必须与真实契约**逐字段相等**
      （上游改了契约而 fixture 没跟上 ⇒ 本用例红）；
    - 真仓不可达时：契约来源必须落在仓内 fixture 上（否则测试会读到空路径）。
    """
    fixture_fields = list(_required_fields(FIXTURE_CONTRACT))
    assert len(fixture_fields) == 11, f"fixture 必须恰好 11 个字段: {fixture_fields}"
    assert all(isinstance(f, str) and f for f in fixture_fields), f"字段必须是非空字符串: {fixture_fields}"
    assert tuple(fixture_fields) == tuple(FALLBACK_11), "fixture 与工具兜底清单 FALLBACK_11 不同序"

    real = _real_contract_path()
    if real.is_file():
        real_fields = list(_required_fields(real))
        assert len(real_fields) == len(fixture_fields), (
            f"真实契约字段数与 fixture 不一致: 真实 {len(real_fields)} vs fixture {len(fixture_fields)}"
        )
        for idx, (got, want) in enumerate(zip(fixture_fields, real_fields)):
            assert got == want, f"fixture 第 {idx} 个字段与真实契约不一致: {got!r} != {want!r}"
    else:
        assert CONTRACT == FIXTURE_CONTRACT, (
            f"真仓不可达时契约必须落在仓内 fixture 上，当前来源={CONTRACT_SOURCE} 路径={CONTRACT}"
        )
        assert CONTRACT.is_file(), f"仓内 fixture 必须存在: {CONTRACT}"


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
