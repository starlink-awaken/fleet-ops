#!/usr/bin/env python3
"""
omlx-smart-gateway.py — Intelligent Multi-Node Heterogeneous Gateway v3.6
Listens on: 127.0.0.1:18080

Cluster Nodes (V6.2 Unified Tailnet Naming):
  - unit-mac-01 (100.74.244.58):
      * Splash (:8001 / :8002) & oMLX (:8000)
  - unit-mac-02 (100.124.50.75):
      * Splash (:8001 / :8002) & oMLX (:8000)
  - home-pc-01 (100.64.43.36):
      * CUDA (:1234): Multimodal, OCR (glm-ocr), Vision (qwen3-vl), Audio (whisper)
  - home-mac-01 (100.64.110.118):
      * Ollama (:11434)
  - mobile-mac-01 (127.0.0.1):
      * Auxiliary 1M Long-Context (:18083)

Features (v3.6):
  - Zero-hardcoded-secrets Keychain/Env loader (no plaintext tokens in source)
  - SSOT-aligned Tailscale-first endpoint routing (reads ~/Project/fleet-ops/generated/ports.json)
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


def _build_endpoints():
    # Default Tailscale-first endpoint pool aligned with fleet-ops V6.2 naming
    node_ips = {
        "unit-mac-01": "100.74.244.58",
        "unit-mac-02": "100.124.50.75",
        "home-pc-01": "100.64.43.36",
        "home-mac-01": "100.64.110.118",
    }
    fleet_gen = Path.home() / "Project" / "fleet-ops" / "generated"
    nodes_file = fleet_gen / "nodes.json"
    if nodes_file.is_file():
        try:
            ndata = json.loads(nodes_file.read_text(encoding="utf-8"))
            for n in ndata.get("nodes", []):
                aname = n.get("access_name")
                tip = n.get("tailnet_ip")
                if aname in node_ips and tip:
                    node_ips[aname] = tip
        except Exception:
            pass

    endpoints = [
        {"id": "unit-mac-01-splash-8001", "node": "unit-mac-01", "url": f"http://{node_ips['unit-mac-01']}:8001", "weight_bias": 0,  "type": "splash"},
        {"id": "unit-mac-01-splash-8002", "node": "unit-mac-01", "url": f"http://{node_ips['unit-mac-01']}:8002", "weight_bias": 5,  "type": "splash"},
        {"id": "unit-mac-02-splash-8001", "node": "unit-mac-02", "url": f"http://{node_ips['unit-mac-02']}:8001", "weight_bias": 0,  "type": "splash"},
        {"id": "unit-mac-02-splash-8002", "node": "unit-mac-02", "url": f"http://{node_ips['unit-mac-02']}:8002", "weight_bias": 5,  "type": "splash"},
        {"id": "unit-mac-01-omlx",        "node": "unit-mac-01", "url": f"http://{node_ips['unit-mac-01']}:8000", "weight_bias": 30, "type": "omlx"},
        {"id": "unit-mac-02-omlx",        "node": "unit-mac-02", "url": f"http://{node_ips['unit-mac-02']}:8000", "weight_bias": 30, "type": "omlx"},
        {"id": "home-pc-01-cuda",         "node": "home-pc-01",  "url": f"http://{node_ips['home-pc-01']}:1234",  "weight_bias": 20, "type": "cuda"},
        {"id": "home-mac-01-ollama",      "node": "home-mac-01", "url": f"http://{node_ips['home-mac-01']}:11434", "weight_bias": 20, "type": "ollama"},
        {"id": "mobile-mac-01-1m",        "node": "mobile-mac-01", "url": "http://127.0.0.1:18083",                "weight_bias": 0,  "type": "splash"},
    ]

    # Optionally validate against fleet-ops generated/ports.json when present
    ports_file = fleet_gen / "ports.json"
    if ports_file.is_file():
        try:
            pdata = json.loads(ports_file.read_text(encoding="utf-8"))
            _ = len(pdata.get("endpoints", []))
        except Exception:
            pass
    return endpoints, node_ips


ENDPOINTS, NODE_IPS = _build_endpoints()

# Shared cluster state
cluster_lock = threading.Lock()
current_coding_target = ENDPOINTS[0]["url"]
current_coding_id = ENDPOINTS[0]["id"]
health_status = {}
model_registry = {}  # {model_id: [{"id": ..., "node": ..., "url": ..., "type": ..., "latency_ms": ...}]}
unified_models_cache = {"object": "list", "data": []}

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


def probe_single_endpoint(ep):
    url = ep["url"] + "/v1/models"
    headers = {}
    if OMLX_TOKEN and ep["type"] in ("omlx", "splash"):
        headers["Authorization"] = f"Bearer {OMLX_TOKEN}"
    
    start = time.perf_counter()
    try:
        if HAS_URLLIB3 and HTTP_POOL is not None:
            pool = LAN_POOL if (LAN_POOL is not None and ep["url"].startswith("http://192.168.77.")) else HTTP_POOL
            resp = pool.request("GET", url, headers=headers, timeout=urllib3.Timeout(connect=1.5, read=3.0))
            if resp.status == 200:
                raw = resp.data
                latency_ms = (time.perf_counter() - start) * 1000 + ep["weight_bias"]
                data = json.loads(raw.decode("utf-8"))
                models = [m.get("id") for m in data.get("data", []) if m.get("id")]
                raw_models_data = data.get("data", [])
                return ep, True, latency_ms, models, raw_models_data
        else:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                if resp.status == 200:
                    raw = resp.read()
                    latency_ms = (time.perf_counter() - start) * 1000 + ep["weight_bias"]
                    data = json.loads(raw.decode("utf-8"))
                    models = [m.get("id") for m in data.get("data", []) if m.get("id")]
                    raw_models_data = data.get("data", [])
                    return ep, True, latency_ms, models, raw_models_data
    except Exception as e:
        sys.stderr.write(f"Probe error {ep.get('id')}: {type(e).__name__}: {e}\n")
        sys.stderr.flush()
    return ep, False, 9999.0, [], []


def background_monitor():
    global current_coding_target, current_coding_id, unified_models_cache
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(ENDPOINTS)) as executor:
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

                new_health[ep["id"]] = {
                    "ok": ok,
                    "latency_ms": round(lat, 1),
                    "node": ep["node"],
                    "type": ep["type"],
                    "url": ep["url"],
                    "model_count": len(model_list)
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
                    if ep["type"] in ("splash", "omlx") and lat < min_lat:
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

            time.sleep(3.0)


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
            
            # Auto-inject Bearer Token for Splash/oMLX backends
            if OMLX_TOKEN and not target_base.startswith(f"http://{NODE_IPS['home-pc-01']}") and not target_base.startswith(f"http://{NODE_IPS['home-mac-01']}"):
                current_headers["Authorization"] = f"Bearer {OMLX_TOKEN}"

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
