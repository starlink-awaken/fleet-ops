# ADR-0007 实验网出口冗余架构（235H 备出口 + egress-guard 守护）

状态:草案(2026-11-10, 出口冗余方案阶段0起笔; CPE 上架+演练后定稿)。补 ADR-0002(最小暴露)与 ADR-0006(bot-01 网关)的网络层。

## 背景
2026-11-09 随身 WiFi(77.1)单点故障实证: 出口+tailnet 中继+fleet 可观测性三连死。
2026-11-10 再证: 禁 ICMP(网关不回 ping) + 间歇抖动(3 测 1 死)。用户拍板 CPE 主/单位网备/WiFi 备2/235H 同机叠加(观测+备出口)。

## 决定
### 拓扑
```
Tenda(二层不动) ─┬─ 5G CPE 77.1 (主, DHCP唯一, 池 77.120-199, DNS=223+114)
                └─ 235H(enp170s0=77.31) ─┬─ enp171s0 → 单位网(备1, metric 200)
                                          └─ WiFi → 单位WiFi/热点(备2, metric 300)
bot×8/um870/vm×2: 双默认路由(主 100/备 200) + lab-egress-guard 守护
```

### 故障切换机制(核心: Linux 内核无 dead-gateway detection, 纯 metric 双路由是黑洞)
- **lab-egress-guard**(10s systemd timer): 主路 pin 探针(/32 via 77.1 → 119.29.29.29:53, TCP 不用 ICMP)连续 2 败 → 运行态 overlay `default via 77.31 metric 50`; 5 胜阻尼回切
- 探针 IP 与 DNS 分离(223+114 做 DNS, 119/120 专用探针——防 pin 把 DNS 流量钉死路)
- overlay 是运行态操作不动 networkd 配置——重启自动回 metric 偏好序(安全默认)

### "不抢实验网默认路由"的边界(对 ADR-0006/台账约束的澄清)
不抢 = ① 不做主路径(metric 100 永属 CPE 侧) ② 永不开 DHCP server ③ 永不发 RA(无 radvd) ④ 不替代 bot-01 跳板/网关职能。
合法 = 备路径(metric 200 持久)+ 故障期 overlay(metric 50 运行态可审计)。

### 已知边界(诚实记录)
- wpa_supplicant priority 只在(重)关联时生效, 不抢占已关联网络——"备2的备"语义
- NAT 切换时既有 TCP 连接必断(源地址变), 秒级重连属预期; 验收口径="新建连接 ≤60s 恢复"
- 单位网 v6(RA)治理: 全网 IPv6AcceptRA=no(随身 WiFi/CPE 的 v6 捣乱向量)

## 否决方案(附录)
纯 networkd 双路由裸奔(无DGD黑洞) / ECMP 权重(常态漏流量进单位网违隔离) / 235H GARP 冒名 77.1(CPE活上行死不敢接管+竞态) / VRRP/CPE 不参与协议 / 235H 当唯一网关(违边界④)。

## 落地进度
阶段0: 单位网矩阵✓(TCP53/UDP53/DERP通) 12台普查✓(bot×7=networkd/um870=ifupdown2[DNS指77.1单点待治]/vm×2+235H=netplan, 三管理器并存——阶段2 task 三分支) 告警链✓(push_checks+egress_via+backup-active, 122测试绿) | 阶段1: 235H软件面✓(双口/NAT持久化/guard v2) | 阶段2-5: CPE到货后推进。
