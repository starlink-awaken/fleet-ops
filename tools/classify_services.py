#!/usr/bin/env python3
"""classify_services.py — 服务可达性分类与处置建议

对注册表服务做三次探测，输出分类：
  healthy   稳定可达（≥2/3 成功）
  flaky     抖动（1/3 成功）
  dead      稳定不可达，但节点存活（服务侧问题）
  node_down 节点本身不可达（节点离线）
  by_design 按设计不对 tailnet 暴露（expose=none）或预期停服（expected=stopped），不计故障

用法：python3 classify_services.py [--json PATH]
"""
import argparse
import json
import os
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor

REGISTRY = os.path.expanduser(
    '~/Project/fleet-ops/config/tailscale-service-registry.toml')


def parse_registry(path):
    if not os.path.exists(path):
        return []
    text = open(path, encoding='utf-8').read()
    out = []
    for block in re.split(r'\[\[service\]\]', text)[1:]:
        def g(k):
            m = re.search(k + r'\s*=\s*"([^"]+)"', block)
            return m.group(1) if m else ''
        m = re.search(r'name\s*=\s*"([^"]+)"', block)
        if not m:
            continue
        mp = re.search(r'local_port\s*=\s*(\d+)', block)
        vp = re.search(r'vip_port\s*=\s*(\d+)', block)
        out.append({
            'name': m.group(1),
            'host': g('host'),
            'address': g('address'),
            'local_port': int(mp.group(1)) if mp else None,
            'vip_port': int(vp.group(1)) if vp else None,
            'vip': g('vip'),
            'expose': g('expose') or 'none',
            'expected': g('expected') or '',
            'health_path': g('health_path') or '/',
            'tier': g('tier') or '-',
        })
    return out


def probe_once(svc):
    vip, vp = svc['vip'], svc['vip_port']
    addr, lp = svc['address'], svc['local_port']
    if vip.startswith('svc:') and vp:
        host = vip.replace('svc:', '') + '.starling-lungfish.ts.net'
        port = vp
    else:
        host, port = addr, lp
    if not host or not port:
        return None
    try:
        with socket.create_connection((host, port), timeout=4):
            return True
    except Exception:
        return False


def probe_node(ip):
    """节点存活：TCP 22"""
    if not ip:
        return None
    try:
        with socket.create_connection((ip, 22), timeout=4):
            return True
    except Exception:
        return False


def classify(svc):
    if svc.get('expected') == 'stopped':
        return {**svc, 'category': 'by_design', 'detail': '按预期停服（expected=stopped）'}
    if svc.get('expose') == 'none' and not (svc.get('vip') or '').startswith('svc:'):
        return {**svc, 'category': 'by_design', 'detail': '按注册表声明不对外暴露（expose=none）'}
    results = [probe_once(svc) for _ in range(3)]
    results = [r for r in results if r is not None]
    if not results:
        return {**svc, 'category': 'no-addr', 'detail': '注册表缺 address/port'}

    ok = sum(1 for r in results if r)
    node = probe_node(svc['address'])

    if ok >= 2:
        cat, detail = 'healthy', f'{ok}/3 成功'
    elif ok == 1:
        cat, detail = 'flaky', '1/3 成功（网络抖动）'
    else:
        is_vip = svc.get('vip', '').startswith('svc:') and bool(svc.get('vip_port'))
        if node is False and is_vip:
            # 探的是 VIP 端口而非宿主端口，宿主 TCP 22 不通不能归因成「宿主宕机」：
            # tag:hub 等观测点常被 ACL 拦截 VIP 或 22 端口（ops_selfcheck 亦有同类观测受限处理）。
            cat, detail = 'dead', 'VIP 端口不可达，且宿主 22 亦不可达（可能 ACL/尾网路径受限或后端故障；请从成员侧复核，勿直接判宿主宕机）'
        elif node is False:
            cat, detail = 'node_down', '节点 22 端口不可达'
        else:
            cat, detail = 'dead', '节点存活但服务端口不可达'

    return {**svc, 'category': cat, 'detail': detail,
            'success': ok, 'node_alive': node}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--json')
    args = ap.parse_args()

    svcs = parse_registry(REGISTRY)
    with ThreadPoolExecutor(max_workers=20) as ex:
        results = list(ex.map(classify, svcs))

    groups = {}
    for r in results:
        groups.setdefault(r['category'], []).append(r)

    order = ['healthy', 'flaky', 'dead', 'node_down', 'no-addr', 'by_design']
    print('=' * 78)
    print('服务可达性分类')
    print('=' * 78)
    for cat in order:
        items = groups.get(cat, [])
        if not items:
            continue
        icon = {'healthy': '✅', 'flaky': '⚠️', 'dead': '❌',
                'node_down': '🔴', 'no-addr': '➖', 'by_design': '⚪'}[cat]
        print(f'\n{icon} {cat} ({len(items)})')
        for it in sorted(items, key=lambda x: x['name']):
            print(f"   {it['name']:<44} {it['detail']}")

    if args.json:
        json.dump(results, open(args.json, 'w'), ensure_ascii=False, indent=1)
        print(f'\nJSON 已写入 {args.json}')

    # 退出码：有 dead 或 node_down 则非零
    bad = len(groups.get('dead', [])) + len(groups.get('node_down', []))
    return 0 if bad == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())