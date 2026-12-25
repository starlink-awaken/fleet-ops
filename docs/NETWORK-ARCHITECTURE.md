# 网络体系架构（全景 + 依赖推演）

> 2026-11-09 首版 · 覆盖全部 30 台机器的网络面架构文档。
> 2026-12-04 订正：网络设施层现场核认（§1.1）—— 交换机地址/型号订正、清单外设备核认表、
> 两台已登记机器的 LAN 现址校正（compute-i9-01 .109→.215、infra-net-01 补 .237）。
> 2026-12-22 订正：tencent-sv（43.173.115.36）完成 TCP 9443/UDP 3478 安全组放行、跨观测点 HTTPS/STUN 验收，并纳管为 DERP Region 905；aly（47.253.89.56）重装 Rocky Linux 9.4 后完成 DERP Region 907 部署与三点 HTTPS/STUN 验收；bj-aly（39.105.203.11）完成旧 Region 901 配置隔离、DERP Region 908 部署与三点 HTTPS/STUN 验收。当前控制面自建 DERP 为 900、901、903、904、905、906、907、908 八个 Region；907/908 位于 Alibaba Cloud AS45102，彼此共享云厂商和 ASN，但物理宿主独立，并与 Tencent Cloud 族分离。下方早期段落保留为历史过程证据，当前机器事实以 `inventory/hosts.toml` 与 `config/derp_map.toml` 为准。
> 2026-12-21 订正：tencent-light-01（82.156.154.76）重装 Rocky Linux 9.4 后重新纳管为 DERP Region 906。906 的 TCP 8443、UDP 3478、HTTPS /derp/probe、外部 STUN 均已验收；SSH 已收口为公钥认证。
> 2026-12-09 订正：**自建 DERP 收敛成 1 台在役中继** —— 控制台 derpMap 的 region 901 已从
> bd-bj(120.48.23.127) 切到 derp.fshwjw.top(43.142.115.242, 与 900 同机)⇒ §1 图 / §3.1 /
> §4 域名表 / §5 关键路径 / §6 故障矩阵 / §7 红①′ 均已按新拓扑重写; 代价 = 跨中继冗余没了
> (bd-bj 退为倒备, 8443 实测 OPEN, 改指它是分钟级控制台动作)。详见
> [PLAN-2026-12-05-unit-site-reliability.md](PLAN-2026-12-05-unit-site-reliability.md) §0.28。
> 事实源: `inventory/hosts.toml`(机器/端点 SSOT)、`config/*.toml`(调度/阈值/到期)、运行态实测(标注时间戳)。
> 本文管"网络面全景"; 采集监控面见 [ARCHITECTURE.md](ARCHITECTURE.md), 排查 SOP 见 [RUNBOOK-troubleshooting.md](RUNBOOK-troubleshooting.md)。
> 维护约定: 网络拓扑变更(迁机/换网关/加减 DERP)时同步更新本文; 机器级事实仍以 hosts.toml 为准, 本文只做投影。

## 1. 总览 — 分层拓扑

