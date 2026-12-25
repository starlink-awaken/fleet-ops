#!/bin/bash
# check-registry-drift.sh — 注册表 SSOT 与检测器期望的自动校验
#
# 背景：2026-12-25 手工对齐了 3 处（cockpit 宿主、ops-console 主机、board-sync 语义），
#       暴露出「注册表改了但检测器常量没同步」的系统性风险。
# 本工具自动比对两侧，不一致时输出差异清单（只读，不修改）。
set -uo pipefail

ROOT="$HOME/Documents/@WorldGenesis/world-genesis-v1.0"
REG_L3="$HOME/Project/fleet-ops/config/tailscale-service-registry.toml"
REG_YAML="$ROOT/genesis-collaboration/agx-exec/specs/service-registry.yaml"
CHECKER="$HOME/monitoring/service_drift_check.py"

echo "########## 1. 文件存在性 ##########"
for f in "$REG_L3" "$REG_YAML" "$CHECKER"; do
  if [ -f "$f" ]; then
    echo "  ✅ $(basename "$f")"
  else
    echo "  ❌ 缺失: $f"
    exit 2
  fi
done

echo ""
echo "########## 2. YAML 语法校验 ##########"
python3 -c "
import yaml, sys
try:
    d = yaml.safe_load(open('$REG_YAML'))
    print(f'  ✅ service-registry.yaml: managed={len(d[\"managed\"])} 条')
except Exception as e:
    print(f'  ❌ YAML 解析失败: {e}')
    sys.exit(1)
" || exit 1

echo ""
echo "########## 3. 关键字段一致性比对 ##########"
python3 <<'PY'
import re, sys, yaml

L3 = __import__('os').path.expanduser('~/Project/fleet-ops/config/tailscale-service-registry.toml')
YML = __import__('os').path.expanduser('~/Documents/@WorldGenesis/world-genesis-v1.0/genesis-collaboration/agx-exec/specs/service-registry.yaml')
CHK = __import__('os').path.expanduser('~/monitoring/service_drift_check.py')

l3_text = open(L3).read()
y = yaml.safe_load(open(YML))
chk = open(CHK).read()

# 解析 L3 服务块
l3 = {}
for block in re.split(r'\[\[service\]\]', l3_text)[1:]:
    m = re.search(r'name\s*=\s*"([^"]+)"', block)
    if not m: continue
    def g(k):
        mm = re.search(k + r'\s*=\s*"([^"]+)"', block)
        return mm.group(1) if mm else ''
    mp = re.search(r'local_port\s*=\s*(\d+)', block)
    l3[m.group(1)] = {
        'host': g('host'), 'address': g('address'),
        'local_port': int(mp.group(1)) if mp else None,
        'expose': g('expose'),
    }

issues = []

# 3.1 ops-console 宿主
oc = l3.get('ops-console', {})
chk_host = re.search(r"OPS_CONSOLE_CANONICAL_HOST\s*=\s*'([^']+)'", chk)
if chk_host:
    expect = chk_host.group(1)
    actual = oc.get('host')
    if expect != actual:
        issues.append(f"ops-console 宿主: L3={actual} / 检测器期望={expect}")

# 3.2 cockpit 地址
ck = l3.get('cockpit', {})
m = re.search(r"cockpit\['address'\]\s*==\s*'([^']+)'", chk)
if m:
    expect = m.group(1)
    actual = ck.get('address')
    if expect != actual:
        issues.append(f"cockpit 地址: L3={actual} / 检测器期望={expect}")

# 3.3 L3_EXPECT 里的端口与 L3 注册表比对
m = re.search(r'L3_EXPECT\s*=\s*\{(.*?)\n\}', chk, re.S)
if m:
    for line in m.group(1).splitlines():
        mm = re.search(r"'([^']+)':\s*\('([^']+)',\s*'([^']+)',\s*(\d+)\)", line)
        if not mm: continue
        key, name, expose, port = mm.groups()
        if name not in l3:
            issues.append(f"L3_EXPECT 引用 {name} 但 L3 无此服务")
            continue
        if l3[name]['expose'] != expose:
            issues.append(f"{name} expose: L3={l3[name]['expose']} / 期望={expose}")
        if l3[name]['local_port'] != int(port):
            issues.append(f"{name} 端口: L3={l3[name]['local_port']} / 期望={port}")

# 3.4 YAML 里 expected: manual 的服务是否被检测器正确跳过
manual = [m2['id'] for m2 in y['managed'] if m2.get('expected') == 'manual']
if manual:
    has_skip = 'expected' in chk and "manual" in chk
    if not has_skip:
        issues.append(f"YAML 有 {len(manual)} 个 expected: manual，但检测器无跳过逻辑")

print(f"  L3 服务数: {len(l3)}")
print(f"  YAML managed: {len(y['managed'])}")
print(f"  expected:manual 项: {len(manual)} {manual if manual else ''}")

if issues:
    print(f"\n  ⚠️ 发现 {len(issues)} 处不一致:")
    for i in issues:
        print(f"    - {i}")
    sys.exit(1)
else:
    print("\n  ✅ 全部一致")
PY

rc=$?
echo ""
echo "########## 4. 结论 ##########"
if [ $rc -eq 0 ]; then
  echo "  ✅ 注册表与检测器一致"
else
  echo "  ⚠️ 存在不一致，需对齐（详见上方清单）"
fi
exit $rc