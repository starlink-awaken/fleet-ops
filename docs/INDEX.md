# Fleet Ops 运维资料总索引

> **单一事实源**：执行契约与协作入口见 [`AGENTS.md`](../AGENTS.md)，L4 运维权威手册见 [`docs/OPS-HANDBOOK.md`](OPS-HANDBOOK.md)；所有主机、端点与外置卷定义以 [`inventory/hosts.toml`](../inventory/hosts.toml) 为准，改动后运行 `make gen && make check && make test`。

---

## 一、日常高频入口

| 文档 / 视图 | 用途 | 更新方式 |
|---|---|---|
| **[HawkUI](../hawkui/README.md)** | **Fleet Ops 工作台（首选 Web 入口）**：舰队总览、主机详情与运维观测；专项分析见下方工具分工 | 见工作台文档 |
| [`AGENTS.md`](../AGENTS.md) | 工具仓 Agent 执行契约（唯一入口契约、守护/备份/变更台账纪律与红线） | 手工维护 |
| [`docs/OPS-HANDBOOK.md`](OPS-HANDBOOK.md) | **L4 运维权威手册（属主具名采纳）**：组件、备份、恢复验证、变更与故障处理权威 | 手工维护（属主采纳） |
| [`README.md`](../README.md) | 仓库首页、一页看懂、常用命令与目录结构 | 手工维护 |
| [`generated/INVENTORY.md`](../generated/INVENTORY.md) | 全舰队机器清单可读视图（标准名 / ID / 别名 / 状态 / 地址；台数以清单真源与生成视图实时为准） | `make gen` 自动生成 |
| [`generated/PORTS.md`](../generated/PORTS.md) | 机器 × 端点 × 端口监听与可达面台账 | `make gen` 自动生成 |
| [`generated/VOLUMES.md`](../generated/VOLUMES.md) | 外置磁盘卷 UUID 角色台账 | `make gen` 自动生成 |
| [`PHYSICAL-LABELS.md`](PHYSICAL-LABELS.md) | 单位机柜物理贴标规范、实机序列号、MAC 与 `identify_node.py` 寻机指南 | 实机核对更新 |
| [`OPERATIONS-CALENDAR.md`](OPERATIONS-CALENDAR.md) | 到期与月度维护事件人读投影（机读真源 [`config/expiry.toml`](../config/expiry.toml)） | 人工维护 |

---

## 二、现行架构真源（V6.2）

| 文档 | 职责 |
|---|---|
| [`ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md`](ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md) | **现行核心架构**：四码合一命名规范、All-Tailscale 管理面统一、节点分类与 SLA 分级（节点数以清单真源为准）、OS/无头服务基线 |
| [`PLAN-five-node-onboarding.md`](PLAN-five-node-onboarding.md) | **5 台待纳管设备方案**：`unit-nas-01`（Docker TS + 备份库）、X99（`unit-hv-05`）、2× Mac mini 2011（`unit-bot-09/10`）、国产化电脑（`unit-bot-11`） |
| [`PLAN-2026-12-05-unit-site-reliability.md`](PLAN-2026-12-05-unit-site-reliability.md) | **单位站点可靠性系统性方案**（2026-12-05 事故后）：崩溃自愈 / 带外诊断 / 链路兜底 / 监控前置四条线，A 类仓内任务 + B 类现场与授权任务 + 验收矩阵 |
| [`PLAN-2026-12-09-alert-signal-governance.md`](PLAN-2026-12-09-alert-signal-governance.md) | **告警信号治理方案**（2026-12-09，设计稿）：中枢 35 条 firing 里 21 条是 `reach`，实测 19/20 在同一 zone ⇒ 域级判据放宽 + 单机键互斥 + 站级哨兵三层；含根因观测缺口与验收矩阵 |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | 采集与监控架构（`collect.py`、`notify.py`、`heartbeat.py`、HawkUI、SwiftBar、外部看门狗） |
| [`NETWORK-ARCHITECTURE.md`](NETWORK-ARCHITECTURE.md) | 全景网络架构（传输三通道、DERP 中继、DNS 链路、证书生命周期、单点与故障推演矩阵） |
| [`SECURITY.md`](SECURITY.md) | 零密钥入仓边界、SSH 密钥平面与凭据保存规范 |
| [`IPV6.md`](IPV6.md) | IPv6 出站/入站暴露评估策略与 `v6_exposure.py` 探测规范 |

