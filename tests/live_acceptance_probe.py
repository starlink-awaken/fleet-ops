"""Opt-in live workspace acceptance probe (separated from deterministic unit tests per Codex MED-4).

Run explicitly against a live Genesis workspace to verify real mailbox reconciliation,
pinned sealed SHA-256 integrity, and live read-only consumer contracts (KOS / Agora / Cockpit / HawkUI).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from world_observatory.collab_engine import scan_mailbox_roots
from world_observatory.collectors import collect_full_snapshot
from world_observatory.knowledge_layer import search_kos_readonly
from world_observatory.provenance import iso_utc

DEFAULT_GENESIS = Path(
    os.environ.get(
        "WORLD_OBSERVATORY_GENESIS_ROOT",
        str(Path.home() / "Documents/@WorldGenesis/world-genesis-v1.0"),
    )
)


def main() -> int:
    genesis_root = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_GENESIS
    snap = collect_full_snapshot(genesis_root, enable_live_http=True)
    v = snap["views"]
    mb = scan_mailbox_roots(
        [
            ("genesis-collaboration/mailbox", genesis_root / "genesis-collaboration/mailbox"),
            ("round4/collaboration/mailbox", genesis_root / "round4/collaboration/mailbox"),
        ]
    )
    kos_live = search_kos_readonly("genesis", limit=3)

    report = {
        "observed_at": iso_utc(),
        "genesis_root": str(genesis_root),
        "snapshot_sha256": snap["snapshot_sha256"],
        "pinned_sealed_checks": {
            "office": v["A_overview"]["creator_office"]["state"] == "NORMAL" and v["A_overview"]["creator_office"]["digest_pinned"],
            "life": v["D_life"]["sealed_history"]["state"] == "NORMAL" and v["D_life"]["sealed_history"]["digest_pinned"],
            "rollup_026": v["F_value"]["resource_rollup_026"]["state"] == "NORMAL" and v["F_value"]["resource_rollup_026"]["digest_pinned"],
            "portfolio": v["F_value"]["portfolio_evidence"]["state"] == "NORMAL" and v["F_value"]["portfolio_evidence"]["digest_pinned"],
            "mem_002": v["E_knowledge"]["sealed_sources"]["p04_mem_002"]["state"] == "NORMAL" and v["E_knowledge"]["sealed_sources"]["p04_mem_002"]["digest_pinned"],
        },
        "mailbox": {
            "state": mb["state"],
            "total": mb["total_messages"],
            "invalid": mb["invalid_messages"],
            "duplicate_ids": len(mb["duplicate_ids"]),
            "corpus_sha256": mb["corpus_sha256"],
        },
        "live_consumer_contracts": {
            "hawkui_hosts": (v["B_topology"]["fleet_overview"]["data"] or {}).get("host_count"),
            "kos_stats_state": v["E_knowledge"]["live_interfaces"]["kos"]["state"],
            "kos_search_state": kos_live["state"],
            "kos_search_count": (kos_live["data"] or {}).get("count"),
            "agora_bos_state": v["E_knowledge"]["live_interfaces"]["agora_bos_memory"]["state"],
            "cockpit_memory_state": v["E_knowledge"]["live_interfaces"]["cockpit_memory_bridge"]["state"],
            "cockpit_compute_state": v["A_overview"]["cockpit_compute_freshness"]["state"],
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    all_pinned = all(report["pinned_sealed_checks"].values())
    ok = all_pinned and mb["invalid_messages"] == 0 and len(mb["duplicate_ids"]) == 0
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