```
┌─ 接入层 ────────────────────────────────────────────────────────────────┐
│  家庭(联通) 192.168.31.0/24      单位(电信) 192.168.77.0/24 实验网        │
│  ├ mini .237 (en0)              ├ bot-01 .21 (网关+跳板, 双归属 tailnet) │
│  ├ nas .180 (实测不可达≠不存在)  ├ bot-02..08 .22-.28 (via bot-01)       │
│  └ embp2014 (旧 .195 已不可达)   ├ um870 .10 / vm-code .11 / vm-browser .12 │
│                                 ├ Tenda 网管交换机 .201 (TEG2208D 8口)   │
│  单位(电信) 续:                  ├ studio-01 .103 / unit-studio-01 .112  │
│  ├ MBP en0 .100 + en10 .2 (77段)├ compute-i9-01 .215(2026-12-04 实测现址)  │
│  ├ MBP en11 192.168.17.248(/16) ══ 10.0.0.0/8 业务段唯一入口 (11-09案)   │
│  └ lab-gw-01 拟 .30 (proposed)                                              │
│  云 VPS ×10 (公网 v4, 见 §3)     移动: iPhone / MBP 双栖(家=联通/单位=电信)│
│  网络设施(不进机器清单, 见 §1.1):                                     │
│   ├ 单位主路由 .77.1(默认路由/DNS) · 随身 WiFi .177.1(4G 网关)         │
│   └ Tenda 网管交换机 .77.201(TEG2208D 8 口)                              │
└──────────────────────────────────────────────────────────────────────────┘
        │三条并行传输通道(分工见 §2)
┌─ 传输层 ────────────────────────────────────────────────────────────────┐
│ ① Tailscale tailnet: 9+1 节点(CGNAT 100.64/10) ── DERP 自建中继(现役 8 Region): │
│    900/901 derp(tencent-sh, 同主机) / 903 bwg3 / 904 hk-vm / 905 tencent-sv / 906 tencent-light / 907 aly / 908 bj-aly │
│    ★实测(11-09): MBP→mini 走 901 bjc 中继非 P2P —— DERP 是活跃路径       │
│    ★实测(12-05): 901 宿主 bd-bj 出口仅 0.0998 MB/s(0.8Mbps) ⇒ 单位网带宽  │
│      天花板在**中继机**而非网关; 候选宿主排名见 RUNBOOK-tailscale-direct  │
│      §4.1(tencent-sh 0.452 / bwg3 1.000 / bj-aly 0.417 MB/s)              │
│    ★订正(12-09): 901 已切到 derp.fshwjw.top(tencent-sh 宿主 43.142.115.242) │
│      ⇒ 900 与 901 现在是**同一台物理中继**(4.5× 提速), 代价 = 跨中继冗余没了  │
│      ⇒ bd-bj 退为**倒备**(8443 仍 OPEN, 改指它是分钟级控制台动作)          │
│ ② Clash 代理: SSOT(dotfiles 仓) → mini build → WebDAV :8090 → 各机 pull │
│    DNS 防污染: 6053 双国外DoH(#智能路由 detour) + policy cn/apple→223    │
│ ③ 直连 ssh: bwg3/bwg4 公网直连 + MBP 经 ProxyJump mini + sv 跳板备份  │
└──────────────────────────────────────────────────────────────────────────┘
        │
┌─ 服务层 ────────────────────────────────────────────────────────────────┐
│ 代理节点池: tencent-sv Reality(主力) / bwg3 CN2 GIA(AI/住宅) /           │
│   bwg4(2T/月 VMess, 住宅IP/AGY 主通道) / hk-vm Reality / aly(DERP 907 + Xray) / bj-aly(DERP 908) / parked ×3 │
│ DERP 中继 现役×8(900/901/903/904/905/906/907/908) · 外部心跳看门狗 sv/bd-bj · bd-bj 既有看门狗已接入 906 探针 │
└──────────────────────────────────────────────────────────────────────────┘
        │
┌─ 支撑层 ────────────────────────────────────────────────────────────────┐
│ 域名 fshwjw.top(CF) + LE 证书 ×4(acme 自动续) · DNS 6053 ·               │
│ 监控告警链: collect 5min → state.json → hawkui/swiftbar/ntfy + 探针群    │
└──────────────────────────────────────────────────────────────────────────┘
```

## 1.1 网络设施清单（与机器清单分表，2026-12-04 建）

> 路由器/交换机/AP/随身 WiFi **不进** `[[host]]`：机器清单是有版本的资产台账，采集器按它取样、
> 生成器按它投影 ssh/ansible/nodes.json —— 网络设施 DHCP 会漂、换代、临时插拔，混进去会让台账天天过期，
> 也会让采集器去“采集”根本不是机器的设备。归口见 `inventory/hosts.toml` 的 `[[facility]]` 表
> （与 `[[host]]`/`[[endpoint]]`/`[[volume]]` 同文件、同惯例，但**不是机器**）。

