# 网络拓扑与暴露面

> [!NOTE]
> **2026-12-01 导读**：本文主体为 2026-10/11 实验网早期勘察与 `lab-gw-01` 跳板时代档案。自 **V6.2 All-Tailscale** 落地后，单位机器已全面直接接入 Tailscale 并废除 MBP 桥接与 `bot-01` 单点中转（仅 `unit-vm-01`/`02` 保持沙箱 `--shields-up` 与 `unit-nas-01` 暂经 `bot-01` 跳板）。现行网络拓扑与架构请查阅 [ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md](ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md) 与 [NETWORK-ARCHITECTURE.md](NETWORK-ARCHITECTURE.md)。

> **全景架构文档已独立**: 分层拓扑/传输三通道/故障推演矩阵/单点清单见 [NETWORK-ARCHITECTURE.md](NETWORK-ARCHITECTURE.md)(2026-11-09)。本文聚焦**实验网**(192.168.77.0/24)的现状/目标/ACL 草案。
> ⚠ 下方"现状"图为 2026-10 快照, 与 11 月现状的漂移见文末"2026-11-09 状态对账"。

## 现状

```
 [公网 VPS ×8]                       家里 LAN 192.168.31.0/24(小米路由器,UPnP 开启)
                                      ├─ mini   (control-01, 100.64.110.118)
        tailnet(Tailscale)           ├─ Studio (studio-01,  100.74.244.58)
 ───────────────────────────────────┤  └─ y7000p / 2014 MBP(常离线)
                                      │
                                    MBP (infer-01, 100.68.80.44)   ← 同时接单位有线/Wi-Fi 和 tailnet
                                      │  (实际充当桥)
                                      ▼
            单位实验网 192.168.77.0/24(随身 WiFi + 交换机)
              um870(PVE .10) ─ vm-code-01 .11 / vm-browser-01 .12
              bot-01..05 (.21–.25,bot-05 是 PBS)
```

问题:

1. **桥是笔记本**:MBP 休眠/移动,实验网立刻失联,且没有告警。
2. **MBP 双归属**:同时在单位网和 tailnet 上,等于单位网与家庭 tailnet 之间存在隐含通路。
3. **出口是随身 WiFi**:链路质量与带宽是实验网的单点,目前无监控。
4. 实验网机器**没有全局 IPv6**(随身 WiFi 这一跳没下发)。

## 实测事实补充(2026-10-24)

- 实验网网关 192.168.77.2 = MBP 的 USB 网卡 en8;MBP 的单位侧出口是另一块 USB 网卡(当前 en11,地址 192.168.17.x)。**MBP 同时是实验网的路由器和 NAT**,实验网的外网完全依赖它是否开机、是否转发。
- NAT 规则是手工加载的(`mbp-nat` 锚文件未被 `pf.conf` 引用,也没有 LaunchDaemon),重启即失效;接口名随 USB 网卡枚举顺序变化。
- 192.168.77.102 是实验网的**网管交换机 Tenda TEG2208D**(登录页脚本里 `PRODUCT_MODEL="TEG2208D"`,8 口)。它不是随身 WiFi。随身 WiFi(SSID `WIFI6-5C1C`,出厂网关 192.168.100.1)2026-10-24 从 MBP 扫描不到,实验网二层里也没有它的地址,当前状态未知(可能未通电或不在单位)。

### 交换机 Tenda TEG2208D(192.168.77.102)只读勘察,2026-10-24

- 管理页登录接口是 `POST /goform/userLogin`(JSON,密码为 Base64 后奇数位字符减 1 的混淆);查询接口 `/goform/getBasic|getStatis|getVlanCfg|getDevInfo|getSysInfo`。已登出,**未修改任何设置**。
- **VLAN 未启用**(全部端口 PVID 1、untagged),没有隔离问题。
- 交换机 IP 是 **DHCP 获取**(`autoIp=1`),网关与 DNS 都是 **192.168.77.1**。也就是说它当初是从一台 LAN IP 为 192.168.77.1 的 DHCP 服务器(应是随身 WiFi)拿的地址;而各 bot 的静态网关写的是 192.168.77.2(MBP)。两者并存过。
- 端口链路:1–6 为 1000M(五台 bot + um870),8 口 100M(MBP 的 USB 10/100 网卡,是流量大头),7 口曾无链路、之后起链为 100M 且累计 2550 个接收错误(疑似线缆/接口不稳,或设备刚上电)。
- 交换机运行约 18 小时(10-23 夜间重启过)。

## 目标

```
 mini(hub) ──tailnet ACL: 仅 22/9100──▶ lab-gw-01 (um870 上的专用 LXC, tag:lab-gw)
                                          │  唯一出口:tailscale 节点 + 堡垒 + 本地采集器
                          实验网 192.168.77.0/24(其余机器都不装 tailscale)
```

规则:

- 实验网只有 **lab-gw** 一个节点入 tailnet;**不开放式通告子网路由**(通告了就等于把整个网段暴露给 tailnet)。
- Tailscale ACL **默认拒绝**;只允许 hub → lab-gw 的 22 与 9100。
- 其余实验网机器一律经 `ProxyJump lab-gw`(`generated/ssh_config.fleet` 已按清单里的 `via` 生成)。
- **MBP 不再当桥**:撤销桥接;若仍需同时接单位网与 tailnet,关闭 IP 转发、不接受子网路由。
- 用 tag(`tag:home` / `tag:lab-gw` / `tag:cloud`)写 ACL,不按 IP。
- 监控 lab-gw 的外联延迟与掉线,并按 T0 处理(随身 WiFi 是链路单点)。

