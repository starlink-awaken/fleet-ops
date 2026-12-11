"""services_api.active_alerts 的分桶与排序。

目的：把 160+ 条历史告警收敛成「现在到底什么坏了」。
三条不变量：
  1. resolved 的不进任何桶
  2. 已静默（silenced_until > now）单列 silenced，不污染 firing
  3. 超过 stale_hours 未更新的进 stale —— 这通常意味着**上报源断了**，
     比告警本身更值得注意，不能和普通 firing 混在一起
"""
from __future__ import annotations

import json
import time

import pytest

from tools import services_api


def _write_alerts(tmp_path, monkeypatch, payload):
    p = tmp_path / "alerts.json"
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(services_api, "ALERTS", p)


def test_resolved_excluded(tmp_path, monkeypatch):
    now = time.time()
    _write_alerts(tmp_path, monkeypatch, {
        "a/reach": {"status": "resolved", "severity": "crit", "last_ts": now},
    })
    out = services_api.active_alerts()
    assert out["firing_count"] == 0
    assert out["stale_count"] == 0
    assert out["silenced_count"] == 0


def test_silenced_goes_to_own_bucket(tmp_path, monkeypatch):
    now = time.time()
    _write_alerts(tmp_path, monkeypatch, {
        "retired/reach": {
            "status": "firing", "severity": "info", "last_ts": now,
            "silenced_until": now + 86400,
        },
    })
    out = services_api.active_alerts()
    assert out["firing_count"] == 0, "静默中的告警不应出现在 firing"
    assert out["silenced_count"] == 1
    assert out["silenced"][0]["key"] == "retired/reach"


def test_stale_split_by_age(tmp_path, monkeypatch):
    now = time.time()
    _write_alerts(tmp_path, monkeypatch, {
        "fresh/x": {"status": "firing", "severity": "warn", "last_ts": now - 60},
        "old/x": {"status": "firing", "severity": "crit", "last_ts": now - 200 * 3600},
    })
    out = services_api.active_alerts(stale_hours=24)
    keys_firing = [a["key"] for a in out["firing"]]
    keys_stale = [a["key"] for a in out["stale"]]
    assert keys_firing == ["fresh/x"]
    assert keys_stale == ["old/x"]
    assert out["stale"][0]["stale"] is True


def test_severity_ordering_crit_first(tmp_path, monkeypatch):
    now = time.time()
    _write_alerts(tmp_path, monkeypatch, {
        "b/info": {"status": "firing", "severity": "info", "last_ts": now},
        "c/crit": {"status": "firing", "severity": "crit", "last_ts": now},
        "a/warn": {"status": "firing", "severity": "warn", "last_ts": now},
    })
    out = services_api.active_alerts()
    assert [a["severity"] for a in out["firing"]] == ["crit", "warn", "info"]


def test_missing_file_is_empty_not_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(services_api, "ALERTS", tmp_path / "nope.json")
    out = services_api.active_alerts()
    assert out["firing_count"] == 0
    assert out["total_tracked"] == 0
