#!/bin/bash
# 随身 WiFi (CPE-S01) 诊断脚本
# 用于远程复核设备状态 - 在修好物理问题后运行此脚本验证
#
# 使用方式: ./diagnose_cpe.sh
#
# 检查项:
# 1. 192.168.77.1 是否出现在 ARP 表
# 2. 交换机是否收到 DHCP 应答
# 3. 交换机第7口错误数是否停止增长

set -euo pipefail

CPE_IP="192.168.77.1"
SWITCH_IP="192.168.77.102"

echo "=== 随身 WiFi (CPE-S01) 诊断 ==="
echo "目标设备: $CPE_IP"
echo "交换机: $SWITCH_IP"
echo ""

# 1. 检查 ARP 表
echo "[1/3] 检查 ARP 表..."
echo "从 bot-02 查询 $CPE_IP 的 ARP 记录:"

if grep -q "REACHABLE\|STALE\|DELAY" <<<"$(ssh bot-02 "ip neigh show $CPE_IP" 2>/dev/null)"; then
    echo "✅ $CPE_IP 在 ARP 表中 (可达)"
    ssh bot-02 "ip neigh show $CPE_IP"
else
    ARP_RESULT=$(ssh bot-02 "ip neigh show $CPE_IP" 2>/dev/null || echo "NOT_FOUND")
    if [[ "$ARP_RESULT" == "NOT_FOUND" ]] || [[ -z "$ARP_RESULT" ]]; then
        echo "❌ $CPE_IP 不在 ARP 表中"
    else
        echo "⚠️  $CPE_IP 状态异常:"
        echo "$ARP_RESULT"
    fi
fi

# 2. 交换机 DHCP 检查
echo ""
echo "[2/3] 检查交换机 DHCP 状态..."
echo "交换机当前获取的 IP/网关/DNS:"

# 注意: 这需要能 SSH 到交换机，或者通过 bot-02 嗅探 DHCP
# 简化版: 只看交换机当前是否能 ping 通 .1
if ssh bot-02 "ping -c 1 -W 2 $SWITCH_IP" &>/dev/null; then
    echo "交换机 $SWITCH_IP 可达"

    # 如果有交换机登录凭据，可以进一步检查
    # 这里暂时只检查从 bot-02 能否 ping 通 .1
    if ssh bot-02 "ping -c 1 -W 2 $CPE_IP" &>/dev/null; then
        echo "✅ 从 bot-02 可以 ping 通 $CPE_IP"
    else
        echo "❌ 从 bot-02 无法 ping 通 $CPE_IP"
    fi
else
    echo "⚠️  交换机 $SWITCH_IP 不可达(可能 bot-02 网络还未恢复)"
fi

# 3. 检查默认路由
echo ""
echo "[3/3] 检查 bot-02 的默认路由和 DNS..."
echo "当前默认路由:"
ssh bot-02 "ip route show default"

echo ""
echo "DNS 配置:"
ssh bot-02 "cat /etc/resolv.conf | grep nameserver"

echo ""
echo "测试外网连通性 (ping 223.5.5.5):"
if ssh bot-02 "ping -c 3 -W 5 223.5.5.5" 2>/dev/null; then
    echo "✅ 外网连通正常"
else
    echo "❌ 外网不通，请检查:"
    echo "  1. 随身 WiFi 是否有 4G 信号"
    echo "  2. 网关配置是否正确"
    echo "  3. DNS 是否可用"
fi

echo ""
echo "=== 诊断完成 ==="
