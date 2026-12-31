#!/usr/bin/env python3
"""
omlx-smart-gateway.py — Intelligent Multi-Node Heterogeneous Gateway v3.6
Listens on: 127.0.0.1:18080

Cluster Nodes (V6.2 Unified Tailnet Naming):
  - unit-mac-01 (studio-01):
      * Splash (:8001 / :8002) & oMLX (:8000)
  - unit-mac-02 (unit-studio-01):
      * Splash (:8001 / :8002) & oMLX (:8000)
  - home-pc-01 (y7000p):
      * CUDA (:1234): Multimodal, OCR (glm-ocr), Vision (qwen3-vl), Audio (whisper)
  - home-mac-01 (control-01):
      * Ollama (:11434)

Features (v3.6):
  - Zero-hardcoded-secrets Keychain/Env loader (no plaintext tokens in source)
  - SSOT-derived Tailscale-first endpoint routing: the endpoint SET and every
    address come from the fleet-ops SSOT (generated/ports.json for the endpoint
    inventory + bind rules, generated/nodes.json for access_name -> tailnet_ip);
    SSOT root overridable via $FLEET_OPS_GENERATED_DIR (default
    ~/Project/fleet-ops/generated). Endpoint type (splash/omlx/cuda/ollama),
    weight_bias and endpoint order are this gateway's own routing semantics and
    stay local (ENDPOINT_POLICY). Slots absent from the SSOT fall back to the
    deprecated hardcoded URL when one exists; if the SSOT itself is unreadable
    the whole pool falls back to the deprecated hardcoded table and says so
    loudly in the startup log.
  - Persistent TCP Keep-Alive connection pooling via urllib3 with zero handshake overhead
  - Concurrent multi-node background health monitoring via ThreadPoolExecutor
  - Sub-millisecond zero-buffering SSE streaming pass-through with immediate socket flush
  - Vision & multimodal content detection (image_url auto-routed to unit-mac-01 / unit-mac-02 / CUDA)
  - Unified dynamic /v1/models catalog aggregation across all cluster nodes
  - Full observability response headers (X-Gateway-Backend, X-Gateway-Latency-Ms)
  - Detailed /gateway/status cluster telemetry
"""

import os
import sys
import time
import json
import subprocess
import threading
import concurrent.futures
import urllib.request
import urllib.error
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

try:
    import urllib3
    # Persistent connection pool with HTTP Keep-Alive
    HTTP_POOL = urllib3.PoolManager(
        num_pools=16,
        maxsize=32,
        timeout=urllib3.Timeout(connect=2.5, read=180.0),
        retries=False
    )
    
    def _detect_lan_ip():
        try:
            import subprocess
            out = subprocess.check_output(["ifconfig", "en0"], text=True)
            for line in out.splitlines():
                line = line.strip()
                if line.startswith("inet ") and "192.168.77." in line:
                    return line.split()[1]
        except Exception:
            pass
        return None

    # Do not hardcode source_address on multi-homed macOS (en0/en10/Tailscale) to prevent [Errno 65] No route to host
    LAN_POOL = HTTP_POOL

    HAS_URLLIB3 = True
except ImportError:
    HTTP_POOL = None
    LAN_POOL = None
    HAS_URLLIB3 = False

LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 18080

def _load_omlx_token():
    import subprocess
    try:
        found = subprocess.run(
            ["security", "find-generic-password", "-a", "omlx-smart-gateway", "-s", "omlx-smart-gateway", "-w"],
            capture_output=True, text=True,
        )
        token = found.stdout.strip()
        if found.returncode == 0 and token:
            return token
    except Exception:
        pass
    env_token = os.environ.get("OMLX_ADMIN_TOKEN", "").strip()
    if env_token:
        return env_token
    key_file = Path.home() / ".omlx" / "admin_api_key"
    try:
        file_token = key_file.read_text(encoding="utf-8").strip()
        if file_token:
            return file_token
    except OSError:
        pass
    sys.stderr.write("WARNING: OMLX admin token not found in Keychain, OMLX_ADMIN_TOKEN, or ~/.omlx/admin_api_key\n")
    return ""

OMLX_TOKEN = _load_omlx_token()

# Model aliases for semantic routing
MODEL_ALIASES = {
    "coding": "active-moe",
    "fast": "active-moe",
    "moe": "active-moe",
    "qwen-moe": "active-moe",
    "reasoning": "active-dense",
    "dense": "active-dense",
    "flagship": "active-dense",
    "qwen-dense": "active-dense",
    "long-context": "qwythos-9b-v2",
    "1m-reader": "qwythos-9b-v2",
    "qwythos": "qwythos-9b-v2",
}


# ---------------------------------------------------------------------------
# Endpoint pool — facts come from the fleet-ops SSOT, policy stays local.
# ---------------------------------------------------------------------------
# FACTS (which host/port/service exists and where it binds) are read from
# fleet-ops generated/ports.json + generated/nodes.json — the SSOT.
# SSOT root: $FLEET_OPS_GENERATED_DIR, default ~/Project/fleet-ops/generated.
#
# POLICY (smart-gateway's own routing semantics, NOT fleet facts):
#   type        - splash / omlx / cuda / ollama (drives auth + probe behaviour)
#   weight_bias - latency scoring tilt
#   order       - failover preference; ENDPOINTS[0] is the startup default
#                 coding target and MUST stay unit-mac-01-splash-8001.
ENDPOINT_POLICY = [
    # access_name,  service,    port, type,    weight_bias
    ("unit-mac-01", "splash",    8001, "splash", 0),
    ("unit-mac-01", "splash",    8002, "splash", 5),
    ("unit-mac-02", "splash",    8001, "splash", 0),
    ("unit-mac-02", "splash",    8002, "splash", 5),
    ("unit-mac-01", "omlx",      8000, "omlx",   30),
    ("unit-mac-02", "omlx",      8000, "omlx",   30),
    ("home-pc-01",  "lm-studio", 1234, "cuda",   20),
    ("home-mac-01", "ollama",   11434, "ollama", 20),
    ("home-mac-01", "lm-studio", 1234, "cuda",  20),
    ("unit-mac-03", "lm-studio", 1234, "cuda",   15),
    ("unit-mac-03", "ollama",   11434, "ollama", 20),
    ("unit-mac-04", "omlx",      8000, "omlx",   25),
    ("mobile-mac-01", "lm-studio", 1234, "cuda", 10),
]

