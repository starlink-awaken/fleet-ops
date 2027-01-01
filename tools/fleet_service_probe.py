#!/usr/bin/env python3
"""fleet_service_probe.py — 服务存活探测器

探测 L3 注册表里所有 expose=serve 的服务，暴露 Prometheus 指标：
  fleet_service_up{service,host,port}  1=可达 0=不可达
  fleet_service_probe_duration_seconds{service}  探测耗时

设计：只读探测，不修改任何服务；失败不重试（避免放大故障）。成功采样批次以单独的 Prometheus 时间指标标记，供消费者判别缓存新鲜度；`/health` 仅表示进程在线。
用法：python3 fleet_service_probe.py [--port 9200] [--interval 60]
"""
import argparse
import http.server
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse

REGISTRY = os.path.expanduser(
    os.environ.get('FLEET_SERVICE_REGISTRY') or '~/Project/fleet-ops/config/tailscale-service-registry.toml')

# 探测结果缓存：{service_key: (up, duration, service)}
CACHE = {}
CACHE_LOCK = threading.Lock()
LAST_SUCCESSFUL_REFRESH = None


def parse_registry(path):
    """解析 L3 注册表，返回 [{name, host, address, local_port, expose, health_path}]"""
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    text = open(path, encoding='utf-8').read()
    services = []
    for block in re.split(r'\[\[service\]\]', text)[1:]:
        def grab(key):
            m = re.search(key + r'\s*=\s*"([^"]+)"', block)
            return m.group(1) if m else ''
        m = re.search(r'name\s*=\s*"([^"]+)"', block)
        if not m:
            continue
        mp = re.search(r'local_port\s*=\s*(\d+)', block)
        vp = re.search(r'vip_port\s*=\s*(\d+)', block)
        vip = grab('vip')
        services.append({
            'name': m.group(1),
            'host': grab('host'),
            'address': grab('address'),
            'local_port': int(mp.group(1)) if mp else None,
            'vip_port': int(vp.group(1)) if vp else None,
            'vip': vip,
            'expose': grab('expose') or 'none',
            'health_path': grab('health_path') or '/',
        })
    return services


def probe_tcp(host, port, timeout=3.0):
    """TCP 连接探测"""
    t0 = time.time()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, time.time() - t0
    except (OSError, socket.timeout):
        return False, time.time() - t0


def probe_http(host, port, path, timeout=8.0):
    """HTTP 探测：接受任何 HTTP 状态码（含 401/404），只要服务应答即算可达"""
    t0 = time.time()
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        req = f"GET {path} HTTP/1.0\r\nHost: {host}\r\nUser-Agent: fleet-probe/1.0\r\nConnection: close\r\n\r\n"
        s.sendall(req.encode())
        # 循环读直到拿到状态行或超时
        buf = b''
        while len(buf) < 16:
            chunk = s.recv(16 - len(buf))
            if not chunk:
                break
            buf += chunk
        s.close()
        # 收到 HTTP/ 开头即算应答
        return buf.startswith(b'HTTP/'), time.time() - t0
    except (OSError, socket.timeout):
        return False, time.time() - t0


def probe_service(svc):
    """探测单个服务：VIP（MagicDNS）优先，无 VIP 才用节点 IP"""
    vip = svc.get('vip') or ''
    vip_port = svc.get('vip_port')
    address = svc.get('address') or ''
    local_port = svc.get('local_port')

    # VIP 模式：svc:name → name.starling-lungfish.ts.net
    if vip.startswith('svc:') and vip_port:
        domain = vip.replace('svc:', '') + '.starling-lungfish.ts.net'
        path = svc.get('health_path') or '/'
        if path == '/':
            return probe_tcp(domain, vip_port)
        return probe_http(domain, vip_port, path)

    # 无 VIP：用节点 IP
    if not address or not local_port:
        return None
    host = address
    if host.startswith('127.'):
        host = '127.0.0.1'
    path = svc.get('health_path') or '/'
    if path == '/':
        return probe_tcp(host, local_port)
    return probe_http(host, local_port, path)


