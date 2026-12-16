"""FCRP 只读视图测试（CFG-1A 集成候选）。

确定性、离线：不启动真实服务、不读生产配置、无网络。
"""

from __future__ import annotations

import sys
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from world_observatory.fcrp import FRESHNESS_TTL_S, collect_fcrp_view  # noqa: E402


READBACK_REL = (
    "genesis-collaboration/evidence/"
    "track-i-federated-config-projection-readback-20261207T0007CST.json"
)


def _write_readback(root: Path, *, observed_at: str, implementation: str) -> None:
    path = root / READBACK_REL
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "evidence_id": "test-fcrp",
                "observed_at": observed_at,
                "assessment": {
                    "federated_config_readonly_projection_implementation": implementation,
                    "recovery_status": "UNKNOWN",
                },
                "fleet_ops": {"path": "/tmp/fleet-ops", "head": "test"},
            }
        ),
        encoding="utf-8",
    )


def test_fcrp_view_envelope_shape() -> None:
    genesis_root = Path("/Users/xiamingxing/Documents/@WorldGenesis/world-genesis-v1.0")
    if not genesis_root.is_dir():
        pytest.skip("Genesis root not present")
    env = collect_fcrp_view(genesis_root)
    for key in ("state", "source", "observed_at", "freshness", "sha256", "data", "note"):
        assert key in env, key
    assert env["state"] in ("NORMAL", "ANOMALY", "ERROR", "STALE", "MISSING", "UNKNOWN")
    assert env["source"].startswith("genesis://")


def test_fcrp_view_11_fields() -> None:
    genesis_root = Path("/Users/xiamingxing/Documents/@WorldGenesis/world-genesis-v1.0")
    if not genesis_root.is_dir():
        pytest.skip("Genesis root not present")
    data = collect_fcrp_view(genesis_root)["data"]
    required = [
        "config_id", "authority_ref", "owner", "target_ref", "desired_revision",
        "observed_revision", "drift_state", "last_verified_at", "change_receipt",
        "rollback_ref", "recovery_status",
    ]
    assert all(f in data for f in required)


def test_fcrp_view_read_only_and_unadopted() -> None:
    genesis_root = Path("/Users/xiamingxing/Documents/@WorldGenesis/world-genesis-v1.0")
    if not genesis_root.is_dir():
        pytest.skip("Genesis root not present")
    env = collect_fcrp_view(genesis_root)
    assert "未采纳" in env["note"]
    assert env["data"]["adoption_level"].startswith("L0")
    assert env["data"]["rollback_ref"].startswith("N/A")
    assert "POST" not in env["data"] and "write" not in env["data"]


def test_fcrp_view_missing_source_degrades() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        env = collect_fcrp_view(Path(tmp))
    assert env["state"] == "MISSING"


@pytest.mark.parametrize(
    ("raw", "expected_reason"),
    [
        (b"{invalid-json", "有效 UTF-8 JSON"),
        (b"[]", "根对象不是 JSON object"),
        (b'{"assessment":{"federated_config_readonly_projection_implementation":NaN}}', "有效 UTF-8 JSON"),
        (b'{"assessment":{"recovery_status":1e999}}', "有效 UTF-8 JSON"),
        (b'{"assessment": []}', "assessment 不是 JSON object"),
        (b'{"fleet_ops": []}', "fleet_ops 不是 JSON object"),
    ],
)
def test_fcrp_view_malformed_receipt_returns_error_envelope(
    raw: bytes, expected_reason: str
) -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        receipt = root / READBACK_REL
        receipt.parent.mkdir(parents=True)
        receipt.write_bytes(raw)
        env = collect_fcrp_view(root)

    assert env["state"] == "ERROR"
    assert env["freshness"] == "UNKNOWN"
    assert expected_reason in env["data"]["reason"]
    assert env["sha256"]


def test_fcrp_view_rejects_symlink_receipt(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text('{"assessment":{},"fleet_ops":{}}', encoding="utf-8")
    receipt = tmp_path / READBACK_REL
    receipt.parent.mkdir(parents=True)
    receipt.symlink_to(target)

    env = collect_fcrp_view(tmp_path)

    assert env["state"] == "ERROR"
    assert env["freshness"] == "UNKNOWN"
    assert "symlink" in env["data"]["reason"].lower()


def test_fcrp_view_rejects_oversized_receipt(tmp_path: Path) -> None:
    receipt = tmp_path / READBACK_REL
    receipt.parent.mkdir(parents=True)
    receipt.write_bytes(b" " * (2_097_152 + 1))

    env = collect_fcrp_view(tmp_path)

    assert env["state"] == "ERROR"
    assert env["freshness"] == "UNKNOWN"
    assert "size" in env["data"]["reason"].lower()


def test_fcrp_view_converts_read_oserror_to_error_envelope(monkeypatch, tmp_path: Path) -> None:
    receipt = tmp_path / READBACK_REL
    receipt.parent.mkdir(parents=True)
    receipt.write_text('{"assessment":{},"fleet_ops":{}}', encoding="utf-8")
    original_read_bytes = Path.read_bytes

    def fail_receipt_read(path: Path) -> bytes:
        if path == receipt:
            raise PermissionError("denied")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", fail_receipt_read)

    env = collect_fcrp_view(tmp_path)

    assert env["state"] == "ERROR"
    assert env["freshness"] == "UNKNOWN"
    assert "permissionerror" in env["data"]["reason"].lower()


def test_fcrp_view_maps_fresh_healthy_to_normal() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        observed_at = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        _write_readback(root, observed_at=observed_at, implementation="11-fields-contract@20261206")
        env = collect_fcrp_view(root)

    assert env["state"] == "NORMAL"
    assert env["freshness"] == "FRESH"
    assert env["observed_at"] == observed_at
    assert env["source_time_utc"] == observed_at


def test_fcrp_view_maps_fresh_degraded_to_anomaly() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        observed_at = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        _write_readback(
            root,
            observed_at=observed_at,
            implementation="NOT_FOUND_IN_OBSERVED_TRACKED_CHECKOUT",
        )
        env = collect_fcrp_view(root)

    assert env["state"] == "ANOMALY"
    assert env["freshness"] == "FRESH"
    assert env["observed_at"] == observed_at
    assert env["source_time_utc"] == observed_at


def test_fcrp_view_preserves_stale_state() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        observed_at = (datetime.now(timezone.utc) - timedelta(seconds=FRESHNESS_TTL_S + 5)).isoformat()
        _write_readback(root, observed_at=observed_at, implementation="11-fields-contract@20261206")
        env = collect_fcrp_view(root)

    assert env["state"] == "STALE"
    assert env["freshness"] == "STALE"


def test_fcrp_view_rejects_future_source_time() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        observed_at = (datetime.now(timezone.utc) + timedelta(seconds=6)).isoformat()
        _write_readback(root, observed_at=observed_at, implementation="11-fields-contract@20261206")
        env = collect_fcrp_view(root)

    assert env["state"] == "UNKNOWN"
    assert env["freshness"] == "UNKNOWN"
    assert env["age_seconds"] is None
    assert env["observed_at"] == observed_at


def test_fcrp_view_no_credentials_in_output() -> None:
    genesis_root = Path("/Users/xiamingxing/Documents/@WorldGenesis/world-genesis-v1.0")
    if not genesis_root.is_dir():
        pytest.skip("Genesis root not present")
    import json
    blob = json.dumps(collect_fcrp_view(genesis_root)).lower()
    for hint in ("password=", "api_key=", "secret=", "bearer "):
        assert hint not in blob