# DEPRECATED: pre-SSOT hardcoded tailnet IPs. Last-resort fallback only, used
# when the SSOT cannot be read at all. Not a second source of truth.
LEGACY_NODE_IPS = {
    "unit-mac-01": "100.85.78.34",
    "unit-mac-02": "100.124.50.75",
    "home-pc-01": "100.64.43.36",
    "home-mac-01": "100.64.110.118",
    "unit-mac-03": "100.93.88.38",
    "unit-mac-04": "100.106.3.109",
    "mobile-mac-01": "127.0.0.1",
}

# DEPRECATED: the pre-SSOT hardcoded endpoint list, kept so that (a) a slot
# missing from the SSOT keeps its old URL instead of vanishing from the pool,
# and (b) the gateway still has upstream endpoints if the SSOT is unreadable.
# The old v3.6 list also carried a dead "mobile-mac-01:18083" slot; it is
# deliberately NOT reinstated here (nothing listens on that port — it only
# burned a probe timeout per cycle).
LEGACY_FALLBACK_SLOTS = {
    ("unit-mac-01", "splash",    8001),
    ("unit-mac-01", "splash",    8002),
    ("unit-mac-02", "splash",    8001),
    ("unit-mac-02", "splash",    8002),
    ("unit-mac-01", "omlx",      8000),
    ("unit-mac-02", "omlx",      8000),
    ("home-pc-01",  "lm-studio", 1234),
    ("home-mac-01", "ollama",   11434),
    ("home-mac-01", "lm-studio", 1234),
    ("unit-mac-03", "lm-studio", 1234),
    ("unit-mac-03", "ollama",   11434),
    ("unit-mac-04", "omlx",      8000),
    ("mobile-mac-01", "lm-studio", 1234),
}

# For nodes where raw TS IP is not reachable but Tailscale Serve FQDN/LAN is.
# Value can be a string URL or a list of URLs to try in order.
NODE_URL_OVERRIDES = {
    ("unit-mac-04", "omlx", 8000): "http://unit-mac-04.starling-lungfish.ts.net:8000",
    # LAN-first fallbacks (tailnet HTTP to these ports currently timing out from MBP)
    ("home-mac-01", "lm-studio", 1234): ["http://192.168.31.184:1234", "http://100.64.110.118:1234"],
    ("home-mac-01", "ollama",   11434): ["http://192.168.31.184:11434", "http://100.64.110.118:11434"],
    ("home-pc-01",  "lm-studio", 1234): ["http://192.168.31.36:1234", "http://100.64.43.36:1234"],
    # unit-mac-03 LM Studio: direct tailnet/LAN HTTP times out from MBP; local SSH tunnel is stable.
    ("unit-mac-03", "lm-studio", 1234): ["http://127.0.0.1:11234", "http://100.93.88.38:1234"],
}


_warned_once = set()

def _warn(msg, once_key=None):
    """Loud warning: goes to both launchd log streams (stdout + stderr) so a
    skipped slot or an SSOT fallback can never be silently dropped."""
    if once_key is not None:
        if once_key in _warned_once:
            return
        _warned_once.add(once_key)
    sys.stderr.write(f"[smart-gateway] {msg}\n")
    sys.stderr.flush()
    print(f"[smart-gateway] {msg}")
    sys.stdout.flush()