---

## 三、Runbook 与排障手册

| 文档 | 适用场景 |
|---|---|
| [`RUNBOOK-machine-maintenance.md`](RUNBOOK-machine-maintenance.md) | 逐机网络加固与性能验收闭环（`tools/maintenance_check.py`） |
| [`RUNBOOK-linux-baseline.md`](RUNBOOK-linux-baseline.md) | Linux 机器应用 `ansible/roles/base`（`--check --diff` 先行） |
| [`RUNBOOK-troubleshooting.md`](RUNBOOK-troubleshooting.md) | 常见故障快速分诊与根因排查卡片（SSH / 代理 / DNS / DERP / 心跳锁） |
| [`RECOVERY-PLAYBOOK.md`](RECOVERY-PLAYBOOK.md) | 实验网停电/断网恢复操作手册 |
| [`RUNBOOK-tencent-light-decommission.md`](RUNBOOK-tencent-light-decommission.md) | `tencent-light-01` 零中断撤收手册（DERP-903 / 看门狗 / 凭据清理）；⚠ 撤收已于 2026-12-03 完成（历史记录），实例 2026-12-09 续费一年 → 到期 `2027-12-15`；**注意（2027-01-01 实测订正）**：该 VPS 后续仍在役承担主力 DERP `tencent-light`（`82.156.154.76`，实测 `tailscale netcheck` 最近 DERP `Tencent-Light` 19.6ms），勿因历史「撤收完成」字样误当作已退役机清理 |
| [`RUNBOOK-derp-bj-migrate-to-bd-bj.md`](RUNBOOK-derp-bj-migrate-to-bd-bj.md) | `derp-bj`（Region 901）从阿里云北京 `bj-aly` 零中断迁至百度云 `bd-bj` 手册 |
| [`RUNBOOK-unit-mac-04-recovery.md`](RUNBOOK-unit-mac-04-recovery.md) | unit-mac-04 现场恢复手册：带外/采集通道被拒、重启后 tailnet 离线、内存告警的三分诊 + 判读表 |
| [`MACOS-BASELINE.md`](MACOS-BASELINE.md) | macOS CLI 基线与 `Brewfile.common` 对齐规范 |
| [`runbooks/rb-001-launchagent-background-session.md`](runbooks/rb-001-launchagent-background-session.md) | macOS LaunchAgent `gui/501` vs LaunchDaemon 无头自启坑 |
| [`runbooks/rb-002-macos-disk-df-pitfall.md`](runbooks/rb-002-macos-disk-df-pitfall.md) | macOS `df /` vs `/System/Volumes/Data` 容量口径坑 |
| [`runbooks/rb-003-keychain-background-session.md`](runbooks/rb-003-keychain-background-session.md) | Keychain 在后台 LaunchDaemon 会话访问规范 |
| [`runbooks/rb-004-studio-reboot-filevault.md`](runbooks/rb-004-studio-reboot-filevault.md) | Mac Studio 重启后 FileVault 锁屏阻断无头自启排查 |

---

## 四、配置真源、工具与看板入口

### 工作台与专项工具分工

**[HawkUI](../hawkui/README.md) 是 Fleet Ops 工作台**（`http://127.0.0.1:3000`），组织舰队总览、主机详情和专项工具入口，不建立第二份清单或配置权威。

| 专项工具（仓内运维文档） | 职责 |
|---|---|
| [Grafana](OPS-HANDBOOK.md) | 仪表盘、趋势与深度分析 |
| [Prometheus](OPS-HANDBOOK.md) | 指标查询与抓取排障 |
| [Alertmanager](OPS-HANDBOOK.md) | 告警分组、路由与静默排查 |
| [Loki](OPS-HANDBOOK.md) | 日志检索与关联排障 |

文档链接仅用于导航，不证明服务当前可达或健康。

**独立项目治理观察者**：Genesis Gap / World Observatory 观察项目治理，不属于舰队实时状态提供者，不可用其治理信号替代主机、服务健康证据。