| 设施 id | 类型 | 地址 | 型号 | 现场核认硬证据（2026-12-04） |
|---|---|---|---|---|
| `unit-router-01` | 路由器 | 192.168.77.1 | 型号未知 | 默认路由行（netstat -rn，权威判据）+DNS 53+Web 80/443+TLS 自签证书（2018-02-22→2118-01-29，issuer=Default Company Ltd）+OUI `ec:6c:9f`=Chengdu Volans Technology |
| `unit-mifi-01` | 随身 WiFi | 192.168.177.1 | 型号未知 | 页面 title=`Wireless Router`+JS `g_platformName="mifi"`+`/xml` 返回 3 个 SIM 卡位+`asr_logo.png`+默认路由+DNS 53 |
| `unit-switch-01` | 交换机 | 192.168.77.201 | **Tenda TEG2208D** | 设备自身 `/js/libs/macro_config.js` 自报 `PRODUCT_MODEL=TEG2208D`/`MAX_SWITCH_PORTS=8`/`SUPPORT_POE=n`/`MAX_SWITCH_VLANS=32`/`TLS_AGG_PORT_COUNT=4`+OUI `0c:85:09`=SHEN ZHEN TENDA TECHNOLOGY |

**面板交叉核对**：采集中枢现场发现层（ARP 邻居 / 默认路由 / ping 存活 / 管理口）与 `[[facility]]` 双向核对 ——
清单有、现场无 ⇒ 显式列“现场未见”；现场有、清单无 ⇒ 显式列“待确认”。两边都不互相掩盖。

### 清单外设备核认表（2026-12-04，采集中枢只读取证）

| 地址 | 核认结论 | 硬证据 | 处置 |
|---|---|---|---|
| 192.168.77.1 | 单位主路由 | 见上表 | 已入 `[[facility]]` |
| 192.168.177.1 | 4G 随身 WiFi | 见上表 | 已入 `[[facility]]` |
| 192.168.77.201 | Tenda TEG2208D 网管交换机 | 见上表 | 已入 `[[facility]]` |
| 192.168.77.215 | **不是网络设施** = 已登记机器 `compute-i9-01`(unit-node-04) | 现场 MAC `00:e0:4c:b5:03:41` 与其 `wol_mac` 逐字节吻合；SSH `OpenSSH_9.6p1 Ubuntu`；仓内 `tools/verify_25g_cutover.py` 亦记该地址 | 改登记 lan_ip .109→.215 |
| 192.168.77.237 | **不是网络设施** = 已登记机器 `infra-net-01`(unit-net-01) | 现场 MAC `c8:ff:bf:0d:2f:6f`；SSH `OpenSSH_10.2p1 Ubuntu`；其 notes 已写“LAN DHCP 实测 192.168.77.237” | 补登记 lan_ip |
| 192.168.177.100 | **未确认**（疑似桥接 AP / 级联路由器） | ARP 可见（OUI `ec:6c:9f:ee:c6:86`=Tenda/Volans），但 ping/TCP/SSDP 全无响应（L2 活、三层过滤） | ⏸ **不补录**；需登入 Tenda 设备或查 MiFi DHCP 租约才能定性 |
| 192.168.177.102 | 私人 Apple 设备 | SSH `OpenSSH_10.3`+5000(AirPlay)+随机 MAC `3a:fb:d3:ff:01:e4` | 不属本 fleet，不处理 |
| 192.168.177.103 | 私人设备 | 随机 MAC `d2:76:1e:73:d3:56`，无端口 | 不属本 fleet，不处理 |
| 192.168.77.109 / .238 | 已死地址 | ARP incomplete（compute-i9-01 旧址） | 从清单撤下，移入 notes |

**核认方法学**：默认路由判网关、开管理口判管理型设备、设备自报 `macro_config.js` 判型号 ——
不用 MAC 厂商猜类型（厂商仅作辅证）。全程只读（GET/HEAD/nc/ping/arp/netstat），不登录设备后台，不臆测端口状态。

## 2. 传输层 — 三通道分工（"多通道抢答"家族病的解法）

> 家族病: 通道越多, 不设优先级/分工, 就越容易"最快者赢"而非"正确者赢"。
> 三案例同族: DNS 污染(DoH 抢答)、单位内网失联(默认路由被 en10 抢)、bwg2 QoS(v4 抢主路)。修法都是定分工, 不是加通道。