def _ssot_dir():
    """Root of the fleet-ops generated SSOT (override: FLEET_OPS_GENERATED_DIR)."""
    override = os.environ.get("FLEET_OPS_GENERATED_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / "Project" / "fleet-ops" / "generated"


def _load_ssot(gen_dir):
    """Read nodes.json + ports.json from the SSOT.

    Returns (by_access, tailnet_by_host, ports_by_host_service_port) where
    by_access maps access_name -> [host_id, ...] and tailnet_by_host maps
    host_id -> tailnet_ip. Raises on missing/unparsable files.
    """
    nodes = json.loads((gen_dir / "nodes.json").read_text(encoding="utf-8"))
    ports = json.loads((gen_dir / "ports.json").read_text(encoding="utf-8"))

    by_access = {}
    tailnet = {}
    for n in nodes.get("nodes", []):
        host_id = n.get("id")
        access = n.get("access_name")
        if host_id and access:
            by_access.setdefault(access, []).append(host_id)
        if host_id and n.get("tailnet_ip"):
            tailnet[host_id] = n["tailnet_ip"]

    rows = {}
    for e in ports.get("endpoints", []):
        rows.setdefault((e.get("host"), e.get("service"), e.get("port")), e)
    return by_access, tailnet, rows


def _endpoint_ids(policy):
    """Stable, gateway-local endpoint ids (clients key on them via
    /gateway/status and the model registry). When a node carries several
    endpoints of the same type the port is appended so ids stay unique.
    """
    counts = {}
    for (access, _svc, _port, etype, _bias) in policy:
        counts[(access, etype)] = counts.get((access, etype), 0) + 1
    ids = []
    for (access, _svc, port, etype, _bias) in policy:
        if counts[(access, etype)] > 1:
            ids.append(f"{access}-{etype}-{port}")
        else:
            ids.append(f"{access}-{etype}")
    return ids


def _token_for_ep(ep):
    tok = ep.get("token")
    if tok:
        return tok
    node = ep.get("node","")
    # per-node keychain/env override (no secrets in source)
    if node:
        envk = os.environ.get(f"OMLX_TOKEN_{node.upper().replace('-','_')}")
        if envk:
            return envk.strip()
        try:
            r = subprocess.run(
                ["security", "find-generic-password", "-a", f"omlx-smart-gateway-{node}", "-s", f"omlx-smart-gateway-{node}", "-w"],
                capture_output=True, text=True, timeout=2
            )
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
        except Exception:
            pass
    if ep["type"] in ("omlx", "splash"):
        return OMLX_TOKEN
    return None

def _build_endpoints():
    """Derive the endpoint pool from the fleet-ops SSOT.

    Address resolution follows ports.json `bind`:
      concrete IP      -> use it
      * / 0.0.0.0 / :: -> use the host's tailnet_ip from nodes.json
      127.0.0.1        -> local-only slot, not reachable cross-node -> skip
    """
    gen_dir = _ssot_dir()
    node_ips = dict(LEGACY_NODE_IPS)
    by_access, tailnet, ports_rows = {}, {}, {}
    ssot_ok = True
    try:
        by_access, tailnet, ports_rows = _load_ssot(gen_dir)
    except Exception as exc:
        ssot_ok = False
        _warn(f"WARNING: fleet-ops SSOT unavailable at {gen_dir} "
              f"({type(exc).__name__}: {exc})")
        _warn("WARNING: 回退到已废弃的硬编码端点表 (deprecated legacy fallback) — "
              "ports.json 一旦可用即不再走这条路径")

    if ssot_ok:
        # Node IPs are SSOT-derived: access_name -> tailnet_ip (nodes.json).
        for access, _svc, _port, _etype, _bias in ENDPOINT_POLICY:
            for host_id in by_access.get(access, []):
                ip = tailnet.get(host_id)
                if ip:
                    node_ips[access] = ip
                    break

    endpoints = []
    ids = _endpoint_ids(ENDPOINT_POLICY)
    for idx, (access, service, port, etype, bias) in enumerate(ENDPOINT_POLICY):
        row = None
        host_id = None
        for hid in by_access.get(access, []):
            cand = ports_rows.get((hid, service, port))
            if cand is not None:
                row, host_id = cand, hid
                break

        if row is None:
            # Slot not registered in the SSOT. Keep the old hardcoded URL when
            # one exists (the :8002 slots are live but not yet in the ledger);
            # otherwise drop the slot and say so by name.
            if (access, service, port) not in LEGACY_FALLBACK_SLOTS:
                _warn(f"WARNING: 跳过端点 {access}/{service}:{port} —— "
                      "SSOT 未登记且无旧硬编码值可回退")
                continue
            legacy_ip = node_ips.get(access)
            if not legacy_ip:
                _warn(f"WARNING: 跳过端点 {access}/{service}:{port} —— 无旧硬编码 IP 可回退")
                continue
            override = NODE_URL_OVERRIDES.get((access, service, port))
            override_urls = _ov_urls(override)
            if override_urls:
                url = override_urls[0]
                if ssot_ok:
                    _warn(f"WARNING: SSOT 未登记该端点 ⇒ 使用显式覆盖(旧硬编码兜底被覆盖): {access}/{service}:{port} -> {url}",
                          once_key=("legacy_slot_override", access, service, port, url))
            else:
                url = f"http://{legacy_ip}:{port}"
                if ssot_ok:
                    _warn(f"WARNING: SSOT 未登记该端点 ⇒ 沿用已废弃硬编码值"
                          f"（台账合并后自动切回）: {access}/{service}:{port} -> {url}",
                          once_key=("legacy_slot", access, service, port))
            ep_rec = {"id": ids[idx], "node": access, "url": url,
                              "weight_bias": bias, "type": etype, "token": _token_for_ep({"node":access,"type":etype,"token":None})}
            if len(override_urls) > 1:
                ep_rec["urls"] = override_urls
            endpoints.append(ep_rec)
            continue

        # Insurance against F29 regression: unit-mac-04's gateway is a
        # model_name facade; treating it as an upstream would make 04 load
        # models on demand, breaking the "10 slots are never bulk-loaded"
        # invariant. Never route through a gateway-typed endpoint.
        if "gateway" in (row.get("service") or ""):
            _warn(f"WARNING: 跳过端点 {row.get('id')} —— service 含 'gateway'"
                  "（网关是 model_name 门面，当上游会触发 04 侧按需加载，破坏 F29 不变量）")
            continue

        bind = str(row.get("bind") or "").strip()
        override = NODE_URL_OVERRIDES.get((access, service, port))
        local_host = os.uname().nodename.split('.')[0]
        is_local_node = access in (local_host, "mobile-mac-01") and local_host in ("mbp", "mobile-mac-01")
        def _ov_urls(ov):
            if ov is None: return []
            if isinstance(ov, str): return [ov]
            if isinstance(ov, (list, tuple)): return [u for u in ov if isinstance(u, str) and u]
            return []
        override_urls = _ov_urls(override)
        if bind in ("127.0.0.1", "localhost", "::1"):
            if override_urls:
                url = override_urls[0]
                _warn(f"INFO: {row.get('id')} bind={bind} 本机槽位但存在显式覆盖，使用 {url}" + (f" (+{len(override_urls)-1} fallback)" if len(override_urls)>1 else ""),
                      once_key=("override", access, service, port, url))
                ep_rec = {"id": ids[idx], "node": access, "url": url, "weight_bias": bias, "type": etype, "token": _token_for_ep({"node":access,"type":etype,"token":None})}
                if len(override_urls) > 1: ep_rec["urls"] = override_urls
                endpoints.append(ep_rec)
                continue
            if is_local_node:
                url = f"http://127.0.0.1:{port}"
                endpoints.append({"id": ids[idx], "node": access, "url": url,
                                  "weight_bias": bias, "type": etype, "token": _token_for_ep({"node":access,"type":etype,"token":None})})
                continue
            _warn(f"SKIP: {row.get('id')} bind={bind} 是本机专属槽位，跨节点不可用")
            continue
        if bind in ("", "*", "0.0.0.0", "::"):
            ip = tailnet.get(host_id)
            if not ip:
                _warn(f"SKIP: {row.get('id')} bind={bind} 但 nodes.json 无该 host 的 tailnet_ip")
                continue
        else:
            ip = bind
        if override_urls:
            url = override_urls[0]
        else:
            url = f"http://{ip}:{port}"
        ep_rec = {"id": ids[idx], "node": access, "url": url, "weight_bias": bias, "type": etype, "token": _token_for_ep({"node":access,"type":etype,"token":None})}
        if len(override_urls) > 1:
            ep_rec["urls"] = override_urls
        endpoints.append(ep_rec)

    print(f"[smart-gateway] endpoint pool: {len(endpoints)} endpoint(s) from {gen_dir}"
          f"{'' if ssot_ok else ' [LEGACY FALLBACK]'}")
    for ep in endpoints:
        print(f"[smart-gateway]   {ep['id']:26s} {ep['type']:8s} {ep['url']}")
    return endpoints, node_ips


ENDPOINTS, NODE_IPS = _build_endpoints()

# Shared cluster state
cluster_lock = threading.Lock()
_probe_cooldown_until = {}
_probe_cooldown_lock = threading.Lock()
_probe_fail_streak = {}
_probe_fail_streak_lock = threading.Lock()
PROBE_FAIL_GRACE = 5  # keep last-good on transient net errors for this many consecutive failures
PROBE_INTERVAL_SEC = 20  # avoid hammering oMLX /models (mac-04 has strict rate limits)
GATEWAY_STATE_FILE = os.path.expanduser("~/.local/state/omlx-smart-gateway-state.json")

def _load_gateway_state():
    global health_status, unified_models_cache, model_registry
    try:
        d = json.load(open(GATEWAY_STATE_FILE))
    except Exception:
        return
    hs = d.get("health_status")
    if isinstance(hs, dict) and hs:
        with cluster_lock:
            # only seed keys that look known; keep structure minimal
            for k, v in hs.items():
                if isinstance(v, dict):
                    health_status.setdefault(k, v)
    um = d.get("unified_models_cache")
    if isinstance(um, dict) and um.get("data"):
        with cluster_lock:
            if not unified_models_cache.get("data"):
                unified_models_cache = um
    mr = d.get("model_registry")
    if isinstance(mr, dict) and mr:
        with cluster_lock:
            if not model_registry:
                model_registry = mr
    cds = d.get("probe_cooldown_until")
    if isinstance(cds, dict) and cds:
        now = time.time()
        with _probe_cooldown_lock:
            for k, v in cds.items():
                try:
                    fv = float(v)
                    if fv > now:
                        _probe_cooldown_until[k] = fv
                except Exception:
                    pass

def _save_gateway_state():
    try:
        os.makedirs(os.path.dirname(GATEWAY_STATE_FILE), exist_ok=True)
        with _probe_cooldown_lock:
            cds = {k: v for k, v in _probe_cooldown_until.items() if isinstance(v, (int, float)) and v > time.time()}
        with cluster_lock:
            payload = {
                "saved_at": int(time.time()),
                "health_status": health_status,
                "unified_models_cache": unified_models_cache,
                "model_registry": model_registry,
                "probe_cooldown_until": cds,
            }
        tmp = GATEWAY_STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, GATEWAY_STATE_FILE)
    except Exception as e:
        sys.stderr.write(f"[smart-gateway] state save error: {e}\n")

