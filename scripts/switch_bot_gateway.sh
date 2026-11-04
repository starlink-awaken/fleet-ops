#!/bin/bash
# Bot 网关切换脚本 - 从 192.168.77.2 (MBP NAT已死) 切到 192.168.77.1 (随身WiFi)
# 使用方式: ./switch_bot_gateway.sh <bot-name> [--dry-run]
#
# 前置条件:
# 1. 192.168.77.1 已恢复并可达
# 2. MBP 可以 ssh 到目标 bot
# 3. 建议先在 bot-02 上测试(金丝雀)
#
# 风险: 网关配置错误会导致失联，务必保留回滚路径

set -euo pipefail

BOT_NAME="${1:-}"
DRY_RUN="${2:-}"

if [[ -z "$BOT_NAME" ]]; then
    echo "用法: $0 <bot-name> [--dry-run]"
    echo "示例: $0 bot-02 --dry-run"
    exit 1
fi

NEW_GW="192.168.77.1"
OLD_GW="192.168.77.2"

echo "=== Bot 网关切换: $BOT_NAME ==="
echo "目标: $OLD_GW -> $NEW_GW"
echo ""

# 1. 检查连通性
echo "[1/7] 检查 SSH 连通性..."
if ! ssh -o ConnectTimeout=5 "$BOT_NAME" "echo 'SSH OK'" &>/dev/null; then
    echo "❌ 无法连接到 $BOT_NAME，请检查 SSH 配置和网络"
    exit 1
fi
echo "✅ SSH 连接正常"

# 2. 检查当前配置
echo ""
echo "[2/7] 检查当前网络配置..."
CURRENT_CFG=$(ssh "$BOT_NAME" "cat /etc/network/interfaces 2>/dev/null || cat /etc/netplan/*.yaml 2>/dev/null || echo 'UNKNOWN'")

if echo "$CURRENT_CFG" | grep -q "netplan"; then
    CONFIG_TYPE="netplan"
    CONFIG_FILE=$(ssh "$BOT_NAME" "ls /etc/netplan/*.yaml | head -1")
elif echo "$CURRENT_CFG" | grep -q "iface"; then
    CONFIG_TYPE="interfaces"
    CONFIG_FILE="/etc/network/interfaces"
else
    echo "❌ 无法识别网络配置类型"
    echo "$CURRENT_CFG"
    exit 1
fi

echo "配置类型: $CONFIG_TYPE"
echo "配置文件: $CONFIG_FILE"

# 3. 显示当前网关
echo ""
echo "[3/7] 当前默认路由:"
ssh "$BOT_NAME" "ip route show default"

CURRENT_GW=$(ssh "$BOT_NAME" "ip route show default | awk '{print \$3}'")
echo "当前网关: $CURRENT_GW"

if [[ "$CURRENT_GW" == "$NEW_GW" ]]; then
    echo "⚠️  网关已经是 $NEW_GW，无需切换"
    exit 0
fi

# 4. 备份配置
echo ""
echo "[4/7] 备份配置文件..."
BACKUP_FILE="${CONFIG_FILE}.backup.$(date +%Y%m%d_%H%M%S)"
ssh "$BOT_NAME" "cp $CONFIG_FILE $BACKUP_FILE"
echo "✅ 备份到: $BACKUP_FILE"

# 5. 修改配置
echo ""
echo "[5/7] 修改网关配置..."

if [[ "$CONFIG_TYPE" == "interfaces" ]]; then
    # Debian /etc/network/interfaces 格式
    ssh "$BOT_NAME" "sed -i 's/gateway $OLD_GW/gateway $NEW_GW/g' $CONFIG_FILE"
    ssh "$BOT_NAME" "sed -i 's/dns-nameservers $OLD_GW/dns-nameservers $NEW_GW/g' $CONFIG_FILE"
else
    # netplan 格式
    ssh "$BOT_NAME" "sed -i 's/gateway4: $OLD_GW/gateway4: $NEW_GW/g' $CONFIG_FILE"
    ssh "$BOT_NAME" "sed -i 's/- $OLD_GW/- $NEW_GW/g' $CONFIG_FILE"  # DNS
fi

# 6. 显示修改后的配置
echo ""
echo "[6/7] 修改后的配置:"
ssh "$BOT_NAME" "cat $CONFIG_FILE"

if [[ "$DRY_RUN" == "--dry-run" ]]; then
    echo ""
    echo "🔍 DRY RUN 模式，恢复备份..."
    ssh "$BOT_NAME" "cp $BACKUP_FILE $CONFIG_FILE"
    echo "✅ 已恢复，未实际应用"
    exit 0
fi

# 7. 应用配置
echo ""
echo "[7/7] 应用配置..."
read -p "⚠️  确认应用？这会重启网络，可能导致短暂失联 (y/N): " -n 1 -r
echo
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo "已取消，恢复备份..."
    ssh "$BOT_NAME" "cp $BACKUP_FILE $CONFIG_FILE"
    exit 0
fi

if [[ "$CONFIG_TYPE" == "interfaces" ]]; then
    ssh "$BOT_NAME" "systemctl restart networking"
else
    ssh "$BOT_NAME" "netplan apply"
fi

echo ""
echo "✅ 配置已应用，等待 5 秒..."
sleep 5

# 8. 验证
echo ""
echo "[验证] 新的默认路由:"
if ssh -o ConnectTimeout=10 "$BOT_NAME" "ip route show default"; then
    echo ""
    echo "[验证] 测试外网连通性 (ping 223.5.5.5):"
    ssh "$BOT_NAME" "ping -c 3 223.5.5.5"
    echo ""
    echo "🎉 网关切换成功！"
else
    echo "❌ SSH 失联，可能需要手动恢复"
    echo "回滚命令: ssh $BOT_NAME 'cp $BACKUP_FILE $CONFIG_FILE && systemctl restart networking'"
    exit 1
fi