| 通道 | 职责 | 出口/依赖 | 不负责 |
|---|---|---|---|
| Tailscale | 跨域互联平面(9+1 节点): hub 采集、WebDAV、跨网 ssh、TS 服务 | DERP 自建中继现役 8 Region、7 个独立物理宿主故障域；900/901 共用 tencent-sh，900/901/905/906 属 Tencent Cloud，900/901/906 共享 AS45090，905 为 ASN 132203；907/908 属 Alibaba Cloud、共享 AS45102；另有 bd-bj 倒备 | 公网翻墙(明确不用 TS 出国) |
| Clash | 对外代理(20 节点/11 组) + 本地 DNS(6053 防污染) | SSOT 在 dotfiles 仓 → mini build → WebDAV 8090 分发; 智能路由 URLTest 自动择优 | 内网/tailnet 流量(NO_PROXY 放行 *.ts.net) |
| 直连 ssh | VPS 运维通道: bwg3/bwg4 公网直连 + ProxyJump mini(单位 v6 黑洞) + tencent-sv 跳板(家宽被墙时); 原 bwg2 已退役 | bwg4 67.216.223.199:22(固定观察者); bwg4 KiwiVM 月重置日待补(bwg3=每月 2 日) | — |

**NO_PROXY 关键规则**(踩坑史): `*.tailscale.com` 必须走代理(controlplane 被墙=次日僵死); 自建 `derp.fshwjw.top` 留直连; `derp-bj` 走 Clash CONNECT 隧道恰好绕开 DPI 干扰——此分工是正解, 勿"顺手统一"。
⚠ 订正(2026-12-09，按 2026-12-22 现状补充): 901 切到 derp.fshwjw.top 之后, **两条自建 DERP 域名都直连**; 另: 单位侧代理(exec-host-01 控制面代理)的白名单当前只放行控制面域名 + **7 个现役拨号主机（对应 8 个 Region）**, 公共 `derpNN.tailscale.com` 一律 403 ⇒ ⇒ 自建中继全挂时单位节点**回落不到公共 DERP**(数据面会断, 见台账 §0.27 §八)。

**Clash 分发链现状**: mini 发布→WebDAV→各机 09:20/21:20 pull。infer-01:9843 dist-serve 是设计冗余但 HOST 硬编码 MBP 地址 → mini 同名实例形同虚设(hosts.toml:708-716, 整改④)。

## 3. 服务层 — 全节点角色表

### 3.1 接入矩阵(30 台)
| 接入方式 | 台数 | 机器 |
|---|---|---|
| tailnet (100.x) | 9 | control-01(mini/hub) · studio-01 · infer-01(MBP) · embp2014(opt) · y7000p(opt) · bot-01 · unit-studio-01 · compute-i9-01 · lab-gw-01(proposed) |
| 纯公网 VPS | 9 | tencent-sv(Reality 主力+跳板+看门狗+v6点) · tencent-sh(DERP 900/901 同机) · tencent-light-01(DERP 906+自监控，bd-bj 既有看门狗外部探针) · bj-aly(DERP 908，旧 901 配置不复用) · bd-bj(DERP **倒备** derp-bj2+跳板冷备+看门狗+906 外部探针) · bwg3(CN2 AI) · bwg4(2T/月 VMess, 住宅IP/AGY 主通道) · hk-vm(Reality) · aly(DERP 907 + Xray) |
| LAN-only | 1 | nas(.180, 不可达≠不存在) |
| via bot-01 跳板 | 11 | bot-02..08 · exec-host-01 · um870 · vm-code-01 · vm-browser-01 (全部 wol_mac 登记) |

