# 实验网恢复操作手册

## 当前状态
- **问题**: 随身 WiFi (192.168.77.1) 不应答，实验网全部机器无外网
- **已准备**: MBP 上有两个脚本，等 .1 恢复后立即执行

## P0: 修复随身 WiFi（需要现场操作）

### 物理检查清单
```
□ 设备电源灯是否亮？
□ 4G 信号灯状态如何？
□ 网口灯是否闪烁？
□ 交换机第7口灯状态？
```

### 故障排除步骤
1. **检查供电**: 确认电源适配器连接正常
2. **检查网线**: 尝试更换网线
3. **更换端口**: 尝试插到交换机其他端口
4. **等待启动**: 设备可能需要 2 分钟启动时间
5. **Reset（最后手段）**: 按住 reset 按钮 10 秒（⚠️ 会清空设置）

### 远程复核
修好物理问题后，在 MBP 上运行：
```bash
cd ~/Project/fleet-ops/scripts
./diagnose_cpe.sh
```

**期望输出**:
- ✅ 192.168.77.1 在 ARP 表中
- ✅ 从 bot-02 可以 ping 通 192.168.77.1
- ✅ 外网连通正常

---

## P1: Bot 网关切换（等 P0 完成）

### 金丝雀测试（bot-02）
```bash
cd ~/Project/fleet-ops/scripts

# 1. 先 dry-run 预览
./switch_bot_gateway.sh bot-02 --dry-run

# 2. 确认无误后正式执行
./switch_bot_gateway.sh bot-02
```

### 验证 bot-02
```bash
ssh bot-02 "ip route show default"    # 应该显示 via 192.168.77.1
ssh bot-02 "ping -c 3 223.5.5.5"       # 测试外网
```

### 推广到其他 bot
```bash
# bot-02 成功后，依次处理其他 bot
./switch_bot_gateway.sh bot-03
./switch_bot_gateway.sh bot-04
./switch_bot_gateway.sh bot-01  # bot-01 最后处理（它是跳板）
```

⚠️ **注意**: bot-05 是备份服务器，建议最后处理或单独确认

---

## 回滚方案

### 如果网关切换失败
每个脚本都会自动备份配置到：
```
/etc/network/interfaces.backup.YYYYMMDD_HHMMSS
```

手动回滚命令：
```bash
ssh bot-02 "cp /etc/network/interfaces.backup.* /etc/network/interfaces && systemctl restart networking"
```

### 如果完全失联
通过 MBP 的物理网口 (en8) 连接交换机，手动登录 bot 恢复。

---

## 配置详情

### 当前配置（需要改）
- bot-01~05: 网关 192.168.77.2 (MBP NAT，已死)
- DNS: 192.168.77.2

### 目标配置
- bot-01~05: 网关 192.168.77.1 (随身 WiFi)
- DNS: 192.168.77.1

### PVE 和 VM
- um870 (exec-host-01): 网关已经是 .1 ✅
- vm-code-01: 网关已经是 .1 ✅
- vm-browser-01: 网关已经是 .1 ✅

（它们在 10-23 WISP-CUTOVER 时已切换，只是 .1 不通所以没外网）

---

## 验证完成

全部切换完成后，运行：
```bash
cd ~/Project/fleet-ops
uv run --script tools/collect.py
```

检查 `~/.local/state/fleet-ops/state.json`，确认：
- 所有 lab 区域的机器 state = "up"
- v6_egress 字段存在（表示有外网）

---

## 需要注意

1. **不要恢复 MBP NAT**（红线，见交接文档 §0.1）
2. **bot-01 是跳板**，最后处理它的网关切换
3. **保留回滚路径**，配置自动备份
4. **实验网机器无法从 hub (mini) 直接访问**，必须经 MBP

---

## 联系人
- 交接方: Studio 上的 Claude Code 会话
- 接收方: MBP 上 work-agent
- 交接时间: 2026-10-24
