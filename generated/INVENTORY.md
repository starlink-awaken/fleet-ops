# 机器清单（自动生成）

> 由 `tools/inventory_gen.py` 从 `inventory/hosts.toml` 生成 —— **请勿手改**。
> 要改机器请改清单再 `make gen`；本文件是清单的**可读投影**，不是第二个事实源。

共 **34** 台。

| id | 别名 | 域 | 角色 | 层级 | 系统 | 状态 | 可达方式 | 地址 | SSH |
|---|---|---|---|---|---|---|---|---|---|
| `control-01` | mini, mini-ts, mac-mini-brew, Mac-mini, macmini, mini-home, mini-home-01 | 家庭 | hub | T0 | macos | 在役 | tailnet 直连 | 100.64.110.118 | `xiamingxing@mini-ts` |
| `embp2014` | embp2014-ts, macbook-pro-2, mbp-backup | 家庭 | workstation | T2 | macos | 可选/可离线 | tailnet 直连 | 100.65.44.118 | `xiamingxing@embp2014-ts` |
| `nas` | — | 家庭 | nas | T2 | unknown | 在役 | 同网段直连 | 192.168.31.180 | `?@nas` |
| `y7000p` | xia-y7000p, win-y7000p, win-y7000p-01 | 家庭 | compute | T2 | windows | 可选/可离线 | tailnet 直连 | 100.64.43.36 | `xia@y7000p` |
| `285h-01` | 285H-01 | 单位/实验 | hypervisor | T1 | linux | 设计中 | 同网段直连 | 192.168.77.33 | `?@285h-01` |
| `285h-02` | 285H-02 | 单位/实验 | compute | T1 | linux | 设计中 | 同网段直连 | 192.168.77.34 | `?@285h-02` |
| `285h-03` | 285H-03 | 单位/实验 | hypervisor | T1 | linux | 设计中 | 同网段直连 | 192.168.77.35 | `?@285h-03` |
| `bot-01` | — | 单位/实验 | worker | T2 | linux | 在役 | tailnet 直连 + 同网段直连(bot-01-lan) | 100.99.63.14 | `root@bot-01` |
| `bot-02` | — | 单位/实验 | worker | T2 | linux | 在役 | 经跳板 | 192.168.77.22 (经 bot-01) | `root@bot-02` |
| `bot-03` | — | 单位/实验 | worker | T2 | linux | 在役 | 经跳板 | 192.168.77.23 (经 bot-01) | `root@bot-03` |
| `bot-04` | — | 单位/实验 | worker | T2 | linux | 在役 | 经跳板 | 192.168.77.24 (经 bot-01) | `root@bot-04` |
| `bot-05` | — | 单位/实验 | worker | T2 | linux | 在役 | 经跳板 | 192.168.77.25 (经 bot-01) | `root@bot-05` |
| `bot-06` | — | 单位/实验 | backup | T0 | linux | 在役 | 经跳板 | 192.168.77.26 (经 bot-01) | `root@bot-06` |
| `bot-07` | — | 单位/实验 | backup | T0 | linux | 在役 | 经跳板 | 192.168.77.27 (经 bot-01) | `root@bot-07` |
| `bot-08` | — | 单位/实验 | backup | T0 | linux | 在役 | 经跳板 | 192.168.77.28 (经 bot-01) | `root@bot-08` |
| `compute-i9-01` | compute-i9, compute-i9-ts | 单位/实验 | compute | T2 | linux | 在役 | tailnet 直连 + 同网段直连(compute-i9-lan) | 100.99.19.109 | `root@compute-i9` |
| `exec-host-01` | um870 | 单位/实验 | hypervisor | T0 | linux | 在役 | 经跳板 + 同网段直连(um870-lan) | 192.168.77.10 (经 bot-01) | `root@um870` |
| `infra-ops-01` | 235h, infra-ops | 单位/实验 | infra-ops | T1 | linux | 在役 | 经跳板 + 同网段直连(infra-ops-lan) | 192.168.77.31 (经 bot-01) | `ops@infra-ops-01` |
| `lab-gw-01` | — | 单位/实验 | lab-gw | T0 | linux | 设计中 | 同网段直连 | 192.168.77.30 | `?@lab-gw-01` |
| `studio-01` | studio, studio-ts, mac-studio, ai-infer-01, studio-home, studio-home-01 | 单位/实验 | infer | T1 | macos | 在役 | tailnet 直连 + 同网段直连(studio-lan, studio-home-lan) | 100.74.244.58 | `xiamingxing@studio-ts` |
| `unit-studio-01` | unit-studio, unit-studio-01, unit-studio-ts | 单位/实验 | inference | T1 | macos | 在役 | tailnet 直连 + 同网段直连(unit-studio-lan) | 100.124.50.75 | `xiamingxing@unit-studio` |
| `vm-browser-01` | — | 单位/实验 | worker | T2 | linux | 在役 | 经跳板 | 192.168.77.12 (经 bot-01) | `root@vm-browser-01` |
| `vm-code-01` | — | 单位/实验 | worker | T2 | linux | 在役 | 经跳板 | 192.168.77.11 (经 bot-01) | `root@vm-code-01` |
| `infer-01` | mbp, mbp-ts, macbook-pro-brew, mbp-master | 随身 | workstation | T1 | macos | 在役 | tailnet 直连 | 100.68.80.44 | `xiamingxing@mbp-ts` |
| `aly` | — | 云 | vps | T2 | linux | 可选/可离线 | 沿用既有别名 | — | `?@aly` |
| `bd-bj` | — | 云 | vps | T2 | linux | 在役 | 沿用既有别名 | — | `?@bd-bj` |
| `bj-aly` | — | 云 | vps | T2 | linux | 在役 | 沿用既有别名 | — | `?@bj-aly` |
| `bwg2` | — | 云 | vps | T2 | linux | 在役 | 沿用既有别名 | 74.211.101.240 | `?@bwg2` |
| `bwg3` | — | 云 | vps | T2 | linux | 在役 | 沿用既有别名 | — | `?@bwg3` |
| `hk-vm` | — | 云 | vps | T2 | linux | 在役 | 沿用既有别名 | — | `?@hk-vm` |
| `muse` | — | 云 | bot | T2 | unknown | 未纳管 | tailnet 直连（待核） | 100.90.203.0（待核） | `?@muse` |
| `tencent-light-01` | tencent-light | 云 | vps | T2 | linux | 在役 | 同网段直连 | 82.156.154.76 | `root@tencent-light-01` |
| `tencent-sh` | — | 云 | vps | T2 | linux | 在役 | 沿用既有别名 | — | `?@tencent-sh` |
| `tencent-sv` | — | 云 | vps | T2 | linux | 在役 | 沿用既有别名 | — | `?@tencent-sv` |