def refresh():
    """并发刷新所有服务探测结果"""
    global LAST_SUCCESSFUL_REFRESH
    from concurrent.futures import ThreadPoolExecutor
    services = parse_registry(REGISTRY)
    results = {}

    def work(svc):
        # expose=none：注册表声明不对网络开放，不纳入存活探测
        if svc.get('expose') == 'none':
            return None
        try:
            r = probe_service(svc)
            if r is None:
                return None
            up, dur = r
            return (svc['name'], (1 if up else 0, dur, svc))
        except Exception:
            return (svc['name'], (0, 0.0, svc))

    def can_probe(service):
        # 注册表口径(expose = serve|native|none)：
        #   none   ⇒ 不对外暴露，不需要探测
        #   serve  ⇒ 经 tailscale serve 暴露（VIP 或节点地址任一可达即可探测）
        #   native ⇒ 已绑 tailnet IP，节点地址直接可达
        expose = service.get('expose')
        if expose == 'none':
            return True
        if expose in ('serve', 'native'):
            return bool((str(service.get('vip', '')).startswith('svc:') and service.get('vip_port'))
                        or (service.get('address') and service.get('local_port')))
        return False

    unprobeable = [service['name'] for service in services if not can_probe(service)]
    if unprobeable:
        raise ValueError(f"unprobeable exposed services: {', '.join(unprobeable)}")

    with ThreadPoolExecutor(max_workers=20) as ex:
        for res in ex.map(work, services):
            if res:
                results[res[0]] = res[1]

    observed_at = time.time()
    with CACHE_LOCK:
        CACHE.clear()
        CACHE.update(results)
        LAST_SUCCESSFUL_REFRESH = observed_at
    return len(results)


def refresher(interval):
    while True:
        try:
            refresh()
        except Exception as e:
            print(f"refresh error: {e}", file=sys.stderr)
        time.sleep(interval)


def render_metrics():
    lines = []
    with CACHE_LOCK:
        items = list(CACHE.items())
        observed_at = LAST_SUCCESSFUL_REFRESH
    for name, (up, dur, svc) in items:
        labels = f'svc_name="{name}",svc_host="{svc.get("host","")}",svc_port="{svc.get("local_port") or ""}"'
        lines.append(f'fleet_service_up{{{labels}}} {up}')
        lines.append(f'fleet_service_probe_duration_seconds{{{labels}}} {dur:.3f}')
    lines.append('# HELP fleet_service_count 已探测服务数')
    lines.append(f'fleet_service_count {len(items)}')
    lines.append('# HELP fleet_service_probe_last_success_timestamp_seconds 上次成功采样时间（Unix 秒）')
    lines.append('fleet_service_probe_last_success_timestamp_seconds ' + (str(observed_at) if observed_at is not None else 'NaN'))
    return '\n'.join(lines) + '\n'


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ('/metrics', '/'):
            body = render_metrics().encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; version=0.0.4')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == '/health':
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'ok')
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=9200)
    ap.add_argument('--interval', type=int, default=60)
    ap.add_argument('--once', action='store_true')
    args = ap.parse_args()

    if args.once:
        n = refresh()
        print(render_metrics())
        print(f"# probed {n} services", file=sys.stderr)
        return

    # 常驻模式：先绑监听再后台刷新。首轮 refresh 失败（如注册表缺失/不可探测）
    # 不能让守护直接退出 —— 监听必须活着，/health 可达，/metrics 如实报
    # "尚无成功刷新"（时间戳 NaN），后续周期继续重试。
    srv = http.server.HTTPServer(('127.0.0.1', args.port), Handler)
    threading.Thread(target=refresher, args=(args.interval,), daemon=True).start()
    print(f"fleet_service_probe listening on 127.0.0.1:{args.port}", file=sys.stderr)
    srv.serve_forever()


if __name__ == '__main__':
    main()