## 需要你在 Tailscale 管理台做的事(我无法代办)

1. 给 lab-gw 打 tag,创建 ACL(默认拒绝 + 上述放行)。
2. 为 lab-gw 生成一次性 auth key(**不要发给我或写进仓库**,在 lab-gw 上本地使用)。
3. 确认路由器 UPnP 是否需要保留(见 `docs/IPV6.md`)。

## 上线顺序(可回退)

0. 在 um870 上建专用 LXC `lab-gw-01`(Debian 13,1 vCPU/512MB;**不放在 bot 上**,见 ADR-0005)。创建前需要实验网恢复外网,并等你点头(动的是 PVE)。
1. 对 lab-gw-01 应用基线(`--check --diff` 先行)。
2. 装 tailscale,用 auth key 加入,打 tag;ACL 先放行再切换。
3. 在 hub 验证 `ssh bot-02`(经 lab-gw-01 跳转)与采集正常。
4. 把 `inventory/hosts.toml` 的 lab-gw-01 改 `status = "active"`、`reach = "tailnet"`、填 `tailnet_ip`、`role_deployed = true`,`make gen`。
5. 观察 24 小时后,撤销 MBP 的桥接。

## Studio 访问收紧(Tailscale ACL 草案,待用户在管理台操作)

目标:Studio 的 magpie 网关(3425)只有 mini 与 MBP 能连;SSH(22)只有 mini 与 MBP 能连。magpie 不能绑定到 tailnet,所以用 ACL 兜底。

前置:三台机器目前是"用户名下的设备",没有 tag,按设备写规则很别扭。两个办法:
1. **给设备打 tag**(`tag:hub`=mini、`tag:infer`=Studio、`tag:mobile`=MBP)。在管理台 Machines 里改 tag 即可,但打了 tag 的设备不再属于用户本人,SSH/Taildrop 等"按用户"的行为会变,先在一台非关键机器试。
2. 不打 tag,用 `autogroup` 之外的**主机别名**(Hosts 段落写 IP)写规则:`"studio": "100.74.244.58"`、`"mini": "100.64.110.118"`、`"mbp": "100.68.80.44"`。简单,但 IP 变了要改。

草案(方案 2,放进 ACL 的 `acls`/`hosts`;**先保留原有的"全放行"规则,确认新规则生效且 magpie 从 mini/MBP 仍可用后再删旧规则**):

```jsonc
"hosts": { "studio": "100.74.244.58", "mini": "100.64.110.118", "mbp": "100.68.80.44" },
"acls": [
  { "action": "accept", "src": ["mini", "mbp"], "dst": ["studio:22,3425"] }
  // …其余既有规则保持不动
]
```

验证:从 mini 与 MBP `curl -s -o /dev/null -w "%{http_code}" http://100.74.244.58:3425/v1/models` 仍返回 401;从任意其他 tailnet 设备应超时。改错可在管理台回滚到上一版 ACL。

## 2026-11-09 状态对账（拓扑图 vs 现实漂移）

上方"现状"图与问题清单是 2026-10 快照。一个月内已发生的变化：

| 图中状态 | 现实(2026-11) | 出处 |
|---|---|---|
| Studio 画在家庭 LAN 下 | **已迁单位**(2026-11-07), 现挂 192.168.77.202(实验网侧; ⚠ 2026-12-04 实测订正, 原登记 .103 与 .222 当日均无响应), tailnet 名 studio-home-01 保留 | hosts.toml:49-65 |
| bot-01..05 | **bot-01..08**(bot-06/07/08 已纳管); bot-01 已入 tailnet(100.99.63.14) 兼**实验网网关+跳板** | hosts.toml:130-149 |
| um870/vm-* 无 unit-studio/compute-i9 | 实验网新增 unit-studio-01(.112)与 compute-i9-01(.109) | hosts.toml:385-421 |
| MBP=实验网桥(问题①) | 桥角色已由 **bot-01** 接管(tailnet 侧网关), MBP 撤桥目标部分达成 | hosts.toml:138-149 |
| 随身 WiFi 状态未知 | 仍未知(192.168.100.1 扫不到); 实验网出口**仍是单点无监控** → NETWORK-ARCHITECTURE.md §7 红③ | NETWORK.md:30 |
| en8=77.2 实验网网关 | 接口名漂移: 现 **en10**=192.168.77.2; **en11**=192.168.17.248/16 = 单位 10.x 业务段唯一入口(11-09 内网失联案, 服务顺序错即死路) | hosts.toml:83 |
| MBP-nat 手工 NAT | 同旧: mbp-nat 锚仍未入 pf.conf, 重启即失效(桥角色已移 bot-01, 此项影响降低) | NETWORK.md:29 |

**目标态张力**: 本文"lab-gw-01 专用 LXC"方案(ADR-0005: 网关不放 bot 上)至今 proposed 未部署, 而 bot-01 实际已在当网关——与 ADR-0005 存在张力。二选一: 部署 lab-gw-01 落地 ADR, 或修订 ADR 承认 bot-01 现状(整改清单 NETWORK-ARCHITECTURE.md §7 红③)。