## 按域 × 状态

| 域 | 状态 | 台数 |
|---|---|---|
| 家庭 | 在役 | 2 |
| 家庭 | 可选/可离线 | 2 |
| 单位/实验 | 在役 | 15 |
| 单位/实验 | 设计中 | 4 |
| 随身 | 在役 | 1 |
| 云 | 在役 | 8 |
| 云 | 可选/可离线 | 1 |
| 云 | 未纳管 | 1 |

## 每台机器的备注（含命名陷阱）

- **`control-01`** —— 事实上的运维中枢;控制面所在。2026-11-04 体检: Data卷75%不紧张, 内存free 37%健康, swap 96%系陈年堆积(重启即清, 非救火); 外部看门狗已上膛(tencent-sv, ntfy.sh)。数据无备份(P1短板)。2026-11-08 实测 en0 = 192.168.31.237(家庭 LAN)⇒ 补登 lan_ip(此前本机没有任何 LAN 地址登记 ⇒ 同网段入口无处登记)。2026-11-11 硬件换代为 Mac mini M6/16G(角色转工作站), DHCP 租约变更 ⇒ en0 实测 192.168.31.184(lan_ip 同步)。
- **`nas`** —— 小米 NAS(minasc74188), 家庭 LAN 192.168.31.180。2026-10-22 盘点曾 HTTP_VERIFIED(web 管理面在听)。⚠ 2026-11-08 从同 LAN 的 mini 实测: 80/443/5000/445/22 全部 closed + ping 100% 丢包 ⇒ 【不可达 ≠ 不存在】(疑关机/离线), 待实物确认。SSH 未开放(端口 22 实测 closed)⇒ 不登记 ssh_alias; OS 未能核实 ⇒ os=unknown。
- **`studio-01`** —— M5 Max / 64GB;oMLX、LM Studio、magpie;WorkAgent 托管。需 Remote Login 才能被 ssh。2026-11-07 用户确认: 物理位置已迁至单位实验网;Tailnet 历史名称 studio-home-01 保留,此位置登记不代表服务验收。⚠⚠⚥ 2026-11-07 21:3x 对账订正: 'studio-02'/'studio-02-lan'/'unit-studio-02'/'unit-studio-02-lan' 这组【历史错名】实测全部指向【本机】(MBP 手写 ssh config 里 = 192.168.77.103), 它们【不是】第二台 studio —— 单位那台是 unit-studio-01(100.124.50.75 / 192.168.77.112)。保留登记是为了不打断既有脚本, 但别被名字骗了。2026-11-07 22:1x 曾测 TS 超时(疑搬网过渡态); 2026-11-08 复测结案: TS 已自愈 —— MBP tailscale ping 走 LAN 直连 192.168.77.103:41641 仅 3ms, ssh 双向实测通(MBP 同网 + mini 跨网), 3 连稳定。教训: TS 排障用 tailscale ping(TS 层), 系统 ICMP ping 不触发 disco 打洞易误判; 换网后 tailscaled 需时间收敛。LAN 快路(studio-lan .103)保留作单位网内加速项。2026-11-08 复核(mini 侧实测): ping 100.74.244.58 = 100% 丢包(Tailscale 端点不回 ICMP, 常态, ≠ 服务不可达)⇒ nc -z -w 5 100.74.244.58 22 = tcp22 open ⇒ ssh studio 'echo SSH_OK; hostname' = SSH_OK / studio-01 ⇒ 【读到 = SSH 层可用】; ⚠ 读到 ≠ 生效: 该结论只覆盖 SSH 可登录, 推理服务(oMLX/LM Studio)是否在跑未测。studio-lan 已登记进本清单(lan_alias)⇒ 两机同一别名、同一地址, 不再靠各机手写 ssh config。⚠ 2026-11-08 实测补登: 3437(magpie-bun 插件宿主, 绑 127.0.0.1)在听 ⇒ 已登记为端点; ⚠ 【本机完全没有代理】—— 7890 不在听 ⇒ 不登记代理端点(不猜)。⚠⚠⚥ 2026-11-08 22:30~23:00 T-A20 只读诊断(mini 侧实测, 全程零写动作): 【无 gui/501 域】(实测 launchctl print gui/501 = Domain does not support specified action) ⇒ ⇒ launchctl bootstrap gui/501 走不通; 【无免密 sudo】(lsof 只见本用户 ⇒ 端口面须用 netstat); ⚠ 4 个 LaunchAgent plist 实存但全部未加载(ai.multica.daemon / com.google.GoogleUpdater.wake / com.user.mount-shared-disks / com.yetone.magpie.serve) ⇒ ⇒ launchctl list 里无任何第三方 com.*/ai.* 作业; ⚠⚠⚥ omlx 监管面有两个且互相冲突: (1) cron 哨兵 ~/.local/bin/ensure-studio-services.sh(* * * * *, 靠 lsof -nP -iTCP:8000 -sTCP:LISTEN 判活) ⇒ 它是唯一把 omlx 拉起来过的那个(2026-11-08 20:24:01); (2) root 级 /Library/LaunchDaemons/com.local.work-agent.studio-omlx.plist(plist mtime = Nov 8 20:23, KeepAlive{SuccessfulExit=false} + ThrottleInterval=30) ⇒ ⇒ 永远抢不到那个端口 ⇒ ⇒ launchctl 实测 runs=277 / last exit code=3 ⇒ ⇒ 每 30 秒一次 EADDRINUSE ⇒ ⇒ ~/Library/Logs/WorkAgent/mlx.error.log 已 3.98 MB 且仍在涨(无轮转); ⚠⚠⚥ 触发源 = 2026-11-07 06:09 关机 + 07:02 重启(last + kern.boottime + 日志时间戳三者吻合) ⇒ ⇒ omlx 随关机而死 ⇒ ⇒ 重启后 37 小时(到 11-08 20:24)一次都没起来 ⇒ ⇒ 【自愈能力未经实证】(此前写的 自愈已实证 已由 T-A20 证伪); ⚠ 2026-11-08 订正: 'studio-02' / 'studio-02-lan' / 'unit-studio-02' / 'unit-studio-02-lan' 这组【历史错名】已从 aliases 移除 —— 它们实测全部指向本机, 留着只会骗人(2026-11-07 保留它是为了不打断既有脚本, 现在那批脚本已改从本清单派生); 单位那台是 unit-studio-01(100.124.50.75 / 192.168.77.112)。⚠⚠⚥ 2026-11-10 06:2x~06:3x 实测订正(监管面, 批次 3 段): ① 【两个监管者抢同一个端口】那个风暴【已经停了】—— mlx.error.log 里 Errno 48 共 2066 条, 窗口 11-08 20:24:05 → 11-09 13:53:40, 结束点正是 root 那个 daemon plist 于 11-09 13:53 被改写(--host 由 0.0.0.0 收窄成 100.74.244.58)后独占端口那一刻 ⇒ 现在 daemon runs=1 / never exited / PID 14116 ⇒ 风暴是【自愈】的, 不是被本轮停掉的。② P-5 已裁决(用户 2026-11-10): 留 system LaunchDaemon, cron 哨兵【不再起 omlx】—— 零 sudo(只摘掉哨兵对 8000 的管辖, 哨兵退成观测者, 仍管挂载外置阵列+保 Tailscale)⇒ 观测面 ~/Library/Logs/WorkAgent/sentinel.log 每分钟一条(crontab 的 >/dev/null 2>&1 已破)。③ 两条需人工到场(sudo)的遗留: daemon plist 的 HTTP(S)_PROXY=127.0.0.1:7890 而该机【无代理】⇒ omlx 出网走死代理; KeepAlive{SuccessfulExit=false} ⇒ omlx 干净退出(exit 0)不再有人拉起。⚠⚠⚥ 2026-11-10 06:51 同一病根的【另一处】(⚠ 必读): 该机登录 shell 也无条件导出同一组死代理变量(~/.zshenv ⇒ ~/.config/work-agent/env.zsh ⇒ source ~/.config/work-agent/proxy.zsh)⇒ ⇒ 【本机 curl/node/pip/npm/git 默认全走死代理】⇒ ⇒ curl 默认读 100.74.244.58:8000 得 http=000/exit 7(【假·服务挂了】), 加 --noproxy 之后才得 401(带 key 得 200) ⇒ ⇒ 【在该机取 HTTP 读数必须绕过代理】。⚠ 人工修复步骤与回滚命令见 work-agent docs/2026-11-10-STUDIO-01-OMLX-DAEMON-PLIST-RUNBOOK.md。
- **`infer-01`** —— ⚠ 2026-11-08 实测补登 LAN 地址: 本机在单位网有多块地址 —— en0=192.168.77.100(WiFi)、en10=192.168.77.2(AX88179A 有线), 两者同段 192.168.77.0/24。⚠⚠ 2026-11-09 内网失联案补登漏网之鱼: en11=USB 2.5G LAN 192.168.17.248/16 —— 单位业务段 10.x(如 10.117.242.2:8080) 的【唯一正确入口】(绑源实测 en11=200/4ms, en0/en10=000)。案情: dock 三口并发(77段×2 + 17段×1), macOS 服务顺序错时默认路由被 en10 抢走 ⇒ 10.x 流量进死路(ping 全丢); 用户调服务顺序把 en11 提到第一位后恢复(route get 10.117.242.2 → en11)。教训: 多网卡并发 = 多默认路由竞争, 插 dock 后若内网失联先查 networksetup -listnetworkserviceorder 顺序; 与 DNS 污染案同族(多通道并发, 错误通道抢答赢, 修法都是定优先级而非加通道)。此前清单里 infer-01 竟没有 lan_ip ⇒ 同网段入口无处登记。⚠ 另: ClashX Meta 在本机的 7890 曾长期 CLOSED(核心跑空配置), 且它的 Clash 订阅节点全站不通 ⇒ 详见端点台账 infer-01-clash-mixed 的 note。主力笔记本,会休眠/移动;目前兼做实验网的桥(待撤销,见 docs/NETWORK.md)。 2026-11-07 v6_exposure 探实 :3425(magpie) 对公网 v6 开放——magpie 绑定 *: 全接口, MAGPIE_ADDR 变量不生效(绑定键在 app 内部设置, 待界面改 localhost); pf 挡板脚本已备(需 sudo): 追加 block return-rst ... port=3425 到 /etc/pf.anchors/fleet-v6ssh。
- **`embp2014`** —— 2014 款 MBP(家人办公机),常离线。id 待与 machine-anchors 对齐。⚠⚠⚥ 2026-11-07 21:3x 对账订正: MBP 手写 ssh config 里的 'embp2014'(不带 -ts) 指向 192.168.31.195 —— 那是【家庭旧网段】地址, 在单位网里不可达 ⇒ 要连它只能用 embp2014-ts(100.65.44.118); 另 'embp2014-ts mbp-backup' 同指这一台 ⇒ ⚠ 'mbp-backup' 这个名字【也】有误导性(mbp 那台是 infer-01)。
- **`y7000p`** —— 只读算力节点(Windows),不做配置同步。
- **`muse`** —— 用户说明:meta 的一个 bot 机器,尚未使用。2026-10-24 实测:2026-09-28 加入 tailnet,控制面显示在线但从未握手;tailscale ping 超时,22/5900/3389/8080 均不通,OS 字段为空。当前无法从任何机器登录;要启用需在该机上开启 ssh 或 tailscale ssh。位置(zone)为推测。✅ 2026-11-08 10:2x 地址形态已核实: mini 上 tailscale status 实测 peer 名『muse』的地址正是 100.90.203.0 ⇒ 主机位全 0 是【这台设备的分配地址】, 不是网段广播地址(此前『疑为网段地址』的怀疑不成立, 该值可以直接引用)。但同一行显示该 peer 当前 offline(last seen 20h 前)⇒ 地址正确 ≠ 设备在线, 仍无 SSH 通道。未纳管 ⇒ 不进 ssh/ansible/采集段; 要启用需在该机上开启 ssh 或 tailscale ssh。
- **`bot-01`** —— Macmini5,1(2011 Mac mini)裸金属, Debian 13, 16GB; lab 网关+采集跳板(tailnet 100.99.63.14)。2026-10-24 用户决定:bot 机器专心干活,不再兼任 lab-gw(见 ADR-0005)。断电后需到场开机。
- **`lab-gw-01`** —— 拟作实验网唯一出口(tailscale 节点+堡垒+本地采集器)。建议形态:um870 上一个专用 LXC(Debian 13,1 vCPU/512MB,只跑 tailscale 与采集器)。lan_ip 为占位,创建时按实际分配改;proposed 状态不进 ssh/ansible/采集,上线后改 active 并填 tailnet_ip、role_deployed=true。
- **`infra-ops-01`** —— 235H 小主机(2026-11-10 装机完成: Ubuntu 26.04.1 minimized, ops 用户+免密sudo+公钥)。验机: CPU Genuine Intel 0000 = ES/QS 工程样板片(非正式零售 235H, 14C/14T 核数符合), 内存标称12G实显10Gi待核, 双网口 enp170s0(在用 .31)/enp171s0(备用, 出口冗余阶段1物料), accept-ra=false 已治随身WiFi的v6 RA。静态 .31/netplan 99-infra-ops(法定地址), DNS 223+119, 装机残留 00-installer 已 bak。规划: 出口冗余方案(Plans/zazzy-painting-zephyr.md)阶段1=口1接单位网做备出口 NAT; 约束不变(不抢bot-01网关/单写者)。2026-11-10 出口冗余阶段1软件面就绪: netplan双口(口1=enp171s0 DHCP metric200 待插单位网线)/ip_forward持久化/NAT MASQUERADE(netfilter-persistent重启存活)/lab-egress-guard v2守护(10s timer, TCP探针+双败阻尼——随身WiFi禁ICMP且间歇抖动均实证)。硬件补记: NVMe=ShiJi世纪512G 41°C。
- **`285h-01`** —— Intel Core Ultra 9 285H(16C/16T)/24GB/1TB NVMe —— 生产应用宿主(PVE 9.2, 与 um870(exec-host-01)同管理平面)。2026-11-09 预登记; Ready-to-Install 方案 work-agent/docs/2026-11-09-285H-TRIAD-BOOTSTRAP.md。lan_ip .33 占位。proposed 不进采集, 上线转 active。
- **`285h-02`** —— 同 285h-01 硬件 —— 数据处理与 AI Worker(Ubuntu Server 26.04.1 裸机, 与 infra-ops-01 共用 ISO 介质)。lan_ip .34 占位。
- **`285h-03`** —— 同 285h-01 硬件 —— Staging/隔离测试/恢复演练宿主(PVE 9.2)。首职候选: 重建 PBS 服务端(2026-11-08 audit 实锤 bot-05 PBS 为空壳, 备份体系真空——与 V6.0 五层存储统一设计衔接)。lan_ip .35 占位。
- **`bot-02`** —— Macmini5,1(2011 Mac mini)裸金属, Debian 13, 16GB。2026-11-04 认知修正: 非um870的VM(qm/pct均无), 是独立物理机。
- **`bot-03`** —— Macmini5,1(2011 Mac mini)裸金属, Debian 13, 16GB。2026-11-04 认知修正: 非um870的VM(qm/pct均无), 是独立物理机。
- **`bot-04`** —— Macmini5,1(2011 Mac mini)裸金属, Debian 13, 16GB。2026-11-04 认知修正: 非um870的VM(qm/pct均无), 是独立物理机。
- **`bot-05`** —— Macmini5,1 裸金属。Proxmox Backup Server 宿主,不是 worker。备份新鲜度需监控。断电后需到场开机。 2026-11-08 audit 订正: 其上 PBS 为空壳(job/namespace/备份组全空, 仅 10-21 VMID199 演练残留), role 诚实降级 worker/T2, um870 的 vzdump 第二目标实为同盘假冗余——真正的备份体系等 V6.0 五层存储统一设计(W1+); PBS 容器保留不拆。
- **`exec-host-01`** —— MinisForum EliteMini 迷你工作站(DDR5, dmidecode 实证 2026-11-06; 旧认知 Mac 硬件系误登记已撤)。⚠️ 2026-11-06 加装 32G 条失败(条坏已退货), 拔装时原条松动致不开机, 重插解决。Proxmox VE 9.2.2, hostname exec-host-01。VM: vm-code-01、vm-browser-01(onboot=1 随宿主自启)。⚠️ 2026-11-06 装新 32G DDR5 后无法开机(硬件排查中, 此前误诊为 EFI reboot 坑)。温度取中位数(个别 temp 读数非当前温度, 中位数对极值鲁棒)。2026-11-10 备份面审计: daily-botpool 21:00 vzdump 真在跑(vm-101/102 .vma.zst 实存于 backup-staging); backup-hdd storage 路径=/mnt/pve/backup-staging/hdd 系同盘子目录(假冗余)——成因是原指向的备份 HDD 已被用户物理挪走(22:00 job 空跑由此), 现为退化空挂; bot-05-pbs storage 定义悬空(bot-05 无 PBS 实体, 221G 盘仅用 3.7G)。提案: 近期 vzdump 第二目标重指 bot-05 闲置盘(零新硬件), 远期 285h-03 重建 PBS(ADR-0007 同方案)。2026-11-10 顺治: DNS 77.1 单点→223+114+77.1 三候选(resolv.conf 直写, 原文件已备份)。
- **`vm-code-01`** —— um870 上的 Debian 13 VM。local-brain job worker(uvicorn:8080, lab内网)。2026-11-04 经 um870 qm guest exec 注入 mini 公钥, root 免密已通(mini 侧)。2026-11-07 实测: MBP 侧 publickey 拒绝(MBP 公钥未种)——ssh_keys 已按 lab 惯例填双钥匙(um870 专钥=local-brain-um870 若已种则 MBP 直通; mini 主已种)。
- **`vm-browser-01`** —— um870 上的 Debian 13 VM。local-brain browser worker(uvicorn:8080, /home/browser)。2026-11-04 经 um870 qm guest exec 注入 mini 公钥, root 免密已通(mini 侧)。2026-11-07 实测: MBP 侧 publickey 拒绝(MBP 公钥未种)——ssh_keys 已按 lab 惯例填双钥匙(um870 专钥=local-brain-um870 若已种则 MBP 直通; mini 主已种)。
- **`tencent-sv`** —— IPv6 出站实测可用。外部看门狗(2026-10-24 选定,待推送地址后上膛)。已加固:仅公钥登录、firewalld(放行 ssh+8443)。Rocky 9.4;校验 sshd 须用 /usr/sbin/sshd(/usr/local/sbin/sshd 是另一个二进制)。
- **`hk-vm`** —— Debian 12;IPv6 出站实测可用。外部看门狗候选。
- **`tencent-sh`** —— 有 v6 路由(出站未测)。
- **`bj-aly`** —— 无 v6 路由。
- **`aly`** —— 阿里云按量机器, 时开时关。2026-11-05 复活窗口实测单日 ssh 暴破 1085 次, 当期加固批次(12台)因 optional 跳过了它——待办: fail2ban + 密码认证核验(下次长期在线时补)。
- **`bd-bj`** —— 2026-11-09 上岗第三外部看门狗宿主(watchdog 三件套经 MBP 中转部署, cron */5): mini 心跳三推(tencent-sv/tencent-light-01/bd-bj)——tencent-sv 单点失联时告警链不再裸奔(2026-11-08 实证教训)。light 12 月撤收后余双宿主(sv+bd-bj)。
- **`bwg2`** —— 2026-11-05: 家宽IP(111.193.6.110)被搬瓦工上游在SSH握手前掐断(bwg2本机iptables/nft/sshd日志全清白, 流量未达VM)——采集改经 tencent-sv 跳板绕过; 上游信誉解封不可控, 观察项。2026-11-07 深挖: 主路已改 v6 直连(2607:8700:5501:b294::2, 不被墙), v4+Clash 降级 bwg2-relay 备份路; mini probe 7258→2367ms。reset_day=23: KiwiVM 每月 23 日自动重置(主机名/HostKey/配置全变), 重置后须重种 known_hosts+同步 ssh config, drift_check 会提示。
- **`unit-studio-01`** —— 单位 Studio M5 Max 64G + 931G Model 盘; Tailnet 直连。⚠ 角色(2026-11-08 用户裁决 P-1): 【单位实验网推理主力】(与 dotfiles ClashConfig/fleet.yaml 的 单位推理主力 一致)。⚠⚠⚥ 2026-11-08 mini 侧实测: 在听 3000(code-server, 有登录会话) / 8001(splash, 只绑 100.124.50.75 —— 同机 LAN 192.168.77.112:8001 实测 closed) / 7890 + 9090(mihomo, 兼本机 Tailscale 出口跳板, 有 gui 域 ⇒ 有人在用) / 3773 / 5000 / 7000 / 17800-17819 等; ⚠⚠⚥ 【8000 实测不在监听】—— omlx 进程在(PID 22189)但 *.8000 是 CLOSED、curl 000 ⇒ ⇒ 【进程活着 ≠ 端口在】(端口不听的成因归批次 3 的 T-A20 只读诊断); ⚠ 本机无 dotfiles 仓 ⇒ 完全不在配置治理链内; ⚠ ~/Project/work-agent 不是 git 仓 ⇒ 运行态无溯源(批次 3 T-A24); ⚠ 凭据面: ~/.omlx/admin_api_key 600; ~/.config/mihomo/config.yaml 644(含 secret:)、~/.config/code-server/config.yaml 644(含 password) ⇒ ⇒ 权限待订正(批次 2); ⚠ 整机带出 ~/Project/work-agent/.secrets/(700, 6 个 600 文件)⇒ ⇒ 处置待裁决(批次 2)。⚠⚠⚥ 2026-11-10 06:27 二次订正: 【上面那句「8000 实测不在监听】已过期】—— omlx 现在在听(lsof: python3.1 PID 79460 TCP *:8000 LISTEN; curl /v1/models = 401 ⇒ 在应答)⇒ ⇒ 该机也有同名 system LaunchDaemon com.local.work-agent.studio-omlx(runs=3 ⇒ 被重启过 2 次, 因果未查明)。⚠⚠⚥ 同机 code-server(3000)【端口在但 HTTP 0 字节】且【二次复现】: 11-10 06:00:44 它又自动起了一次(PID 78519)⇒ 仍 0 字节 ⇒ A-D30 从「可疑」变「可稳定复现」⇒ 根因仍未查明(Extension host agent 仍不启动)。
- **`compute-i9-01`** —— i9-14900HX 编译池; 2026-11-04 转 active(tailnet 直连)。硬件档案(2026-11-09 dmidecode/lscpu 实读, 用户开机箱核对): 尔英 ERYING Polestar Z790 M-ATX D4 准系统(BGA 移动片焊板, Z790 配 DDR4 的缝合组合, BIOS O.E.M. 未填); CPU i9-14900HX 24C(8P+16E)/32T; 内存 2x16GB DDR4 3200 双控制器各 ChannelA 一条(满 2 槽, 升 64G 须换 2x32); 3200 标称=实配未降频。留心: Raptor Lake 电压劣化主咬桌面 K 系, HX 功耗墙压着风险小, 但尔英 BIOS 微码更新能力弱 —— 若出现随机死机/编译中途挂, 第一怀疑 CPU 劣化, fleet reach 告警时间线即证据链。
- **`tencent-light-01`** —— 腾讯云轻量(lighthouse), CentOS 7 EOL(yum 已切 vault 源)。2026-11-06 纳管: mini+MBP 双钥匙已种。加固完成: PasswordAuthentication 已关 + PermitRootLogin prohibit-password + fail2ban(backend=systemd)。职责: 双看门狗冗余之一(mini 心跳双推实到) + derp 第三节点在役(derp-light.fshwjw.top:8443+STUN 3478, LE acme.sh dns_cf 自动续+cron+证书哨兵, ACL RegionID 903, mini netcheck 实测 14.6ms)。⚠️ 无 v6 出站(errno 113, 2026-11-07 实测), 不承担 v6 探测点。12 月到期 — 撤收清单: vantages 已摘/watchdog 移除 + ACL 903 块删 + DNS derp-light 删 + derper 停用 + acme cron 清。
