# 网络体系架构（全景 + 依赖推演）

> 2026-11-09 首版 · 覆盖全部 30 台机器的网络面架构文档。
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
│                                 ├ Tenda 管理交换机 .102 (7口2550错误)     │
│  单位(电信) 续:                  ├ studio-01 .103 / unit-studio-01 .112  │
│  ├ MBP en0 .100 + en10 .2 (77段)├ compute-i9-01 .109                     │
│  ├ MBP en11 192.168.17.248(/16) ══ 10.0.0.0/8 业务段唯一入口 (11-09案)   │
│  └ lab-gw-01 拟 .30 (proposed)                                              │
│  云 VPS ×10 (公网 v4, 见 §3)     移动: iPhone / MBP 双栖(家=联通/单位=电信)│
└──────────────────────────────────────────────────────────────────────────┘
        │三条并行传输通道(分工见 §2)
┌─ 传输层 ────────────────────────────────────────────────────────────────┐
│ ① Tailscale tailnet: 9+1 节点(CGNAT 100.64/10) ── DERP 三节点中继:       │
│    900 derp(tencent-sh) / 901 derp-bj(bj-aly) / 903 derp-light(light)   │
│    ★实测(11-09): MBP→mini 走 901 bjc 中继非 P2P —— DERP 是活跃路径       │
│ ② Clash 代理: SSOT(dotfiles 仓) → mini build → WebDAV :8090 → 各机 pull │
│    DNS 防污染: 6053 双国外DoH(#智能路由 detour) + policy cn/apple→223    │
│ ③ 直连 ssh: bwg2 v6 主路(2607:...) + MBP 经 ProxyJump mini + sv 跳板备份 │
└──────────────────────────────────────────────────────────────────────────┘
        │
┌─ 服务层 ────────────────────────────────────────────────────────────────┐
│ 代理节点池: tencent-sv Reality(主力) / bwg3 CN2 GIA(AI/住宅) /           │
│   bwg2(v6+relay 备份) / hk-vm Reality / aly(optional) / parked ×5        │
│ DERP 中继 ×3 · 外部看门狗 ×3(sv/light/bd-bj; light 12月退役→2)           │
└──────────────────────────────────────────────────────────────────────────┘
        │
┌─ 支撑层 ────────────────────────────────────────────────────────────────┐
│ 域名 fshwjw.top(CF) + LE 证书 ×4(acme 自动续) · DNS 6053 ·               │
│ 监控告警链: collect 5min → state.json → hawkui/swiftbar/ntfy + 探针群    │
└──────────────────────────────────────────────────────────────────────────┘
```

## 2. 传输层 — 三通道分工（"多通道抢答"家族病的解法）

> 家族病: 通道越多, 不设优先级/分工, 就越容易"最快者赢"而非"正确者赢"。
> 三案例同族: DNS 污染(DoH 抢答)、单位内网失联(默认路由被 en10 抢)、bwg2 QoS(v4 抢主路)。修法都是定分工, 不是加通道。

| 通道 | 职责 | 出口/依赖 | 不负责 |
|---|---|---|---|
| Tailscale | 跨域互联平面(9+1 节点): hub 采集、WebDAV、跨网 ssh、TS 服务 | DERP 三节点(全挂 fshwjw.top 域, 见 §6 风险①); 办公室封 UDP→全靠 TCP 中继 | 公网翻墙(明确不用 TS 出国) |
| Clash | 对外代理(20 节点/11 组) + 本地 DNS(6053 防污染) | SSOT 在 dotfiles 仓 → mini build → WebDAV 8090 分发; 智能路由 URLTest 自动择优 | 内网/tailnet 流量(NO_PROXY 放行 *.ts.net) |
| 直连 ssh | VPS 运维通道: bwg2=v6 主路(v4 全墙) + ProxyJump mini(单位 v6 黑洞) + tencent-sv 跳板(家宽被墙时) | bwg2 v6 2607:8700:5501:b294::2; KiwiVM 每月 23 重置(drift_check 哨兵) | — |

**NO_PROXY 关键规则**(踩坑史): `*.tailscale.com` 必须走代理(controlplane 被墙=次日僵死); 自建 `derp.fshwjw.top` 留直连; `derp-bj` 走 Clash CONNECT 隧道恰好绕开 DPI 干扰——此分工是正解, 勿"顺手统一"。

**Clash 分发链现状**: mini 发布→WebDAV→各机 09:20/21:20 pull。infer-01:9843 dist-serve 是设计冗余但 HOST 硬编码 MBP 地址 → mini 同名实例形同虚设(hosts.toml:708-716, 整改④)。

## 3. 服务层 — 全节点角色表

### 3.1 接入矩阵(30 台)
| 接入方式 | 台数 | 机器 |
|---|---|---|
| tailnet (100.x) | 9+1 | control-01(mini/hub) · studio-01 · infer-01(MBP) · embp2014(opt) · y7000p(opt) · muse(unreg, 无 SSH) · bot-01 · unit-studio-01 · compute-i9-01 · lab-gw-01(proposed) |
| 纯公网 VPS | 9 | tencent-sv(Reality 主力+跳板+看门狗+v6点) · tencent-sh(DERP 900) · bj-aly(DERP 901) · tencent-light-01(DERP 903+看门狗, 12-15 到期) · bd-bj(跳板冷备+看门狗) · bwg2(v6 主路) · bwg3(CN2 AI) · hk-vm(Reality) · aly(opt) |
| LAN-only | 1 | nas(.180, 不可达≠不存在) |
| via bot-01 跳板 | 11 | bot-02..08 · exec-host-01 · um870 · vm-code-01 · vm-browser-01 (全部 wol_mac 登记) |

### 3.2 v4/v6 能力
- **v6 出站可用**: tencent-sv · hk-vm (exposure.toml vantages 双探测点) · bwg2(v6=主路, v4 全墙) · 家里 mini/studio(联通 /64)
- **无 v6**: light(errno 113) · bj-aly · 实验网全体(随身 WiFi 不下发)
- **v6 入站**: 路由器默认全拒绝("只出不进", ADR-0004); 唯一暴露事件 infer-01:3425(pf 挡板已备, RUNBOOK #5)
- **运营商黑洞**: 单位电信 v6→HE 段黑洞(MBP 无法直连 bwg2 v6, 须 ProxyJump mini 经家宽绕)

### 3.3 外部看门狗 ×3(盯 mini hub 心跳, 互为冗余)
tencent-sv(西) + tencent-light-01(沪, 12月退役) + bd-bj(京, 11-09 上岗) → ntfy POST 推送(ntfy 对部分出口禁 GET, 已改 POST)。

## 4. 支撑层 — DNS/域名/证书/监控

**DNS 防污染架构**(2026-11-09 修复后):
- 通用 nameserver: 仅国外 DoH ×2(1.1.1.1 纯IP / dns.google) 且带 `#智能路由` detour —— DNS 可用性与代理耦合, 属**一致性降级**(代理挂→国外域本来也访问不了)
- nameserver-policy: `+.cn`/`geosite:cn`/apple/icloud → 223.5.5.5; github.com → detour DoH
- bootstrap(default-nameserver 223/114) 解析 dns.google 实测正常(8.8.8.8/8.8.4.4), 1.1.1.1 纯 IP 不依赖 bootstrap → 双路独立
- 防线: build.py `lint_dns_structure` 门禁(无 detour/混国内 DNS 拒构建) + `dns_poison.sh` 哨兵(5min, 特征段/解析空→告警) + RUNBOOK #6

**域名与证书**:
| 项 | 值 | 到期/哨兵 |
|---|---|---|
| derp.fshwjw.top | DERP 900(tencent-sh :8443+STUN) | LE 12-22, <14天哨兵 |
| derp-bj.fshwjw.top | DERP 901(bj-aly) | LE 12-23 |
| derp-light.fshwjw.top | DERP 903(light) | LE 2027-01-05; 宿主 12-15 到期(撤收清单 hosts.toml:484) |
| aly.cer | aly 节点 | LE 12-20 |
| fshwjw.top 注册 | **UNKNOWN(W0 待补)** | 域名级单点, 见 §6 ① |
| CF dns_cf key | 同一把 4 副本(sv/sh/aly/light) | 泄露=全域 DNS 失守 |

**监控告警链**(探针→告警映射, 详表见 §6 推演"告警"列):
collect 5min(reach/egress/v6_egress/derp_tcp×3/dns_poison/f2b/sshbrute/pwauth) + v6_exposure 每时(双 vantages 12 端口) + drift_check 每时(tailnet 对账+月重置哨兵) + heartbeats 7 项 + 外部看门狗 ×3 + daily_report 日报(到期/可用率)。

## 5. 关键路径(实测时延基线, 2026-11-09 单位网视角)

| 路径 | 现状 | 实测 |
|---|---|---|
| MBP→mini | **derp-bj 中继**(跨运营商打洞失败) | WebDAV 62ms |
| MBP→国际(智能路由) | 腾讯硅谷 Reality | 1464ms(单位出口拥堵); 家宽对照仅单点 894ms |
| MBP→AI 服务 | 池-搬瓦工-AI→bwg3 CN2 GIA | 1627-1813ms |
| MBP→bwg2 | v6 经 ProxyJump mini(单位电信 v6 黑洞) | probe 2367ms |
| MBP→10.x 业务段 | en11→192.168.17.254→10.216→10.117 | 5ms(服务顺序修正后) |

## 6. 故障场景推演 — 爆炸半径矩阵

| # | 组件挂掉 | 受损面(半径) | 兜底 | 探测 |
|---|---|---|---|---|
| 1 | derp-bj(901) | **MBP→mini 活跃中继断**; 南北中继降级 | TS 自动切 derp-light(14.6ms)/derp(900) | derp_bj_fail ✓ |
| 2 | DERP 三节点同挂 | 跨网 TS 全断(MBP↔mini/单位↔家); 同网段不受影响 | 同单位 LAN 直连(.77 段); 无跨域兜底 | derp_*_fail ✓ |
| 3 | **fshwjw.top 域名失守/CF 封** | **三 DERP 同死(全挂同域!)** + acme 续期死 + aly 中转域名死 | 无 —— §7 红① | derp fail 间接暴露 |
| 4 | **mini 宕机** | hub 采集+WebDAV 分发+bwg2 ProxyJump+心跳源 四合一全死; fleet 整体失明 | 外部看门狗 ×3 会叫; **无热备** | watchdog ✓ |
| 5 | tencent-sv | 代理主力+bwg2 跳板+看门狗 1/3+v6 探测点 1/2 **一身四职** | URLTest 自动切节点; v6 点剩 hk | reach/delay ✓ |
| 6 | 智能路由全灭(出口封锁升级) | DNS detour 同灭→国外域解析+访问全死; cn 域不受影响 | 223 兜底 cn; **一致性降级**属预期 | dns_poison_fail ✓ |
| 7 | 随身 WiFi 挂 | 实验网 11 台全断(bot-02..08/um870/vm-*) | **无**(lab-gw-01 proposed 未部署) | reach ✓(但出口质量无监控) |
| 8 | 服务顺序再错(en10 抢默认路由) | 10.x 业务段死路(11-09 案复发) | **无探针, 靠人肉发现** | ✗ §7 黄⑧ |
| 9 | DNS 再污染 | 敏感域假 IP(google→Twitter IP 案) | lint 门禁防配置回退+哨兵 5min | dns_poison_fail ✓ |
| 10 | KiwiVM 月重置(23/2号) | bwg2/bwg3 HostKey 全变→ssh 拒连 | 重种 known_hosts SOP | drift_check 重置哨兵 ✓ |
| 11 | light 退役(12-15) | DERP 903+看门狗 2/3+v6 点(已摘) | 撤收清单已备(hosts.toml:484) | calendar ✓ |
| 12 | tailnet key 泄露 | 9 节点全暴露(ssh/端口面) | ACL 收紧; SECURITY 面 | — |

## 7. 单点与整改清单

### 红(单点且无兜底)
| # | 风险 | 触发场景 | 整改动作(建议, 待用户决策) | 量 |
|---|---|---|---|---|
| ① | **fshwjw.top 域=DERP 全家单点**(三节点同域, 注册到期 UNKNOWN) | 域名过期/CF 封禁/CF 账号风控 | a) 查清注册到期补 expiry.toml; b) DERP 客户端可直连 IP+自签?(受限于 TS 客户端认域名, 评估 derp-light 用第二域名的成本); c) 至少: expiry 哨兵覆盖域名注册 | 小-中 |
| ② | **mini 四合一单点**(hub/分发/ProxyJump/心跳) | mini 宕机→fleet 全盲+bwg2 断 | a) bd-bj 冷备升热备(部署 collect 只读副职, 心跳双推已具备); b) ProxyJump 备份路(直连 v6 家宽, 单位黑洞时不可用, 评估 sv 跳板当二跳) | 中 |
| ③ | **随身 WiFi=实验网 11 台单出口**(★2026-11-09 审核实锤: .1 网关活着且 egress 通——bot-01/02 全员实走 .1, "状态未知"销案; 仍无监控) | 断电/欠费/故障→lab 全断且无出口质量数据 | a) bot-01 出口拨测告警(✅11-09 已落 alert_hosts); b) lab-gw-01 已降级为扩容触发(ADR-0006) | 部分落地 |