current_coding_target = ENDPOINTS[0]["url"]
current_coding_id = ENDPOINTS[0]["id"]
health_status = {}
model_registry = {}  # {model_id: [{"id": ..., "node": ..., "url": ..., "type": ..., "latency_ms": ...}]}
unified_models_cache = {"object": "list", "data": []}

_load_gateway_state()

# Prefix-Affinity & Session Sticky State (ADR-0204 / Prefix Caching Enhancement)
affinity_lock = threading.Lock()
affinity_cache = {}  # {prefix_key: (target_base_url, expire_timestamp)}
AFFINITY_TTL = 1800.0  # 30 minutes sticky window


def extract_prefix_affinity_key(headers, parsed_body):
    """
    Extracts a stable conversation/prefix affinity key from headers or request payload.
    Ensures multi-turn chats stay pinned to the exact same cluster node for 0ms TTFT KV hits.
    """
    if not parsed_body or not isinstance(parsed_body, dict):
        return None
    # 1. Explicit headers or payload session IDs
    for k in ("x-conversation-id", "x-session-id", "conversation-id", "session-id"):
        v = headers.get(k)
        if v:
            return f"id:{v}"
    for k in ("conversation_id", "session_id", "chat_id"):
        v = parsed_body.get(k)
        if v:
            return f"id:{v}"

    # 2. Structural prompt prefix signature (System Prompt + First User Prompt)
    messages = parsed_body.get("messages")
    if isinstance(messages, list) and len(messages) > 0:
        first = messages[0] if isinstance(messages[0], dict) else {}
        f_role = str(first.get("role", ""))
        f_content = first.get("content", "")
        if isinstance(f_content, list):
            f_text = "".join(str(p.get("text", "")) for p in f_content if isinstance(p, dict))
        else:
            f_text = str(f_content)

        anchor = f"{f_role}:{f_text[:384]}"
        if f_role == "system" and len(messages) > 1:
            second = messages[1] if isinstance(messages[1], dict) else {}
            s_role = str(second.get("role", ""))
            s_content = second.get("content", "")
            if isinstance(s_content, list):
                s_text = "".join(str(p.get("text", "")) for p in s_content if isinstance(p, dict))
            else:
                s_text = str(s_content)
            anchor += f"|{s_role}:{s_text[:256]}"

        import hashlib
        return f"pfx:{hashlib.sha256(anchor.encode('utf-8')).hexdigest()[:16]}"
    return None


def _probe_urls(ep):
    urls = ep.get("urls")
    if isinstance(urls, list) and urls:
        return [u for u in urls if isinstance(u, str) and u]
    return [ep["url"]]

