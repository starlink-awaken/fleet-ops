#!/usr/bin/env python3
"""Genesis Bark bridge: Alertmanager webhook -> Bark push.

Listens on 127.0.0.1:9098. Reads key from ~/.config/genesis/bark-key (600).
Never logs the key. GET /health for liveness.
"""
import http.client, json, os, socket, sys, time, urllib.error, urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY_PATH = os.path.expanduser('~/.config/genesis/bark-key')
LOG_PATH = os.path.expanduser('~/monitoring/bark/bridge.log')
BARK_BASE = 'https://api.day.app'
BARK_MAX_ATTEMPTS = 2
BARK_RETRY_DELAY_SEC = 1.5


def log(rec):
    rec['ts'] = datetime.now(timezone.utc).isoformat()
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def read_key():
    with open(KEY_PATH, encoding='utf-8') as f:
        return f.read().strip()


def _is_transient_net_error(exc):
    # HTTPError 是 URLError 子类但属服务端明确状态码（如 401/403），绝不盲重试。
    if isinstance(exc, urllib.error.HTTPError):
        return False
    return isinstance(exc, (urllib.error.URLError, TimeoutError, socket.timeout,
                            ConnectionError, http.client.HTTPException))


def bark_send(title, body, level='active', group='genesis', sound='bell'):
    key = read_key()
    payload = json.dumps({'title': title, 'body': body, 'group': group,
                          'level': level, 'sound': sound}, ensure_ascii=False).encode()
    req = urllib.request.Request(f'{BARK_BASE}/{key}', data=payload,
                                 headers={'Content-Type': 'application/json'}, method='POST')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    # 2026-12-31 实测 bridge.log 近300次约30次跨境瞬时网络失败而单次不重试直接丢推送；
    # 对纯网络瞬时异常最多 2 次尝试（最坏耗时 8+1.5+6=15.5s 有界），HTTP 状态错误立即抛出不重试。
    for attempt in range(1, BARK_MAX_ATTEMPTS + 1):
        try:
            with opener.open(req, timeout=8 if attempt == 1 else 6) as resp:
                return resp.status, resp.read(300).decode('utf-8', 'ignore')
        except Exception as exc:
            if not _is_transient_net_error(exc) or attempt >= BARK_MAX_ATTEMPTS:
                raise
            log({'event': 'retry', 'attempt': attempt + 1, 'error': str(exc)[:120]})
            time.sleep(BARK_RETRY_DELAY_SEC)


def format_payload(p):
    alerts = p.get('alerts', []) or []
    status = p.get('status', 'firing')
    count = len(alerts)
    names = []
    for a in alerts[:5]:
        labels = a.get('labels', {})
        ann = a.get('annotations', {})
        name = labels.get('alertname', '?')
        sev = labels.get('severity', '')
        summary = ann.get('summary', '')
        target = labels.get('instance') or labels.get('service') or labels.get('job') or ''
        line = f"{name} [{sev}]"
        if target:
            line += f" {target}"
        if summary:
            line += f" — {summary}"
        names.append(line)
    title = f"[{status.upper()}] {count} alert{'s' if count != 1 else ''}"
    body = '\n'.join(names) if names else 'no alert details'
    if count > 5:
        body += f"\n… +{count - 5} more"
    level = 'critical' if status == 'firing' and any(
        (a.get('labels', {}).get('severity') == 'critical') for a in alerts) else 'active'
    sound = 'alarm' if level == 'critical' else 'bell'
    return title, body, level, sound


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == '/health':
            self._send(200, {'ok': True, 'service': 'bark-bridge'})
        else:
            self._send(404, {'error': 'not found'})

    def do_POST(self):
        if self.path != '/alerts':
            self._send(404, {'error': 'not found'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            payload = json.loads(self.rfile.read(length) or b'{}')
            title, body, level, sound = format_payload(payload)
            try:
                code, text = bark_send(title, body, level=level, sound=sound)
                log({'event': 'sent', 'code': code, 'title': title, 'alerts': len(payload.get('alerts', []))})
                self._send(200, {'ok': True, 'bark_code': code})
            except Exception as e:
                log({'event': 'error', 'error': str(e)[:200], 'title': title})
                self._send(200, {'ok': False, 'error': 'send failed'})
        except Exception as e:
            log({'event': 'bad_request', 'error': str(e)[:200]})
            self._send(400, {'error': 'bad request'})

    def log_message(self, fmt, *args):
        pass


if __name__ == '__main__':
    server = ThreadingHTTPServer(('127.0.0.1', 9098), Handler)
    log({'event': 'started', 'port': 9098})
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