### 3.2 v4/v6 能力
- **v6 出站可用**: tencent-sv · hk-vm (exposure.toml vantages 双探测点) · bwg4(2607:8700:5500:6eb5::2/64, 已持久化, 上游 NDP/路由待 KiwiVM 面板启用) · 家里 mini/studio(联通 /64)
- **无 v6**: light(errno 113) · bj-aly · 实验网全体(随身 WiFi 不下发)
- **v6 入站**: 路由器默认全拒绝("只出不进", ADR-0004); 唯一暴露事件 infer-01:3425(pf 挡板已备, RUNBOOK #5)
- **运营商黑洞**: 单位电信 v6→HE 段黑洞(MBP 无法直连 bwg2 v6, 须 ProxyJump mini 经家宽绕)

### 3.3 外部心跳看门狗 ×2，DERP 906 探针复用 bd-bj 既有调度
tencent-sv(西) + bd-bj(京) → ntfy POST 推送 mini hub 心跳。bd-bj 已将独立探针接入既有 `*/5` 看门狗，每 5 分钟从独立公网故障域校验 tencent-light-01 的 HTTPS、证书指纹和 STUN；不新增第二套 cron。Region 907 与 908 本轮均通过本机和两个独立公网观测点的 HTTPS、证书指纹与 STUN 验收，持续观察计划由全 Region 观察器统一承接。

### 3.4 全 Region 观察器（仓内已验收，尚未部署）
`tools/derp_multi_external_watchdog.py` 从 `config/derp_map.toml` 派生八个现役 Region，逐个检查 HTTPS、证书校验和 STUN，并按 Region 保存状态；推送失败不会丢弃观测，恢复通知会保留待重试状态。它只读配置和网络端点，不改 ACL、不切换 Region、不启动或停止 derper。

2026-12-22 本机使用 Python 3.13 的逐点串行 `--dry-run --json` 实测为 **8/8 Region HTTPS + STUN 通过**，失败列表为空；907 与 908 的证书指纹分别在三个独立观测点一致。故障域审计同时确认 `unjudgeable=[]`，但保留 `REVIEW_REQUIRED`，因为 900/901 共用 `tencent-sh`，900/901/905/906 共享 Tencent Cloud，900/901/906 共享 AS45090。907 与 908 使用 Alibaba Cloud AS45102，和现有 Tencent 族分离，但两者仍共享云厂商和 ASN。ASN 读数不能替代物理宿主级隔离证明。全 Region 观察器仍只完成仓内代码和现场 dry-run，尚未写入任何 VPS 的 systemd/cron，也未替换现有 bd-bj 看门狗。部署需要单独的运行窗口和回退点，避免形成两套并行告警链。

现有 `tools/watchdog.sh` 已提供兼容接入口，但 `DERP_MULTI_ENABLE` 默认是 `0`。只有部署方明确提供观察器副本、DERP SSOT 和推送地址并显式启用时才会执行。多 Region 观察失败只记录，不阻断既有心跳和 906 探针。

## 4. 支撑层 — DNS/域名/证书/监控

**DNS 防污染架构**(2026-11-09 修复后):
- 通用 nameserver: 仅国外 DoH ×2(1.1.1.1 纯IP / dns.google) 且带 `#智能路由` detour —— DNS 可用性与代理耦合, 属**一致性降级**(代理挂→国外域本来也访问不了)
- nameserver-policy: `+.cn`/`geosite:cn`/apple/icloud → 223.5.5.5; github.com → detour DoH
- bootstrap(default-nameserver 223/114) 解析 dns.google 实测正常(8.8.8.8/8.8.4.4), 1.1.1.1 纯 IP 不依赖 bootstrap → 双路独立
- 防线: build.py `lint_dns_structure` 门禁(无 detour/混国内 DNS 拒构建) + `dns_poison.sh` 哨兵(5min, 特征段/解析空→告警) + RUNBOOK #6

**域名与证书**:
| 项 | 值 | 到期/哨兵 |
|---|---|---|
| derp.fshwjw.top | DERP **现役**: 900 与 901 同机(tencent-sh 43.142.115.242 :8443+STUN) | 证书 `notAfter=2027-02-21`（2026-12-21 TLS 实测） |
| derp-bj2.fshwjw.top | DERP **倒备**(bd-bj 120.48.23.127) | 续期责任在 bd-bj，日期以现场探针为准 |
| aly.cer | aly 历史节点 | 已停用，不参与现役 DERP |
| fshwjw.top 注册 | 2033-12-28（2026-11-09 whois 实查） | 域名级单点, 见 §6 ① |
| CF dns_cf key | 同一把 4 副本(sv/sh/aly/light) | 泄露=全域 DNS 失守 |

**监控告警链**(探针→告警映射, 详表见 §6 推演"告警"列):
collect 5min(reach/egress/v6_egress/derp_tcp×2/dns_poison/f2b/sshbrute/pwauth) + v6_exposure 每时(双 vantages 12 端口) + drift_check 每时(tailnet 对账+月重置哨兵) + heartbeats 7 项 + 外部心跳看门狗 ×2 + bd-bj 既有看门狗中的 DERP 906 独立探针 + daily_report 日报(到期/可用率)。

## 5. 关键路径(实测时延基线, 2026-11-09 单位网视角)

| 路径 | 现状 | 实测 |
|---|---|---|
| MBP→mini | **derp(fshwjw.top) 中继**(跨运营商打洞失败) | WebDAV 62ms |
| MBP→unit-mac-04 | **derp(bjc=901) 中继**,非直连 | ⚠ 订正(12-09): 901 已改指 derp.fshwjw.top ⇒ 出口从 0.078 提到 **0.452 MB/s**(4.5×); 旧的 0.078 是撞 bd-bj 0.8 Mbps 上限的值(12-05 实测)。另：2026-12-22 doc-backup（svc:doc-backup）已从 fleet-svc-b 迁至 unit-ops-01（systemd tunnel+serve，VIP 200），不再依赖 unit-mac-04 tunnel。 |
| MBP→国际(智能路由) | 腾讯硅谷 Reality | 1464ms(单位出口拥堵); 家宽对照仅单点 894ms |
| MBP→AI 服务 | 池-搬瓦工-AI→bwg3/bwg4 CN2 GIA; Google/AGY 10 规则直指 池-搬瓦工4 | 1627-1813ms(bwg3 基线); bwg4 实测链 搬瓦工4-VMess-直连→池-搬瓦工4 |
| MBP→bwg4 | 公网直连 67.216.223.199:22(固定观察者); 443 Xray VMess | `collect.py --only bwg4` up=1 down=0; AGY API HTTP 200 |
| MBP→10.x 业务段 | en11→192.168.17.254→10.216→10.117 | 5ms(服务顺序修正后) |

## 6. 故障场景推演 — 爆炸半径矩阵

| # | 组件挂掉 | 受损面(半径) | 兜底 | 探测 |
|---|---|---|---|---|
| 1 | ⚠ 订正(12-09): **现役中继 derp.fshwjw.top(900 与 901 同机)** 挂 | **跨网 TS 数据面断**(单位侧代理只放行自建 DERP ⇒ 回落不到公共 DERP, 见台账 §0.27 §八) | bd-bj 倒备(8443 实测 OPEN)—— 改指它是分钟级控制台动作; 纯 LAN(.77 段)不受影响 | derp_sh_fail ✓ / derp_tls(tencent-sh/derp-tls)✓ |
| 2 | 倒备中继 bd-bj 挂 | 在役中继仍在 ⇒ 不影响流量; 只是**失去 failover 备选** | 恢复 bd-bj 的 derper; 期间勿再动 901 指向 | derp_bj_fail ✓ |
| 3 | **fshwjw.top 域名失守/CF 封** | **在役+倒备 DERP 同死(同域!)** + acme 续期死 + aly 中转域名死 | 无 —— §7 红① | derp fail 间接暴露 |
| 4 | **mini 宕机** | hub 采集+WebDAV 分发+bwg2 ProxyJump+心跳源 四合一全死; fleet 整体失明 | 外部心跳看门狗 ×2 会叫；906 探针已随 bd-bj 既有看门狗运行；**无热备** | watchdog ✓ |
| 5 | tencent-sv | 代理主力+bwg2 跳板+看门狗 1/3+v6 探测点 1/2 **一身四职** | URLTest 自动切节点; v6 点剩 hk | reach/delay ✓ |
| 6 | 智能路由全灭(出口封锁升级) | DNS detour 同灭→国外域解析+访问全死; cn 域不受影响 | 223 兜底 cn; **一致性降级**属预期 | dns_poison_fail ✓ |
| 7 | 随身 WiFi 挂 | 实验网 11 台全断(bot-02..08/um870/vm-*) | **无**(lab-gw-01 proposed 未部署) | reach ✓(但出口质量无监控) |
| 8 | 服务顺序再错(en10 抢默认路由) | 10.x 业务段死路(11-09 案复发) | **无探针, 靠人肉发现** | ✗ §7 黄⑧ |
| 9 | DNS 再污染 | 敏感域假 IP(google→Twitter IP 案) | lint 门禁防配置回退+哨兵 5min | dns_poison_fail ✓ |
| 10 | KiwiVM 月重置(2号; bwg4 待补) | bwg3/bwg4 HostKey 全变→ssh 拒连 | 重种 known_hosts SOP | drift_check 重置哨兵 ✓ |
| 11 | ~~light 退役~~ | ✅ 2026-12-03 撤收证据保留；✅ 2026-12-21 重装后重新纳管为 DERP 906，三项外部验收通过 | inventory / derp_map / 控制面回读 ✓ | calendar ✓ |
| 12 | tailnet key 泄露 | 9 节点全暴露(ssh/端口面) | ACL 收紧; SECURITY 面 | — |

## 7. 单点与整改清单

### 红(单点且无兜底)
| # | 风险 | 触发场景 | 整改动作(建议, 待用户决策) | 量 |
|---|---|---|---|---|
| ① | **fshwjw.top 仍是 900/901 与 bd-bj 倒备的共同域名单点**(注册到 2033-12-28) | 域名过期/CF 封禁/CF 账号风控 | a) 保持 expiry 哨兵; b) 评估备用域名或 IP 形态; c) 让证书和代理白名单进入同一门禁 | 小-中 |
| ①' | **供应商集中度仍存在**：900/901/905/906 属 Tencent Cloud，900/901/906 共享 AS45090；900/901 还共用 tencent-sh | 腾讯云或其区域网络故障会同时影响 4 个 Region；AS45090 区域性故障会同时影响 3 个 Region；这不等于物理宿主同时故障 | a) bd-bj 保持 derper 存活并保留换指合同; b) 将倒备改用独立域名; c) 后续新增 Region 优先选择不同云厂商和 ASN | 中 |
| ② | **mini 四合一单点**(hub/分发/ProxyJump/心跳) | mini 宕机→fleet 全盲+bwg2 断 | a) bd-bj 冷备升热备(部署 collect 只读副职, 心跳双推已具备); b) ProxyJump 备份路(直连 v6 家宽, 单位黑洞时不可用, 评估 sv 跳板当二跳) | 中 |
| ③ | **随身 WiFi=实验网 11 台单出口**(★2026-11-09 审核实锤: .1 网关活着且 egress 通——bot-01/02 全员实走 .1, "状态未知"销案; 仍无监控) | 断电/欠费/故障→lab 全断且无出口质量数据 | a) bot-01 出口拨测告警(✅11-09 已落 alert_hosts); b) lab-gw-01 已降级为扩容触发(ADR-0006) | 部分落地 |

