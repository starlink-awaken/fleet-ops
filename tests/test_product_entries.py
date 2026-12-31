import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hawkui.product_entries import load_catalog, project_entries

CATALOG = ROOT / "config" / "product-entrypoints.json"
NOW = 10_000.0


@pytest.fixture
def raw_catalog():
    return json.loads(CATALOG.read_text(encoding="utf-8"))


def load_data(tmp_path, data):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return load_catalog(path)


def test_fixed_entry_roles_and_domains():
    entries = {e["id"]: e for e in project_entries(load_catalog(CATALOG), {}, NOW)}
    assert {key: e["role"] for key, e in entries.items()} == {
        "hawkui": "ops-console",
        "grafana-local": "dashboards",
        "prometheus": "metrics",
        "alertmanager": "alerts",
        "loki": "logs",
        "swiftbar": "menu-bar",
        "world-observatory": "project-observatory",
        "fleet-hub": "navigation-portal",
    }
    assert {e["domain"] for key, e in entries.items() if key != "world-observatory"} == {"fleet-ops"}
    assert entries["world-observatory"]["domain"] == "project-governance"
    assert entries["world-observatory"]["href"].endswith(".ts.net")
    assert entries["loki"]["href"] == "http://genesis-loki.starling-lungfish.ts.net:3100"
    assert entries["world-observatory"]["owner_state"] == "UNKNOWN"
    assert entries["alertmanager"]["owner_state"] == "UNKNOWN"
    assert entries["loki"]["owner_state"] == "UNKNOWN"
    assert entries["fleet-hub"]["owner_state"] == "UNKNOWN"
    assert entries["fleet-hub"]["role"] == "navigation-portal"
    assert entries["alertmanager"]["probe"]["state"] == "UNKNOWN"
    assert entries["loki"]["probe"]["state"] == "UNKNOWN"
    assert entries["fleet-hub"]["probe"]["state"] == "UNKNOWN"
    assert all(e["probe"]["state"] == "UNKNOWN" for key, e in entries.items() if key in {"hawkui", "grafana-local", "prometheus"})
    assert set(entries["hawkui"]) == {"id", "domain", "label", "role", "href", "access", "owner_state", "probe"}


@pytest.mark.parametrize("key", ["id", "domain", "label", "role", "href", "access", "owner_state", "probe_id", "stale_after_s"])
def test_all_entry_fields_are_required(tmp_path, raw_catalog, key):
    del raw_catalog["entries"][0][key]
    with pytest.raises(ValueError):
        load_data(tmp_path, raw_catalog)


@pytest.mark.parametrize("key", ["path", "command", "probe_url", "password", "token", "probe"])
def test_forbidden_entry_fields(tmp_path, raw_catalog, key):
    raw_catalog["entries"][0][key] = "example"
    with pytest.raises(ValueError, match="fields"):
        load_data(tmp_path, raw_catalog)


@pytest.mark.parametrize(("key", "value"), [
    ("id", "unlisted"),
    ("domain", "unlisted"),
    ("domain", "project-governance"),
    ("access", "public"),
    ("owner_state", "UP"),
    ("owner_state", "STALE"),
    ("owner_state", "NOT_CONFIGURED"),
    ("owner_state", []),
    ("label", "HawkUI password=example"),
    ("role", "unlisted"),
    ("href", "//127.0.0.1:3000"),
    ("href", "http://127.0.0.1:99999"),
    ("href", "http://127.0.0.1:3000/path"),
    ("href", "http://127.0.0.1:3000?token=example"),
    ("href", "http://example:example@127.0.0.1:3000"),
    ("href", "http://example.invalid"),
    ("probe_id", "prometheus"),
    ("probe_id", "http://example.invalid"),
    ("stale_after_s", True),
    ("stale_after_s", 0),
    ("stale_after_s", float("inf")),
])
def test_invalid_entry_values(tmp_path, raw_catalog, key, value):
    raw_catalog["entries"][0][key] = value
    with pytest.raises(ValueError):
        load_data(tmp_path, raw_catalog)


def test_rejects_duplicate_entry_ids(tmp_path, raw_catalog):
    raw_catalog["entries"].append(raw_catalog["entries"][0])
    with pytest.raises(ValueError, match="duplicate entry id"):
        load_data(tmp_path, raw_catalog)


def test_invalid_catalog_envelope_rejects_non_object_and_missing_fields(tmp_path):
    for value in ([], {}, {"schema_version": 1}):
        with pytest.raises(ValueError):
            load_data(tmp_path, value)


def test_invalid_catalog_envelope_rejects_non_integer_schema_version(tmp_path, raw_catalog):
    raw_catalog["schema_version"] = True
    with pytest.raises(ValueError, match="schema version"):
        load_data(tmp_path, raw_catalog)