def probe_single_endpoint(ep, _retry=True, _url_idx=0):
    urls = _probe_urls(ep)
    if _url_idx >= len(urls):
        _url_idx = 0
    base_url = urls[_url_idx]
    url = base_url + "/v1/models"
    headers = {}
    now = time.time()
    with _probe_cooldown_lock:
        until = _probe_cooldown_until.get(ep["id"], 0)
    if now < until:
        with cluster_lock:
            prev = health_status.get(ep["id"], {})
        if prev.get("ok") and prev.get("models"):
            return ep, True, prev.get("latency_ms", 9999.0), prev.get("models", []), prev.get("raw_models", [])
        return ep, False, 9999.0, [], []
    tok = _token_for_ep(ep)
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    
    start = time.perf_counter()
    try:
        if HAS_URLLIB3 and HTTP_POOL is not None:
            pool = LAN_POOL if (LAN_POOL is not None and base_url.startswith("http://192.168.77.")) else HTTP_POOL
            # tailnet/FQDN links can be slower; keep bounded but tolerant
            resp = pool.request("GET", url, headers=headers, timeout=urllib3.Timeout(connect=2.5, read=10.0))
            if resp.status == 200:
                raw = resp.data
                latency_ms = (time.perf_counter() - start) * 1000 + ep["weight_bias"]
                data = json.loads(raw.decode("utf-8"))
                models = [m.get("id") for m in data.get("data", []) if m.get("id")]
                raw_models_data = data.get("data", [])
                with _probe_fail_streak_lock:
                    _probe_fail_streak[ep["id"]] = 0
                if hasattr(probe_single_endpoint, '_last_err'):
                    probe_single_endpoint._last_err.pop(ep.get('id'), None)
                if ep.get("url") != base_url:
                    ep["url"] = base_url
                return ep, True, latency_ms, models, raw_models_data
            if resp.status == 429:
                with _probe_cooldown_lock:
                    _probe_cooldown_until[ep["id"]] = time.time() + 300
                with cluster_lock:
                    prev = health_status.get(ep["id"], {})
                with _probe_fail_streak_lock:
                    _probe_fail_streak[ep["id"]] = 0
                if prev.get("ok") and prev.get("models"):
                    return ep, True, prev.get("latency_ms", 9999.0), prev.get("models", []), prev.get("raw_models", [])
                return ep, False, 9999.0, [], []
            # non-200: try next URL fallback before failing
            if _url_idx + 1 < len(urls):
                return probe_single_endpoint(ep, _retry=_retry, _url_idx=_url_idx + 1)
        else:
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=10.0) as resp:
                    if resp.status == 200:
                        raw = resp.read()
                        latency_ms = (time.perf_counter() - start) * 1000 + ep["weight_bias"]
                        data = json.loads(raw.decode("utf-8"))
                        models = [m.get("id") for m in data.get("data", []) if m.get("id")]
                        raw_models_data = data.get("data", [])
                        with _probe_fail_streak_lock:
                            _probe_fail_streak[ep["id"]] = 0
                        if hasattr(probe_single_endpoint, '_last_err'):
                            probe_single_endpoint._last_err.pop(ep.get('id'), None)
                        if ep.get("url") != base_url:
                            ep["url"] = base_url
                        return ep, True, latency_ms, models, raw_models_data
                    if _url_idx + 1 < len(urls):
                        return probe_single_endpoint(ep, _retry=_retry, _url_idx=_url_idx + 1)
            except urllib.error.HTTPError as he:
                if he.code == 429:
                    with _probe_cooldown_lock:
                        _probe_cooldown_until[ep["id"]] = time.time() + 300
                    with cluster_lock:
                        prev = health_status.get(ep["id"], {})
                    if prev.get("ok") and prev.get("models"):
                        return ep, True, prev.get("latency_ms", 9999.0), prev.get("models", []), prev.get("raw_models", [])
                if _url_idx + 1 < len(urls):
                    return probe_single_endpoint(ep, _retry=_retry, _url_idx=_url_idx + 1)
                raise
    except Exception as e:
        with cluster_lock:
            prev = health_status.get(ep["id"], {})
        _raw = f"{type(e).__name__}: {e}"
        import re as _re
        _raw = _re.sub(r' at 0x[0-9a-fA-F]+', '', _raw)
        _raw = _re.sub(r' object at 0x[0-9a-fA-F]+', '', _raw)
        msg = f"Probe error {ep.get('id')}: {_raw}"
        # avoid filling disk: log only when state changes (first fail / after ok)
        if prev.get("ok") or not getattr(probe_single_endpoint, '_last_err', {}).get(ep.get('id')) == msg:
            if not hasattr(probe_single_endpoint, '_last_err'):
                probe_single_endpoint._last_err = {}
            probe_single_endpoint._last_err[ep.get('id')] = msg
            sys.stderr.write(msg + "\n")
            sys.stderr.flush()
        transient = isinstance(e, (TimeoutError, OSError, ConnectionError))
        name = type(e).__name__.lower()
        if any(x in name for x in ("timeout", "connect", "protocolerror", "readtimeout", "remotedisconnected", "connectionreset")):
            transient = True
        if transient and _url_idx + 1 < len(urls):
            return probe_single_endpoint(ep, _retry=_retry, _url_idx=_url_idx + 1)
        if transient and _retry:
            time.sleep(0.6)
            return probe_single_endpoint(ep, _retry=False, _url_idx=_url_idx)
        if transient and prev.get("ok") and prev.get("models"):
            with _probe_fail_streak_lock:
                n = _probe_fail_streak.get(ep["id"], 0) + 1
                _probe_fail_streak[ep["id"]] = n
            if n <= PROBE_FAIL_GRACE:
                return ep, True, prev.get("latency_ms", 9999.0), prev.get("models", []), prev.get("raw_models", [])
        else:
            with _probe_fail_streak_lock:
                _probe_fail_streak[ep["id"]] = _probe_fail_streak.get(ep["id"], 0) + 1
    return ep, False, 9999.0, [], []


def background_monitor():
    global current_coding_target, current_coding_id, unified_models_cache
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(ENDPOINTS))) as executor:
        while True:
            best_target = None
            best_id = None
            min_lat = 9999.0
            
            new_health = {}
            new_model_registry = {}
            all_models_dict = {}

            # Parallel health probe across all cluster nodes
            futures = [executor.submit(probe_single_endpoint, ep) for ep in ENDPOINTS]
            for f in concurrent.futures.as_completed(futures):
                try:
                    ep, ok, lat, model_list, raw_list = f.result()
                except Exception:
                    continue

                prev_h = health_status.get(ep["id"], {})
                with _probe_fail_streak_lock:
                    fs = _probe_fail_streak.get(ep["id"], 0)
                with _probe_cooldown_lock:
                    cd_until = _probe_cooldown_until.get(ep["id"], 0)
                cd_remain = max(0, int(cd_until - time.time()))
                new_health[ep["id"]] = {
                    "ok": ok,
                    "latency_ms": round(lat, 1),
                    "node": ep["node"],
                    "type": ep["type"],
                    "url": ep["url"],
                    "model_count": len(model_list),
                    "models": model_list[:200],
                    "last_ok_ts": time.time() if ok else prev_h.get("last_ok_ts"),
                    "fail_streak": 0 if ok else fs,
                    "cooldown_remaining_s": cd_remain,
                }

                if ok:
                    for m_id in model_list:
                        if m_id not in new_model_registry:
                            new_model_registry[m_id] = []
                        new_model_registry[m_id].append({
                            "id": ep["id"],
                            "node": ep["node"],
                            "url": ep["url"],
                            "type": ep["type"],
                            "latency_ms": lat
                        })

                    for m_obj in raw_list:
                        mid = m_obj.get("id")
                        if mid and mid not in all_models_dict:
                            annotated = dict(m_obj)
                            annotated["cluster_node"] = ep["node"]
                            annotated["cluster_endpoint"] = ep["id"]
                            all_models_dict[mid] = annotated

                    # Best default coding target (Splash or lowest latency oMLX)
                    # Prefer healthy endpoints with models; keep bias in lat.
                    if ep["type"] in ("splash", "omlx") and model_list and lat < min_lat:
                        min_lat = lat
                        best_target = ep["url"]
                        best_id = ep["id"]

            with cluster_lock:
                health_status.clear()
                health_status.update(new_health)
                model_registry.clear()
                model_registry.update(new_model_registry)
                if best_target:
                    current_coding_target = best_target
                    current_coding_id = best_id
                unified_models_cache = {
                    "object": "list",
                    "data": list(all_models_dict.values())
                }
            _save_gateway_state()

            time.sleep(PROBE_INTERVAL_SEC)


class SmartGatewayHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        self.handle_proxy("GET")

    def do_POST(self):
        self.handle_proxy("POST")

    def do_PUT(self):
        self.handle_proxy("PUT")

    def do_DELETE(self):
        self.handle_proxy("DELETE")

    def handle_proxy(self, method):
        # 0. Health check endpoint
        if self.path in ("/health", "/healthz", "/ping"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            with cluster_lock:
                h_data = {
                    "status": "healthy" if len(model_registry) > 0 else "degraded",
                    "total_models": len(model_registry),
                    "coding_target": current_coding_id
                }
            self.wfile.write(json.dumps(h_data).encode("utf-8") + b"\n")
            return

        # 1. Cluster diagnostics endpoint
        if self.path == "/gateway/status":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            with cluster_lock:
                with affinity_lock:
                    active_affinity_sessions = len(affinity_cache)
                status_data = {
                    "cluster_version": "3.6-affinity-opt",
                    "connection_pool": "urllib3_keepalive" if HAS_URLLIB3 else "urllib_standard",
                    "default_coding_target": current_coding_target,
                    "default_coding_id": current_coding_id,
                    "endpoints": health_status,
                    "total_models_available": len(model_registry),
                    "prefix_affinity": {
                        "active_sessions": active_affinity_sessions,
                        "ttl_seconds": AFFINITY_TTL,
                        "default_context_tokens": 172025,
                        "kv_format": "int8"
                    },
                    "status_counts": {
                        "ok": sum(1 for v in health_status.values() if v.get("ok")),
                        "bad": sum(1 for v in health_status.values() if not v.get("ok")),
                    },
                    "bad_endpoints": [k for k,v in health_status.items() if not v.get("ok")],
                    "probe_interval_sec": PROBE_INTERVAL_SEC,
                    "compute_summary": {
                        "ok_model_slots": sum((v.get("model_count") or 0) for v in health_status.values() if v.get("ok")),
                        "unique_models": len({m for v in health_status.values() for m in (v.get("models") or [])}),
                    },
                    "model_inventory": {
                        m: [e["id"] + " (" + e["type"] + ")" for e in eps]
                        for m, eps in sorted(model_registry.items())
                    }
                }
            self.wfile.write(json.dumps(status_data, indent=2).encode("utf-8"))
            return

        # 2. Unified /v1/models catalog aggregation
        if method == "GET" and (self.path == "/v1/models" or self.path == "/v1/models/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            with cluster_lock:
                resp_bytes = json.dumps(unified_models_cache, indent=2).encode("utf-8")
            self.wfile.write(resp_bytes)
            return

        # 2b. Native LM Studio REST compatibility for omlxc (/api/v1/models)
        if method == "GET" and (self.path == "/api/v1/models" or self.path == "/api/v1/models/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            with cluster_lock:
                native_models = []
                for mid in model_registry.keys():
                    ctx_len = 172025
                    if any(k in mid.lower() for k in ("qwythos", "long-context", "1m-reader", "1m")):
                        ctx_len = 1048576
                    else:
                        for m_info in unified_models_cache.get("data", []):
                            if m_info.get("id") == mid:
                                ctx_len = m_info.get("context_length") or m_info.get("max_model_len") or ctx_len
                                break
                    native_models.append({
                        "key": mid,
                        "type": "llm",
                        "max_context_length": ctx_len,
                        "loaded_instances": [
                            {
                                "id": mid,
                                "config": {"context_length": ctx_len}
                            }
                        ]
                    })
                resp_bytes = json.dumps({"models": native_models}, indent=2).encode("utf-8")
            self.wfile.write(resp_bytes)
            return

        body = None
        content_len = self.headers.get("Content-Length")
        if content_len:
            body = self.rfile.read(int(content_len))

        # 3. Request payload inspection
        req_model = None
        has_vision = False
        is_streaming = False
        if body:
            try:
                parsed = json.loads(body.decode("utf-8"))
                req_model = parsed.get("model")
                is_streaming = bool(parsed.get("stream", False))
                
                # Detect image_url or multimodal input in messages
                messages = parsed.get("messages", [])
                for m in messages:
                    c = m.get("content")
                    if isinstance(c, list):
                        for part in c:
                            if isinstance(part, dict) and (part.get("type") in ("image_url", "image") or "image_url" in part):
                                has_vision = True
                                break
            except Exception:
                pass

        # 4. Resolve candidate backends
        targets_to_try = []

        if req_model:
            low_m = req_model.lower()
            if low_m in MODEL_ALIASES:
                req_model = MODEL_ALIASES[low_m]
                try:
                    if parsed and "model" in parsed:
                        parsed["model"] = req_model
                        body = json.dumps(parsed).encode("utf-8")
                except Exception:
                    pass
            with cluster_lock:
                registered_eps = model_registry.get(req_model, [])
            if registered_eps:
                sorted_eps = sorted(registered_eps, key=lambda x: x["latency_ms"])
                targets_to_try = [e["url"] for e in sorted_eps]

        if not targets_to_try:
            if self.path == "/v1/embeddings":
                # Embeddings priority: unit-mac-01 TS, unit-mac-02 TS, home-pc-01 CUDA, home-mac-01 Ollama
                targets_to_try = [
                    f"http://{NODE_IPS['unit-mac-01']}:8000",
                    f"http://{NODE_IPS['unit-mac-02']}:8000",
                    f"http://{NODE_IPS['home-pc-01']}:1234",
                    f"http://{NODE_IPS['home-mac-01']}:11434",
                ]
            elif has_vision:
                # Multimodal routing: unit-mac-01 TS, unit-mac-02 TS, home-pc-01 CUDA
                targets_to_try = [
                    f"http://{NODE_IPS['unit-mac-01']}:8000",
                    f"http://{NODE_IPS['unit-mac-02']}:8000",
                    f"http://{NODE_IPS['home-pc-01']}:1234",
                ]
            elif req_model:
                low_m = req_model.lower()
                if any(k in low_m for k in ("ocr", "whisper", "audio")):
                    targets_to_try = [f"http://{NODE_IPS['home-pc-01']}:1234"]
                elif any(k in low_m for k in ("qwythos", "long-context", "1m-reader")):
                    targets_to_try = ["http://127.0.0.1:18083"]
                else:
                    # Search model_registry for partial match
                    matched_urls = []
                    with cluster_lock:
                        for reg_name, eps in model_registry.items():
                            if req_model.lower() in reg_name.lower() or reg_name.lower() in req_model.lower():
                                for e in eps:
                                    matched_urls.append((e["latency_ms"], e["url"]))
                    if matched_urls:
                        matched_urls.sort()
                        targets_to_try = [u for _, u in matched_urls]

        # Fallback to default targets if no specific model match
        if not targets_to_try:
            with cluster_lock:
                targets_to_try = [current_coding_target] + [
                    ep["url"] for ep in ENDPOINTS if ep["url"] != current_coding_target and ep["type"] in ("splash", "omlx")
                ]

        # Deduplicate while preserving order
        seen_targets = set()
        deduped_targets = []
        for t in targets_to_try:
            if t not in seen_targets:
                seen_targets.add(t)
                deduped_targets.append(t)
        targets_to_try = deduped_targets

        # 4b. Prefix-Affinity & Sticky Session Routing
        # Ensures multi-turn chats with identical System Prompt or Session ID hit the same node for 0ms TTFT KV hits
        prefix_key = extract_prefix_affinity_key(self.headers, parsed if body else None)
        affinity_hit = False
        if prefix_key and targets_to_try:
            now = time.time()
            with affinity_lock:
                sticky_entry = affinity_cache.get(prefix_key)
                if sticky_entry:
                    sticky_url, exp = sticky_entry
                    if now < exp and sticky_url in targets_to_try:
                        targets_to_try.remove(sticky_url)
                        targets_to_try.insert(0, sticky_url)
                        affinity_hit = True

        # 5. Execute proxy request with transparent failover
        req_headers = {}
        for k, v in self.headers.items():
            if k.lower() not in ("host", "authorization", "content-length"):
                req_headers[k] = v

        start_time = time.perf_counter()

        for target_base in targets_to_try:
            forward_path = self.path
            if forward_path.startswith("/api/v1") and not target_base.endswith(":8000"):
                forward_path = forward_path.replace("/api/v1", "/v1", 1)
            target_url = target_base + forward_path
            current_headers = dict(req_headers)
            
            # Auto-inject Bearer Token for Splash/oMLX backends (per-endpoint override supported)
            ep_tok = None
            for _ep in ENDPOINTS:
                if _ep["url"] == target_base:
                    ep_tok = _token_for_ep(_ep)
                    break
            if ep_tok is None and not target_base.startswith(f"http://{NODE_IPS['home-pc-01']}") and not target_base.startswith(f"http://{NODE_IPS['home-mac-01']}"):
                ep_tok = OMLX_TOKEN
            if ep_tok:
                current_headers["Authorization"] = f"Bearer {ep_tok}"

            try:
                # Path A: urllib3 with Connection Pooling
                if HAS_URLLIB3 and HTTP_POOL is not None:
                    pool = LAN_POOL if (LAN_POOL is not None and target_base.startswith("http://192.168.77.")) else HTTP_POOL
                    resp = pool.request(
                        method,
                        target_url,
                        headers=current_headers,
                        body=body,
                        preload_content=False,
                        timeout=urllib3.Timeout(connect=2.5, read=180.0)
                    )
                    
                    elapsed_ms = (time.perf_counter() - start_time) * 1000
                    content_type = resp.headers.get("Content-Type", "")

                    if "application/json" in content_type:
                        raw_body = resp.read()
                        resp.release_conn()
                        
                        # Transparent failover for urllib3 if model not found on this node
                        if resp.status in (404, 502, 503) and target_base != targets_to_try[-1]:
                            continue
                        try:
                            resp_json = json.loads(raw_body.decode("utf-8"))
                            choices = resp_json.get("choices", [])
                            modified = False
                            for c in choices:
                                msg = c.get("message")
                                if isinstance(msg, dict):
                                    cnt = msg.get("content")
                                    reasoning = msg.get("reasoning_content")
                                    if (not cnt or not str(cnt).strip()) and reasoning and str(reasoning).strip():
                                        msg["content"] = str(reasoning).strip()
                                        modified = True
                            if modified:
                                raw_body = json.dumps(resp_json).encode("utf-8")
                        except Exception:
                            pass

                        if prefix_key and target_base and resp.status == 200:
                            now = time.time()
                            with affinity_lock:
                                affinity_cache[prefix_key] = (target_base, now + AFFINITY_TTL)

                        self.send_response(resp.status)
                        for h_key, h_val in resp.headers.items():
                            if h_key.lower() not in ("transfer-encoding", "content-length"):
                                self.send_header(h_key, h_val)
                        self.send_header("Content-Length", str(len(raw_body)))
                        self.send_header("X-Gateway-Backend", target_base)
                        self.send_header("X-Gateway-Latency-Ms", f"{elapsed_ms:.1f}")
                        self.send_header("X-Gateway-Affinity-Key", prefix_key if prefix_key else "none")
                        self.send_header("X-Gateway-Affinity-Hit", "true" if affinity_hit else "false")
                        self.end_headers()
                        self.wfile.write(raw_body)
                        return

                    # Streaming SSE / Chunked Transfer
                    if prefix_key and target_base and resp.status == 200:
                        now = time.time()
                        with affinity_lock:
                            affinity_cache[prefix_key] = (target_base, now + AFFINITY_TTL)

                    self.send_response(resp.status)
                    for h_key, h_val in resp.headers.items():
                        if h_key.lower() not in ("transfer-encoding", "content-length"):
                            self.send_header(h_key, h_val)
                    self.send_header("X-Gateway-Backend", target_base)
                    self.send_header("X-Gateway-Latency-Ms", f"{elapsed_ms:.1f}")
                    self.send_header("X-Gateway-Streaming-Mode", "pool-stream")
                    self.send_header("X-Gateway-Affinity-Key", prefix_key if prefix_key else "none")
                    self.send_header("X-Gateway-Affinity-Hit", "true" if affinity_hit else "false")
                    self.end_headers()

                    try:
                        buffer = b""
                        for chunk in resp.stream(amt=512, decode_content=False):
                            if not chunk:
                                break
                            if "text/event-stream" in content_type:
                                buffer += chunk
                                while b"\n" in buffer:
                                    line, buffer = buffer.split(b"\n", 1)
                                    line_strip = line.strip()
                                    if line_strip.startswith(b"data: ") and line_strip != b"data: [DONE]":
                                        try:
                                            data = json.loads(line_strip[6:].decode("utf-8"))
                                            choices = data.get("choices", [])
                                            modified = False
                                            for c in choices:
                                                delta = c.get("delta")
                                                if isinstance(delta, dict):
                                                    cnt = delta.get("content")
                                                    reasoning = delta.get("reasoning_content")
                                                    if (cnt is None or cnt == "") and reasoning:
                                                        delta["content"] = reasoning
                                                        modified = True
                                            if modified:
                                                line = b"data: " + json.dumps(data, ensure_ascii=False).encode("utf-8")
                                        except Exception:
                                            pass
                                    self.wfile.write(line + b"\n")
                                self.wfile.flush()
                            else:
                                self.wfile.write(chunk)
                                self.wfile.flush()
                        if buffer:
                            self.wfile.write(buffer)
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    finally:
                        resp.release_conn()
                    return

                # Path B: Standard library urllib.request
                else:
                    req = urllib.request.Request(target_url, data=body, method=method, headers=current_headers)
                    with urllib.request.urlopen(req, timeout=180.0) as remote_resp:
                        elapsed_ms = (time.perf_counter() - start_time) * 1000
                        content_type = remote_resp.headers.get("Content-Type", "")

                        if "application/json" in content_type:
                            raw_body = remote_resp.read()
                            try:
                                resp_json = json.loads(raw_body.decode("utf-8"))
                                choices = resp_json.get("choices", [])
                                modified = False
                                for c in choices:
                                    msg = c.get("message")
                                    if isinstance(msg, dict):
                                        cnt = msg.get("content")
                                        reasoning = msg.get("reasoning_content")
                                        if (not cnt or not str(cnt).strip()) and reasoning and str(reasoning).strip():
                                            msg["content"] = str(reasoning).strip()
                                            modified = True
                                if modified:
                                    raw_body = json.dumps(resp_json).encode("utf-8")
                            except Exception:
                                pass

                            if prefix_key and target_base and remote_resp.status == 200:
                                now = time.time()
                                with affinity_lock:
                                    affinity_cache[prefix_key] = (target_base, now + AFFINITY_TTL)

                            self.send_response(remote_resp.status)
                            for h_key, h_val in remote_resp.headers.items():
                                if h_key.lower() not in ("transfer-encoding", "content-length"):
                                    self.send_header(h_key, h_val)
                            self.send_header("Content-Length", str(len(raw_body)))
                            self.send_header("X-Gateway-Backend", target_base)
                            self.send_header("X-Gateway-Latency-Ms", f"{elapsed_ms:.1f}")
                            self.send_header("X-Gateway-Affinity-Key", prefix_key if prefix_key else "none")
                            self.send_header("X-Gateway-Affinity-Hit", "true" if affinity_hit else "false")
                            self.end_headers()
                            self.wfile.write(raw_body)
                            return

                        # Real-time SSE streaming with read1(1024)
                        if prefix_key and target_base and remote_resp.status == 200:
                            now = time.time()
                            with affinity_lock:
                                affinity_cache[prefix_key] = (target_base, now + AFFINITY_TTL)

                        self.send_response(remote_resp.status)
                        for h_key, h_val in remote_resp.headers.items():
                            if h_key.lower() not in ("transfer-encoding", "content-length"):
                                self.send_header(h_key, h_val)
                        self.send_header("X-Gateway-Backend", target_base)
                        self.send_header("X-Gateway-Latency-Ms", f"{elapsed_ms:.1f}")
                        self.send_header("X-Gateway-Streaming-Mode", "read1-stream")
                        self.send_header("X-Gateway-Affinity-Key", prefix_key if prefix_key else "none")
                        self.send_header("X-Gateway-Affinity-Hit", "true" if affinity_hit else "false")
                        self.end_headers()

                        try:
                            while True:
                                if hasattr(remote_resp, "read1"):
                                    chunk = remote_resp.read1(1024)
                                else:
                                    chunk = remote_resp.read(512)
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                                self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        return

            except urllib.error.HTTPError as e:
                if e.code in (404, 502, 503) and len(targets_to_try) > 1:
                    continue
                self.send_response(e.code)
                for h_key, h_val in e.headers.items():
                    if h_key.lower() not in ("transfer-encoding", "content-length"):
                        self.send_header(h_key, h_val)
                self.end_headers()
                self.wfile.write(e.read())
                return
            except Exception:
                continue

        self.send_response(502)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"error": "Bad Gateway - No active cluster node responded"}')


def main():
    monitor_thread = threading.Thread(target=background_monitor, daemon=True)
    monitor_thread.start()
    
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), SmartGatewayHandler)
    pool_desc = "urllib3 Keep-Alive pool" if HAS_URLLIB3 else "Standard urllib"
    print(f"Heterogeneous Smart Gateway v3.6 running on http://{LISTEN_HOST}:{LISTEN_PORT} ({pool_desc})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down gateway...")
        server.server_close()


if __name__ == "__main__":
    main()