**Fleet Hub（舰队统一导航门户）**：源码入口为仓内 [`tools/fleet_hub.py`](../tools/fleet_hub.py)（零依赖只读渲染 `services-api` 服务清单，接口不可达时有静态兜底列表），注册表条目见 `config/tailscale-service-registry.toml` 的 `name="fleet-hub"`（`vip="svc:fleet-hub"`、宿主 `unit-ops-01:18637`、网关根路径 `/` 的后端、`tier=T0`）。2027-01-01 实测 `svc:fleet-hub` VIP 返回 HTTP 200 且 `fleet_service_up` 为 `1`，服务可达性已确认（非 UNKNOWN）。注册表 `owner` 字段仍标 `UNKNOWN`（具名业务属主未指定），不据健康在线推断属主；与 HawkUI（`tools/` 运维工作台）分工不同，Fleet Hub 是轻量导航门户。中枢 `mac-03` 的 `:18637` 备用实例亦由 `watchdog-ops-hub.sh` 守护。

### 配置文件（[`config/`](../config/)）

| 文件 | 作用 |
|---|---|
| [`inventory/hosts.toml`](../inventory/hosts.toml) | 主机、端点（`[[endpoint]]`）、外置卷（`[[volume]]`）唯一真源 |
| [`config/thresholds.toml`](../config/thresholds.toml) | CPU / 内存 / 磁盘 / 交换区 / 暴破 / DERP / DNS / 内网告警阈值 |
| [`config/metrics.toml`](../config/metrics.toml) | 面板指标展示格式、顺序及 `history.jsonl` 记录字段 |
| [`config/heartbeats.toml`](../config/heartbeats.toml) | 周期任务声明与超时 TTL |
| [`config/schedule.toml`](../config/schedule.toml) | `fleet-ops` 域 Launchd 调度清单（`schedule_check.py` 校验） |
| [`config/logs.toml`](../config/logs.toml) | `rotate_logs.py` 轮转与按天清理声明 |
| [`config/routes.toml`](../config/routes.toml) | 按 Tier 裁剪推送策略与静默时段 |
| [`config/expiry.toml`](../config/expiry.toml) | 域名、证书、VPS/月重置提醒真源 |
| [`config/exposure.toml`](../config/exposure.toml) | 公网 IPv6 入站暴露探测配置 |
| [`config/events.toml`](../config/events.toml) | 服务事件告警投影与去重策略 |

### 常用工具与客户端（[`tools/`](../tools/) · [`hawkui/`](../hawkui/) · [`swiftbar/`](../swiftbar/)）