def test_invalid_catalog_envelope_rejects_unknown_top_level_fields(tmp_path, raw_catalog):
    raw_catalog["command"] = "example"
    with pytest.raises(ValueError, match="catalog fields"):
        load_data(tmp_path, raw_catalog)


def test_invalid_catalog_projects_as_error_envelope(tmp_path):
    from hawkui.product_entries import project_catalog

    path = tmp_path / "bad.json"
    path.write_text('{"schema_version":1,"entries":[]}', encoding="utf-8")
    assert project_catalog(path, {}, NOW) == {
        "schema_version": 1, "state": "ERROR", "reason": "catalog_invalid", "entries": []
    }


def test_catalog_order_is_canonical(tmp_path, raw_catalog):
    raw_catalog["entries"].reverse()
    assert load_data(tmp_path, raw_catalog) == load_catalog(CATALOG)


def test_rejects_duplicate_json_keys(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text('{"schema_version": 1, "entries": [], "entries": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_catalog(path)


def test_unverified_services_cannot_claim_named_owners(tmp_path, raw_catalog):
    for entry_id in ("hawkui", "grafana-local", "prometheus", "alertmanager", "loki", "swiftbar", "world-observatory", "fleet-hub"):
        entry = next(e for e in raw_catalog["entries"] if e["id"] == entry_id)
        entry["owner_state"] = "KNOWN"
        with pytest.raises(ValueError):
            load_data(tmp_path, raw_catalog)
        entry["owner_state"] = "UNKNOWN"


def test_fleet_hub_cannot_gain_a_probe(tmp_path, raw_catalog):
    fleet_hub = next(e for e in raw_catalog["entries"] if e["id"] == "fleet-hub")
    fleet_hub.update(probe_id="hawkui", stale_after_s=60)
    with pytest.raises(ValueError):
        load_data(tmp_path, raw_catalog)


def test_known_only_within_the_declared_freshness_window():
    catalog = load_catalog(CATALOG)
    hawkui = next(e for e in catalog if e["id"] == "hawkui")
    probe = {"state": "KNOWN", "observed_at": NOW - hawkui["stale_after_s"]}
    results = project_entries(catalog, {hawkui["probe_id"]: probe}, NOW)
    assert results[0]["probe"]["state"] == "KNOWN"
    assert all(e["probe"]["state"] == "UNKNOWN" for e in results[1:])
    stale = project_entries(catalog, {hawkui["probe_id"]: probe}, NOW + 0.01)[0]["probe"]
    assert stale == {"state": "STALE", "observed_at": probe["observed_at"], "reason": "expired"}


@pytest.mark.parametrize(("probe", "state"), [
    (None, "UNKNOWN"),
    ("KNOWN", "UNKNOWN"),
    ({"state": "KNOWN"}, "UNKNOWN"),
    ({"state": "KNOWN", "observed_at": NOW + 1}, "UNKNOWN"),
    ({"state": "KNOWN", "observed_at": float("nan")}, "UNKNOWN"),
    ({"state": "KNOWN", "observed_at": True}, "UNKNOWN"),
    ({"state": "KNOWN", "observed_at": NOW, "reason": "password=example"}, "UNKNOWN"),
    ({"state": "KNOWN", "observed_at": NOW, "reason": "timeout"}, "UNKNOWN"),
    ({"state": "UNAVAILABLE", "observed_at": NOW, "reason": "auth_required"}, "UNKNOWN"),
    ({"state": "UP", "observed_at": NOW}, "UNKNOWN"),
    ({"state": [], "observed_at": NOW}, "UNKNOWN"),
    ({"state": "UNAVAILABLE", "observed_at": NOW, "reason": "timeout"}, "UNAVAILABLE"),
    ({"state": "UNAVAILABLE", "reason": "probe_failed"}, "UNAVAILABLE"),
    ({"state": "NOT_CONFIGURED"}, "NOT_CONFIGURED"),
])
def test_nonhealthy_probe_observations(probe, state):
    projected = project_entries(load_catalog(CATALOG), {"hawkui": probe}, NOW)[0]["probe"]
    assert projected["state"] == state
    if state == "UNKNOWN":
        assert projected["observed_at"] is None
        assert projected["reason"] != "password=example"


def test_unrelated_or_injected_probe_fields_never_change_identity():
    catalog = load_catalog(CATALOG)
    probes = {
        "hawkui": {"state": "KNOWN", "observed_at": NOW, "id": "fleet-hub", "domain": "project-governance", "owner_state": "UNKNOWN"},
        "fleet-hub": {"state": "KNOWN", "observed_at": NOW},
        "world-observatory": {"state": "KNOWN", "observed_at": NOW},
    }
    original_catalog = copy.deepcopy(catalog)
    original_probes = copy.deepcopy(probes)
    expected = project_entries(catalog, {}, NOW)
    expected[0]["probe"]["reason"] = "malformed"
    assert project_entries(catalog, probes, NOW) == expected
    assert catalog == original_catalog
    assert probes == original_probes