### 黄(有告警或影响面小)
| # | 风险 | 动作 | 量 |
|---|---|---|---|
| ④ | dist-serve 9843 HOST 硬编码→分发冗余虚设 | 改读 hosts.toml 或删掉伪冗余 | 小 |
| ⑤ | tencent-sv 一身四职 | 节点池已有冗余; 跳板备份路已通; 接受(记录在案) | 0 |
| ⑥ | Tenda 交换机 7 口 2550 接收错误 | 下次巡检换口/换线; 一次性勘察→周期 snmp 可选 | 小 |
| ⑦ | 到期 UNKNOWN ×3(域名注册/sv/sh 实例) | 补 expiry.toml(与红①a 合并) | 小 |
| ⑧ | en11 服务顺序无探针 | dns_poison 同款思路: 探针加 10.x 可达性检查(仅单位网 MBP 有意义, 探针需甄别机器) | 小 |
| ⑨ | v6 探测点仅 2 台(sv/hk) | 接受(探测点够用; lab 无 v6 天然豁免) | 0 |
| ⑩ | ClashConfig fleet.yaml 跨仓双源(dotfiles vs hosts.toml 引用) | 迁移合并入 hosts.toml(hosts.toml:282 已有此计划) | 中 |

### 已具备的纵深(防复发三件套模式)
DNS 面: lint 门禁(改配置拦) + 哨兵(漏了 5min 告警) + RUNBOOK 卡(排查带路) —— 此模式可复制到其他面。

---
*本文由 2026-11-09 网络体系梳理产出; 运行态实测标注当日时间戳; 后续拓扑变更须同步更新 §1 图与 §3 矩阵。*