| 入口 | 作用 | 常用命令 |
|---|---|---|
| `inventory_gen.py` | 校验并生成 `generated/` 全部下游产物 | `make gen && make check` |
| `collect.py` | 并发采集全网主机指标与状态并写 `state.json` | `uv run --script tools/collect.py [--notify]` |
| `drift_check.py` | 对账 Tailnet MagicDNS、未纳管节点、`generated/` 新鲜度、到期真源↔人读日历、中枢采集启动路径契约 | `make drift` |
| `identify_node.py` | 机柜无标签寻机（风扇拉满 / 网口闪灯 / macOS 语音播报） | `uv run --script tools/identify_node.py --list` |
| `sync_state.sh` | 从 Hub（`control-01`）拉取最新状态快照到本机 | `sh tools/sync_state.sh --sync` |
| `omlx_smart_gateway.py` | MBP 本地推理智能路由与 Prefix-Affinity 网关（`:18080`） | `curl -s http://127.0.0.1:18080/gateway/status` |
| `swiftbar/fleet.1m.py` | SwiftBar 全舰队运维菜单栏插件（只读状态，支持一键 SSH/寻机） | `make install-swiftbar` |
| `hawkui/` | Fleet Ops 工作台：舰队总览与拓扑/服务健康观测（`http://127.0.0.1:3000`） | 见 [`hawkui/README.md`](../hawkui/README.md) |
| `monitoring_scripts_drift.py` | 只读按 manifest 核对全部在管脚本线上与仓内快照 SHA-256（项数以 [`manifest.json`](../deploy/monitoring-scripts/manifest.json) 为准，含代理/看门狗与新建隧道守护脚本），按主机 4 路并发、每 4h cron 自动核对 | `python3 tools/monitoring_scripts_drift.py --git-repo .` |
| `prometheus_rules_drift.py` | 只读核对 Prometheus 告警规则与主 `prometheus.yml` 快照（[`deploy/prometheus-rules/`](../deploy/prometheus-rules/) · [`deploy/prometheus-config/`](../deploy/prometheus-config/)），已纳入 `fleet-task-audit` 周期输出 | `python3 tools/prometheus_rules_drift.py --include-config` |
| `alertmanager_policy_drift.py` | 只读核对 Alertmanager 路由/抑制策略与脱敏快照 [`deploy/alertmanager-config/`](../deploy/alertmanager-config/) 是否一致，已纳入 `fleet-task-audit` 周期输出 | `python3 tools/alertmanager_policy_drift.py` |
| `maintenance_window.py` | 安全的 AM 维护窗口工具（触发既有 `MaintenanceMode` 抑制规则，强制 `endsAt` 自动到期恢复、5m–240m 限长、默认 dry-run） | `python3 tools/maintenance_window.py --status` |
| `mac04_node_exporter_loopback.sh` | mac-04 真 node_exporter（仅绑 `127.0.0.1:19100`）幂等守护脚本，已纳入 manifest SHA 漂移钉值 | 安装于 mac-04 `~/.local/bin/`，由该机 crontab 每分钟守护（手册 §3.5） |
| `mac04_nodeexporter_tunnel_keepalive.sh` | MBP→mac-04 真 node_exporter SSH 回环隧道（`19104`→`19100`）每分钟幂等守护，已纳入 manifest SHA 漂移钉值 | MBP crontab 标记 `fleetops-mac04-nodeexp-tunnel`（手册 §3.5） |
| `obs_lxc_prom_forward.sh` | LXC `obs-01` 反向 SSH 隧道（LXC 回环 `19091`→MBP `9091`）每分钟端到端活性守护，已纳入 manifest SHA 漂移钉值 | MBP crontab 标记 `fleetops-obs-lxc-prom-forward`（手册 §3.6） |
| `test-linux-1g-link.py` | 2.5G 网卡降 1G 链路隔离诊断（自动恢复原速率 + 独立看门狗兜底恢复，仅人工显式执行） | 见手册 §15.6（`--dry-run` 只读） |
| iTerm2 Profiles | 将 `generated/iterm2-fleet.json` 原子同步至本机 iTerm2 | `make sync-iterm2` |

---

## 五、决策记录（ADR）与历史演进归档

### 决策记录（[`docs/decisions/`](decisions/)）
- [0001-single-source-of-truth.md](decisions/0001-single-source-of-truth.md) — 单一事实源约束
- [0002-minimal-exposure-lab-gateway.md](decisions/0002-minimal-exposure-lab-gateway.md) — 最小暴露实验网网关
- [0003-swiftbar-as-read-only-handle.md](decisions/0003-swiftbar-as-read-only-handle.md) — SwiftBar 只读交互原则
- [0004-ipv6-outbound-only.md](decisions/0004-ipv6-outbound-only.md) — IPv6 只出不进策略
- [0005-lab-gw-not-on-bot.md](decisions/0005-lab-gw-not-on-bot.md) — 网关与 Bot 隔离设计（已被 V6.2 全员直入 Tailnet 替代）
- [0006-lab-gw-on-bot-01.md](decisions/0006-lab-gw-on-bot-01.md) — `bot-01` 过渡期网关状态（历史过渡）
- [0007-lab-egress-redundancy.md](decisions/0007-lab-egress-redundancy.md) — 实验网双出口冗余方案

### 历史与上游演进文档
- [`ARCHITECTURE-V6.md`](ARCHITECTURE-V6.md) — V6.0 上游总体架构蓝图
- [`ARCHITECTURE-V6/v6.1-package/docs/INDEX.md`](ARCHITECTURE-V6/v6.1-package/docs/INDEX.md) — V6.1 精炼包完整文档集
- [`NETWORK.md`](NETWORK.md) — 2026-10/11 早期实验网拓扑与迁移勘察快照（现行拓扑以 `ARCHITECTURE-V6.2` 与 `NETWORK-ARCHITECTURE.md` 为准）
- [`ROADMAP.md`](ROADMAP.md) — 2026-10/11 阶段化建设台账归档（顶部附 V6.2 收敛快照）