### 黄(有告警或影响面小)
| # | 风险 | 动作 | 量 |
|---|---|---|---|
| ④ | dist-serve 9843 HOST 硬编码→分发冗余虚设 | 改读 hosts.toml 或删掉伪冗余 | 小 |
| ⑤ | tencent-sv 一身四职 | 节点池已有冗余; 跳板备份路已通; 接受(记录在案) | 0 |
| ⑥ | Tenda 交换机端口 2550 接收错误（⚠ 2026-12-04 订正：设备已确认是 `192.168.77.201` / **TEG2208D 8 口**网管交换机，原记“.102 / 7 口”均已过期；端口级错误计数需登入复核 —— 未登录，不臆测端口状态） | 下次巡检换口/换线；一次性勘察→周期 snmp 可选 | 小 |
| ⑦ | 到期声明与现场证书可能漂移 | 由 `config/expiry.toml`、TLS 探针和入口自检共同校验 | 小 |
| ⑧ | en11 服务顺序无探针 | dns_poison 同款思路: 探针加 10.x 可达性检查(仅单位网 MBP 有意义, 探针需甄别机器) | 小 |
| ⑨ | v6 探测点仅 2 台(sv/hk) | 接受(探测点够用; lab 无 v6 天然豁免) | 0 |
| ⑩ | ClashConfig fleet.yaml 跨仓双源(dotfiles vs hosts.toml 引用) | 迁移合并入 hosts.toml(hosts.toml:282 已有此计划) | 中 |

### 已具备的纵深(防复发三件套模式)
DNS 面: lint 门禁(改配置拦) + 哨兵(漏了 5min 告警) + RUNBOOK 卡(排查带路) —— 此模式可复制到其他面。

---
*本文由 2026-11-09 网络体系梳理产出; 运行态实测标注当日时间戳; 后续拓扑变更须同步更新 §1 图与 §3 矩阵。*
