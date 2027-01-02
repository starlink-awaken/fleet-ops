# Fleet 运维体系手册

**版本**: 2026-12-26（L4）  
**维护者**: 夏明星（属主，具名采纳与维护责任）  
**状态**: 正式采纳（L4）

> **L4 采纳声明**（2026-12-26）：本体系经独立复核（全部检查项通过，
> 回执见 world-genesis `genesis-collaboration/evidence/2026-12-25-l4-independent-review-draft.md`
> 与 `2026-12-25-deep-optimization-final.md`）后由属主正式采纳。
> 维护责任归属主夏明星；日常自愈、备份、变更台账由体系自动运行，
> 异常处理与重大变更决策归属主。成熟度声明遵循 AGENTS.md §3，禁止把
> 计划、候选或影子写成 L4。

## 一、体系架构

```
┌─────────────────────────────────────────────────────────────┐
│                     访问层（tailnet）                         │
│  HawkUI:3000（统一入口）  Grafana:3300（深度分析）            │
└─────────────────────────────────────────────────────────────┘
                              │
┌─────────────────────────────────────────────────────────────┐
│                     采集层                                    │
│  Prometheus(9091) ──┬── node-exporter(9100) × N  节点        │
│                     ├── grafana(3300) 自监控                  │
│                     └── service-probe(9200) × M  服务         │
│  Loki(3100) ──── 多 job 日志流                                │
└─────────────────────────────────────────────────────────────┘
                              │
┌─────────────────────────────────────────────────────────────┐
│                     告警层                                    │
│  Prometheus 12 规则 ──┐                                       │
│  Grafana 9 规则 ──────┴── Alertmanager(P0-P3) ── svc:alerts  │
└─────────────────────────────────────────────────────────────┘
                              │
┌─────────────────────────────────────────────────────────────┐
│                     自愈层（7 个守护）                         │
│  net-heal(5min)         node_exporter 僵死                    │
│  tailscale-guard(5min)  tailscaled 掉线（LAN 通道）            │
│  guard-watchdog(10min)  守护自身健康                          │
│  task-audit(30min)      crontab/systemd/LaunchAgent 巡检      │
│  service-probe(60s)     服务存活探测                          │
│  grafana-backup(每日)   DB + 配置 + 异机                      │
│  tailscaled-boot-check  开机自检（4 Mac）                     │
└─────────────────────────────────────────────────────────────┘
```

## 二、组件清单

### 2.1 守护（LaunchAgent）

| Label | 周期 | 职责 | 脚本 |
|---|---|---|---|
| `com.local.fleet-net-heal` | 5 min | node_exporter 僵死重启 | `fleet-ops/tools/fleet-net-heal.sh` |
| `com.local.fleet-tailscale-guard` | 5 min | tailscaled 掉线恢复 | `fleet-ops/tools/fleet-tailscale-guard.sh` |
| `com.local.fleet-guard-watchdog` | 10 min | 守护自身健康 + cron 回执新鲜度（13 项） | `fleet-ops/tools/fleet-guard-watchdog.sh` |
| `com.local.fleet-task-audit` | 30 min | 任务面巡检 + 注册表校验 | `fleet-ops/tools/fleet-task-audit.sh` |
| `com.local.fleet-service-probe` | 5 min（自检） | 服务存活探测 | `fleet-ops/tools/fleet-service-probe.sh` |
| `com.genesis.grafana-backup` | 每日 04:30 | Grafana 备份 + 异机 | `~/.local/bin/grafana-backup.sh` |
| `com.fleetops.tailscaled-boot-check` | 开机（4 Mac） | tailscaled 自检 | `/Library/Application Support/fleet-ops/` |

### 2.2 Grafana 配置

| 文件 | 内容 |
|---|---|
| `provisioning/datasources/datasources.yaml` | Prometheus + Loki |
| `provisioning/dashboards/providers.yaml` | 3 个目录的 provider |
| `provisioning/dashboards/fleet-overview/*.json` | 5 个仪表盘 |
| `provisioning/dashboards/fleet-logs/*.json` | 日志仪表盘 |
| `provisioning/dashboards/fleet-detail/*.json` | 节点详情 |
| `provisioning/alerting/contact-points.yaml` | webhook → alert-sink |
| `provisioning/alerting/policies.yaml` | 分级路由 |
| `provisioning/alerting/rules.yaml` | 5 条（已暂停，避免与 Prometheus 重复） |
| `provisioning/alerting/service-rules.yaml` | 4 条服务健康告警 |

### 2.3 Prometheus 规则

| 文件 | 条数 | 内容 |
|---|---|---|
| `fleet-node-exporter.rules.yml` | 8 | 节点基础（CPU/内存/磁盘/网络/重启/失联/抓取率/Prometheus 自身） |
| `fleet-deep-coverage.rules.yml` | 4 | 深度（inode/OOM/负载/证书） |

## 三、告警体系

### 3.1 分级路由

| 级别 | 通道 | 重复间隔 |
|---|---|---|
| critical | `genesis-critical`（双通道） | 30 min |
| warning | `genesis-warning` | 2 h |
| info | `genesis-default` | 12 h |

### 3.2 抑制规则

1. `critical` 触发 → 抑制同实例 `warning`
2. `FleetTargetDown` 触发 → 抑制同实例 `warning`

### 3.3 风暴防护

- `group_by: [alertname, team]` — 同组聚合
- `group_wait: 0s`（critical）/ `5s`（其他）
- `group_interval: 1m`

### 3.4 Prometheus / Alertmanager / Grafana 实例拓扑与 VIP 归属（2026-12-31 实测，C）

现役共有 **三套** Prometheus（另有 mac-04 的 AM/Loki 本地实例；mac-04 本地 Grafana 已于 2026-12-18 退役）：

| 实例 | 入口 / 承载 | 规模与内容 | 正确凭据与告警去向 |
|---|---|---|---|
| ① 主 fleet Prometheus | MBP `127.0.0.1:9091`（`com.worldgenesis.prometheus-fleet`，`fleet-monitor-heal.sh` 守护） | `count(up)`=32；`node-exporter-fleet`、`hub-domain-observability`、`fleet-service-probe`、`obs-*`、`obs-stack-federation`、`omlx-business-exporter`、`node-exporter-mac04` 等；SLO 类告警在这里触发 | `admin` + `~/.config/genesis/prometheus-admin-password.txt`；告警发往 AM VIP `http://100.75.140.191:9093/api/v2/alerts`（累计 sent=21587，已实测投递正常） |
| ② obs 栈 Prometheus | VIP `genesis-prometheus` → LXC `genesis-obs-01` 本机 `127.0.0.1:9090` | `count(up)`=14；`blackbox`(7)、`blackbox-auth`(2)、`alertmanager`、`grafana`、`loki`、`omlx-metrics`、`prometheus`；自身 firing 仅 `Watchdog` | `~/.config/genesis/obs-prometheus-auth.txt`（**整行 `user:pass`** 传给 `curl -u`）；告警发往本机 `127.0.0.1:9093` |
| ③ mac-04 本地 Prometheus | `unit-mac-04` 本机 `127.0.0.1:9090`（`com.genesis.prometheus`，**不进 VIP**） | `count(up)`=12（清理后 12 个活跃 target 全 up）；`omlx-metrics`→`127.0.0.1:9100`（真 oMLX exporter）、`prometheus`、`alertmanager`、`loki`、`blackbox`(6)、`blackbox-auth`(2) | 凭据在 mac-04 `~/monitoring/prometheus/prometheus.yml` 的 `basic_auth`（`username: genesis`）；⚠ **其配置没有 `alerting` 段，本机评估出的告警不会发往任何 AM**（告警孤岛） |

AM（Alertmanager）侧：MBP 与 LXC 的告警都汇到 LXC `127.0.0.1:9093`（即 VIP `genesis-alertmanager`），查询用 `prometheus-am.username` + `prometheus-am.password`。
Grafana 侧：VIP `genesis-grafana` → LXC `127.0.0.1:3000`（12.4.2），用 `admin` + `~/.config/genesis/grafana-obs01-admin.txt`（200 实测）；MBP 本地 Grafana 在 `127.0.0.1:3300`（用 `grafana-admin.txt`）；**unit-mac-04 本地 Grafana 已退役**（`/Library/LaunchDaemons/com.genesis.grafana.plist.retired-de-mac-20261218`）。

**凭据防踩坑（实测 401）**：
- VIP `genesis-prometheus`（②，LXC）用 ① 的 `admin + prometheus-admin-password.txt` 或 `service-auth.txt` 均 401。
- `obs-prometheus-auth.txt` 是 `user:pass` 整行格式，直接 `-u "$(cat ...)"`，不要再加 `admin:` 或改用 `admin` 账号。
- ① 通过 job `obs-stack-federation` 联邦拉取 `100.96.80.6:9090`（②）指标，所以在 MBP 9091 查 `up` 能看到联邦进来的序列。

**两套同名 `omlx-metrics` 与 `genesis-metrics-exporter` VIP（最易误读）**：
- 在 **② LXC** 上，`omlx-metrics` job 的 target 是 `genesis-metrics-exporter.starling-lungfish.ts.net:9100`，而 VIP `svc:genesis-metrics-exporter` 由 **unit-ops-01** 发布 → `unit-ops-01:9100` 的 **node_exporter**（`node_uname_info.nodename="unit-ops-01"`）⇒ ② 里 **`count({__name__=~"omlx_.+"})` = 0**，`up{job="omlx-metrics"}==1` 只证明 ops-01 的 node_exporter 在线。
- 在 **③ mac-04 本地** 上，`omlx-metrics` job 抓的是 `127.0.0.1:9100` 的 `~/monitoring/metrics_exporter.py`（KeepAlive 常驻、已纳入 `deploy/monitoring-scripts` 漂移清单），产出 `omlx_healthy`、`omlx_model_count`、`omlx_aliases`、`genesis_service_up` 等序列。
- **① 主 fleet 已直连采集真实 oMLX exporter（2027-01-01 实测上线，C）**：独立 job `omlx-business-exporter` 抓 `http://100.106.3.109:9100/metrics`（mac-04 tailnet IP，不经 VIP、不抓错成 node_exporter），带 `host="unit-mac-04", service="omlx"` 标签；经 SIGHUP 热加载（零进程重启），实测 `up=1`、`omlx_healthy=1`、`omlx_model_count=2`、`omlx_aliases=20` 均已在 MBP `9091` 可查。
  - 评估 oMLX 业务健康直接在 **① MBP `9091`** 查 `{job="omlx-business-exporter"}` 即可；② LXC 的 `omlx-metrics` 仍指向 ops-01 node_exporter，勿混用。
  - 告警影响面：`FleetTargetDown` 表达式限定 `job="node-exporter-fleet"`，不覆盖本 job；本次未改任何告警规则或阈值，③ 的告警孤岛状态也未改动。

**判探针健康用 `probe_success`，不要看 blackbox 的 `up`**：
- blackbox job 的 `up` 只表示「Prometheus 抓到了 blackbox_exporter」，目标挂了它照样是 1；真实探针结果看 `probe_success`（认证探针在 `blackbox-auth`）。
- 实测：② LXC 的 9 个探针（blackbox 7 + blackbox-auth 2）`probe_success` 全为 1。
- 本机 ③ 的清理记录：③ 原先还保留已退役 Grafana 的 `grafana` job（`127.0.0.1:3000`）与 blackbox 探针 `http://127.0.0.1:3000/api/health`，导致 `InstanceDown`（critical）与 `BlackboxProbeFailing`（warning）本机 firing（因无 `alerting` 未外发）。2026-12-31 已备份（`prometheus.yml.bak-20261231T080709Z`）、`promtool check config` 通过后 SIGHUP 移除这两处退役 target（变更台账 `CHG-20261231T080742Z-cf0c1416`，未改任何告警阈值/规则）。

**遗留观察（P，待属主决策，未改，切勿随手接通）**：③ mac-04 本地 Prometheus 有 `OMLXServerDown`/`GenesisServiceDown`/`BackupAgeHigh` 等告警规则却没有 `alerting` 配置，告警不会外发。**2026-12-31 只读核查其下游链路（mac-04 本地 AM `127.0.0.1:9093`）发现接通会真实外发**：
- AM `alertmanager.yml` 路由：`critical` → `genesis-critical` 同时 webhook 到 `127.0.0.1:9099/alerts` 和 **`127.0.0.1:9098/alerts`**（实测 9098 监听进程是 `~/monitoring/bark/bark_bridge.py`，**Bark 手机推送桥**）；`default`/`governance`/`Watchdog` → `9099`（`Watchdog` 规则 `repeat_interval: 5m`）。
- mac-04 的 `alerts/sink.py`（9099，代码见 `deploy/monitoring-scripts/mac04_alert_sink.py`）把收到的 payload **不做过滤**原样落盘后转发到 `OBS_ALERT_FORWARD_URL`（默认 `http://alerts.starling-lungfish.ts.net/alert`）。
- 结论：若直接给 ③ 加上指向 9093 的 `alerting`，`Watchdog` 会每 5 分钟被转发进中央告警网关、critical 会直推 Bark 手机。接通前必须先由属主裁定路由过滤（如排除 Watchdog、确认是否走中央网关与 Bark）并做演练验证，不得视为无害自修复。

### 3.5 unit-mac-04 真 node_exporter 与 tailnet 9100 业务 exporter 分工（2027-01-01 实测修复，C）

**根因（历史盲区）**：mac-04 此前从未安装 Go 版 `node_exporter`，tailnet `100.106.3.109:9100` 由用户 crontab 守护的 `~/.local/bin/tailnet-forward-9100.sh`（调用 `tailnet_forward.py --bind 100.106.3.109 --ports 9100`）转发到 `127.0.0.1:9100` 的自定义 Python `metrics_exporter.py`（LaunchDaemon `com.genesis.metrics-exporter`）。后者只导出 `node_load1/5/15`、非标准页内存（`node_memory_free_pages` 等）和 KB 磁盘（`node_disk_*_kb`）指标及 `omlx_*`/`genesis_service_up` 业务指标。结果 `up{job="node-exporter-fleet",instance="unit-mac-04"}=1` 长期掩盖了 **CPU、内存、标准文件系统指标全缺**的事实（`node_cpu_seconds_total`/`node_filesystem_avail_bytes`/`node_uname_info` 均为 0 序列）。

**现行拓扑（零 ACL/防火墙/阈值改动）**：
1. **真 node_exporter 在 mac-04 回环**：v1.13.1 二进制位于 mac-04 `~/.local/bin/node_exporter`（sha256 与 `unit-mac-03` 相同），仅绑 `127.0.0.1:19100`，包装脚本 `~/.local/bin/mac04_node_exporter_loopback.sh`（入库 `tools/mac04_node_exporter_loopback.sh`）由 mac-04 **用户 crontab** `@reboot` + `* * * * *` 幂等守护（不依赖 GUI 会话；原有 `9100` 业务 exporter 与 `tailnet-forward-9100.sh` 完全未动）。
2. **MBP SSH 回环隧道**：ACL 未放行 `9101` 而 `9100` 被业务转发器占用，故经 ACL 已放行的 SSH 22 建 MBP `127.0.0.1:19104` → mac-04 `127.0.0.1:19100` 本地转发。包装脚本 `~/.local/share/fleet-ops/bin/mac04_nodeexporter_tunnel_keepalive.sh`（入库 `tools/mac04_nodeexporter_tunnel_keepalive.sh`，含 `ServerAliveInterval=15`/`ExitOnForwardFailure=yes`/`</dev/null`，就绪等待 6s）由 **MBP 用户 crontab** `* * * * *`（注释 `# fleetops-mac04-nodeexp-tunnel`）每分钟幂等守护。已做受控故障注入实测：kill 隧道 ssh 后脚本拉起恢复、72 个 `node_cpu_seconds_total` 序列贯通、`up` 回到 1。
3. **主 Prometheus ① 抓取与去重**：① 新增独立 job `node-exporter-mac04` 抓 `127.0.0.1:19104` 并钉标签 `instance="unit-mac-04"`（`scrape_interval=30s`/`timeout=10s`），实测 `up=1`、CPU 72 序列、`node_filesystem_avail_bytes` 12 序列、`node_uname_info` 真实节点名；同时把 `unit-mac-04` 从策展 `node-fleet.json`（`job="node-exporter-fleet"`）移除，使其不再以 `job="node-exporter-fleet"` 抓伪 `9100`，`omlx_*` 与 `genesis_service_up` 等业务指标由 `omlx-business-exporter`（`100.106.3.109:9100`）**单一来源**提供、无重复序列。
   - **口径注意**：`SLO_NodeAvailabilityLow`/`SLO_FleetAvailabilityLow`/`FleetTargetDown` 与 `net-heal` 仍按 `job="node-exporter-fleet"` / `node-fleet.json` 运行（不再含 mac-04 伪 exporter，真实节点指标在 `job="node-exporter-mac04"`）；未改任何告警规则或阈值，mac-04 是否纳入 SLO 统计 job 留待属主裁定。
   - **回滚路径**：mac-04 与 MBP crontab 备份在各自 `~/.local/state/fleet-ops/crontab.bak-nodeexp-*` 与 MBP `tool-backups/crontab.before-mac04-tunnel-*`；`node-fleet.json` 与 `prometheus.yml` 改动前备份在 MBP `tool-backups/`（`node-fleet.json.before-mac04-real-*`、`prometheus.yml.before-mac04-nodeexp-*`）。

### 3.6 LXC Grafana 舰队面板数据源修复与跨平台内存表达式（2027-01-01 实测上线，C）

**根因（假绿/失明）**：LXC Grafana（VIP `genesis-grafana` → `obs-01:3000`）唯一 Prometheus 数据源 `Prometheus`（uid `PBFA97CFB590B2093`）指向本机 ②（`127.0.0.1:9090`，仅 14 个 obs 栈自监控/blackbox job），而 `fleet-overview` 等面板查询 `up{job="node-exporter-fleet"}`。② 中该类序列数为 0，导致 `Down Targets`（含 `or vector(0)`）**长期显示 0**（i9 硬断电时也显示 0）、`Node Status` 与 CPU/磁盘面板 No data。另有两处表达式/引用缺陷：`node-detail` 与 `fleet-overview` 内存查询用 Linux 专属的 `node_memory_MemAvailable_bytes`（所有 Mac 均缺该指标）；`fleet-alerts` 的 `Watchdog 心跳年龄` 写成非法指标后缀 `ALERTS{...}_starts_at_timestamps`（语法错误），且 Loki 面板 datasource 误写为 `name: 'Prometheus'`。

**现行架构（零 ACL/防火墙/阈值改动）**：
1. **MBP → LXC 反向 SSH 隧道**：MBP 主动经 SSH 22 建立 `-R 127.0.0.1:19091:127.0.0.1:9091`（LXC 回环 `19091` → MBP 主 ① `9091`）。MBP 守护脚本 `~/.local/share/fleet-ops/bin/obs_lxc_prom_forward.sh`（入库 `tools/obs_lxc_prom_forward.sh`）由 MBP crontab 每分钟守护（注释 `# fleetops-obs-lxc-prom-forward`；用远端 `ssh ... nc -z 127.0.0.1 19091` 做端到端活性检查而非只看本地 pgrep，防 ssh 假活）。
2. **LXC Grafana 新数据源**：新增 `Prometheus-Fleet`（uid **`prom-fleet-main`**，`url=http://127.0.0.1:19091`，basic auth 用户 `admin`，密码存于 Grafana `secureJsonData`——与 MBP ① `~/.config/genesis/prometheus-admin-password.txt` 同一份，轮换 ① 密码时需同步更新本数据源）。原默认数据源 `Prometheus`（uid `PBFA97CFB590B2093` → ②）保持默认不动，供 `genesis-selfobs`、`blackbox` 与 `Watchdog` 类自监控查询继续使用。
3. **三张舰队面板（LXC 与 MBP 本机 `3300` 同步修正）**：
   - `fleet-overview`、`node-detail`（含 `node` 下拉变量查询）及 `fleet-alerts` 的 Prometheus 面板：LXC 侧面板/变量 `datasource` 统一钉显式 uid `prom-fleet-main`（Loki 面板钉 `{"type":"loki","uid":"P8E80F9AEF21F6940"}`）；本机 `3300` 侧保持本机 uid `PBFA97CFB590B2093`（已指向 ①）。
   - `job="node-exporter-fleet"` 统一放宽为 `job=~"node-exporter-fleet|node-exporter-mac04"`，覆盖 ① 新接入的 mac-04 真 node_exporter。
   - 内存使用率改为 Linux 与 Darwin 兼容并集表达式：`100*(1-MemAvailable/MemTotal)`（Linux）`or` `100*(1-(free+inactive+purgeable)/total)`（macOS `node_memory_*_bytes` 小写名），实测覆盖全部 24 个在线节点。
   - `Watchdog 心跳年龄`：LXC 侧保留 ② 数据源 uid `PBFA97CFB590B2093`（`Watchdog` 规则在 ② 评估，① 无 `Watchdog` `ALERTS` 序列），表达式修正为 `time() - max(timestamp(ALERTS{alertname="Watchdog",alertstate="firing"})) or vector(0)`，实测返回约 2–10s 真实心跳年龄。本机 `3300` 无 ② 数据源，仅修正其语法保持合法（如需本机看 Watchdog 心跳另加 ② 数据源）。
   - **持久化方式**：LXC Grafana 无 provisioning 文件，API 写入 SQLite DB 持久保存（已含进既有 obs 栈备份）；本机 `3300` 有活跃 file provider（`/opt/homebrew/etc/grafana/provisioning/dashboards/`，`updateIntervalSeconds=60`、`allowUiUpdates=true`），故同时更新了磁盘 provisioning 源文件并等 60s 监听器自动载入（重启不回退）。
   - **实测验收（C）**：LXC 代理查询 `Down Targets`=1（i9）、`Node Status` 共 25 个 `up` 序列（24 个为 1、i9 为 0）、内存面板 24 个实例含 `unit-mac-04`、Watchdog 心跳约 2.7s、Loki `/ready` 200。
   - **回滚**：原 LXC 三张面板 JSON 与本机三份 provisioning 文件备份于 MBP `~/.local/share/fleet-ops/tool-backups/grafana-fleet-fix-*/`，crontab 备份 `crontab.before-lxc-prom-tunnel-*`。
   - **遗留未动**：LXC `genesis-fullstack` 的 16 个 Platform/Business/Track/Governance 面板引用的指标（`omlx_engine_pool_*`、`litellm_*`、`hub_debt_count`、`j03_*` 等）在任何 Prometheus 中均无序列（属未落地的埋点蓝图），本次未篡改其业务语义，后续按实际埋点另立项清理或补指标；`genesis-slo` 仍指向 ②（其 `probe_success` 在 ②）。

### 3.7 远端中枢 HawkUI `guards` 卡片跨机读取 MBP 守护真值（2027-01-01 上线，C）

- **根因**：6 个 `guards`（net-heal / tailscale-guard / guard-watchdog / task-audit / service-probe / grafana-backup）跑在 MBP 上。旧代码用 `is_mac`（是否 Darwin）判断本机守护，在同样 Darwin 的 `unit-mac-03` 中枢上会误查本机 `launchctl`（没有这些 label → 全报 `running=False`「已停止」）和本机 `~/.local/state/fleet-ops`（没有这些台账 → `age_s=None` 且 `stale=False`）。另外 `watchdog-ops-hub.sh` 的 `ensure` 只在端口无监听时拉起，`git pull`/`sync-fleet-repo` 更新了磁盘 `server.py` 但运行中的 HawkUI 进程不重载（曾出现文件 11:30 已更新、进程仍是 09:13 启动的旧代码）。
- **方案**：`hawkui/server.py` 新增可选环境变量 `FLEET_GUARDS_SSH_TARGET`（默认空＝本地模式，MBP 本机行为与原有测试完全不变）与 `FLEET_GUARDS_SSH_KEY`（默认 `~/.ssh/id_ed25519`）。设置目标后通过一次批量 SSH（`timeout=15`、`BatchMode=yes`、远端 Python 3.9 兼容探针）读取 MBP `launchctl` 与各台账真实 `age_s`，进程内 TTL 45s 缓存防并发请求起 SSH 风暴；`service-probe` 的 `age_s` 优先用本地 `FLEET_PROBE_URL` 隧道拿到的 `fleet_service_probe_last_success_timestamp_seconds`（约几十秒实时新鲜度）。SSH 失败时 `running` 返回 `null`（前端显示「远端」并计入「状态未知」，绝不谎报 `false` 已停止）。
- **mac-03 部署步骤（已执行）**：`~/.config/fleet-ops/hawkui.env` 增加 `export FLEET_GUARDS_SSH_TARGET="xiamingxing@100.68.80.44"`；确认 `~/Project/fleet-ops` 干净后 `git fetch && git pull --ff-only`；因运行进程不重载磁盘代码，重启 HawkUI（kill 监听 PID 后手动跑 `watchdog-ops-hub.sh` 触发 `ensure` 拉起，约 3s 恢复，避免等 cron 2 分钟空窗）。实测 mac-03 `/api/ops-center` `guards` 6/6 `running=True` 且 `age_s` 全部真实秒数。
- **MBP 本机 `127.0.0.1:3000` HawkUI 纯快进升级（2027-01-01 晚，C）**：`com.local.hawkui-fleet` 原进程连续运行 29.6h 旧代码，且共享脏工作树（HEAD 停在 `99f694ff`）下 `hawkui/` 多个文件是 `origin/main` 的祖先版本、并缺 `config/product-entrypoints.json`（只替换 `server.py` 会 ImportError 或单测 2 败）。逐文件验证所有差异文件本地 blob 均存在于 `origin/main` 历史（零本地独有改动、零未跟踪文件、无多余残留跟踪文件）后：先备份（`~/.local/share/fleet-ops/tool-backups/hawkui-pure-ff-20270101T111636Z.tar.gz`），把 `hawkui/` 全部跟踪文件与 `config/product-entrypoints.json` 原子写入 `origin/main` 版本，跑 `pytest hawkui/tests` **59 passed + 12 subtests passed** 与前端健康检查全过，再 `launchctl kickstart -k gui/$(id -u)/com.local.hawkui-fleet`（不改 plist）。实测新 PID `/api/ops-center` 200（guards 6/6 `True`、prom `39/40` 仅 i9 down）、`/api/ops-backup` 200、`/api/product/entries` 200（8 项），`stderr.log` 零新增。**注意**：共享工作树 `git status` 里 `hawkui/` 相对旧 `HEAD 99f694ff` 显示 modified 属本次预期纯快进，**不要**用 `git checkout -- hawkui` 回退到旧版。回滚点：上述 `hawkui-pure-ff-*.tar.gz` 与台账 `CHG-20270101T111807Z-407508aa`。

### 3.8 `guard-watchdog` 备份类回执语义漏判与 `$sem` 未绑定变量崩溃修复（2027-01-01，C）

- **漏判根因（C）**：`offsite-verify` 与 `backup-verify` 在 `fleet-guard-watchdog.sh` 中走默认 `mode=age`（只查文件 mtime 新鲜度），`grafana-backup` 同理；`tsdb-backup` 走 `check_cron_receipt` 默认分支但记录写的是 `verify="failed"`（不是 `ok=false`/`status=failed`）。而前两类回执每次跑完都重写文件、mtime 必新，且 `summary` 失败写 `"status":"fail"`（不在 `bad_status` 的 `failed` 名单里）⇒ **真实验证失败被看门狗长期判 `status=ok, sem_ok=1`，从不 kickstart、从不告警**。
- **潜在崩溃点（C）**：`check()` 在告警分支调用 `send_alert "$name" "$age" "$sem"`，但函数内局部变量名是 `sem_ok`/`sem2`（`$sem` 未定义），在 `set -u` 下一旦进入 `fails>=2` 告警分支会直接 `unbound variable` 中断，告警发不出去。
- **修复（不改告警阈值、周期与接收方）**：新增 `item_summary_semantic_ok`（要求最后一条有效 JSON 为 `item=summary`、`status=ok`、且 summary 自身 `ts` 年龄在 `maxage` 内，覆盖 `offsite-verify`/`backup-verify`）与 `grafana_db_semantic_ok`（最新行 `db_bytes>0` 且 `ds_rows>=1`），在 `check()` 首次与 kickstart 后复查两处同时生效；`tsdb-backup` 用 `check_cron_receipt` 新增 `verify` 模式要求最新行 `verify="ok"`；`send_alert` 第 3 参修正为 `$sem2`。连续失败防抖（`fails>=2`）与送达后冷却机制保持原样。
- **验证（C）**：新增 6 个防回归测试（含 fresh mtime + `summary=fail` 触发 kickstart 与第二轮告警送达、尾部 item 非 summary 或旧 summary ts 判异常、`grafana` 0 行拒绝、`tsdb verify=failed` 触发告警），本地全套 46 测试绿；并用真实 MBP 生产回执在隔离临时日志/状态下跑 `--dry-run` 实测 12 个回执项全部 `sem_ok=1`。

### 3.9 `fleet-svc-a` / `fleet-svc-b` LXC 容器 node_exporter 接入（2027-01-01 上线，C）

- **背景**：`hosts.toml` 里 `active` 的 `fleet-svc-a`（LXC101，LAN `.205`、tailnet `100.124.26.48`）与 `fleet-svc-b`（LAN `.208`、tailnet `100.120.125.119`）此前**未安装 node_exporter**，主机 CPU/内存/文件系统完全无指标（其中 `fleet-svc-b` 承载 `.10` 控制面代理的 HTTP 上游 `17894`）。tailnet `9100` 又受 ACL 未放行直连，按红线不改 ACL、不改防火墙。
- **部署拓扑（零对外新增监听端口）**：两台容器均安装 v1.13.1 二进制 `/usr/local/bin/node_exporter`（sha256 `5c7887543589…`，与 `.10` 同源）并由独立 systemd 单元 **`fleet-node-exporter.service`** 托管，只绑 **`127.0.0.1:9100`**（`ss -ltnp` 实测仅 `127.0.0.1` 监听，`active`+`enabled`）。每台机器回滚脚本与备份在 `/var/backups/fleet-node-exporter-*/rollback.sh`。
- **MBP 隧道与守护**：经 ACL 已放行的 SSH 22 建回环隧道 `127.0.0.1:19105`→`.205` 回环 `9100`、`127.0.0.1:19106`→`.208` 回环 `9100`。守护脚本 `tools/lxc_nodeexporter_tunnel_keepalive.sh` 安装于 `~/.local/share/fleet-ops/bin/`，由 MBP crontab 每分钟幂等守护（注释标记 `# fleetops-lxc-nodeexp-tunnels`）。该安装副本已纳入 `deploy/monitoring-scripts/manifest.json` SHA 漂移钉值。已做受控故障注入：kill `19106` 隧道后守护脚本立即拉起恢复、32 个 CPU 序列贯通、`up` 保持 1。
- **Prometheus ① 抓取口径**：独立 job **`node-exporter-containers`**（`static_configs` 两目标钉 `instance="fleet-svc-a"` / `instance="fleet-svc-b"`、`zone="lxc-loopback"`），实测两目标 `up=1`。该 job **不属于** `node-exporter-fleet`，因此不进入 `SLO_NodeAvailabilityLow`/`SLO_FleetAvailabilityLow`/`FleetTargetDown` 分母，也未改任何告警规则或阈值。**仪表盘已同步纳入（同日实测）**：LXC Grafana 与 MBP 本机 `3300` 的 `fleet-overview`/`fleet-alerts`/`node-detail`（含 `node` 下拉变量）选择器已扩展为 `job=~"node-exporter-fleet|node-exporter-mac04|node-exporter-containers"`，实测 LXC 代理 `up` 共 27 个序列含两台新容器。

### 3.10 5 台 VPS 回环 node_exporter 经 SSH 隧道接入与 `hk-vm` 脱离公网明文抓取（2027-01-01 上线，C）

- **背景与关键实测**：`tencent-sv`（`100.74.71.119`）、`hk-vm`（`100.102.71.17`）、`tencent-sh`（`100.84.129.26`）、`bj-aly`（`100.105.22.93`）、`bd-bj`（`100.72.90.8`）这 5 台 VPS 上 `node_exporter` 本机早已运行（实测 SSH 登录后 `127.0.0.1:9100/metrics` 全返回真实指标，多数本身仅绑回环），但 MBP 直连其 tailnet `9100` 失败，此前只有 `hk-vm` 通过**公网 IP 无鉴权 `143.203.52.36:9100`** 被抓取。实测它们的 **tailnet SSH 22** 均可从 MBP 用显式密钥 `~/.ssh/id_ed25519`（`IdentitiesOnly=yes`）免密登录（注意：均**不接受** `id_ed25519_um870` 密钥，与 `.205`/`.208` 两台 LXC 不同，脚本按隧道分别绑定密钥）。
- **纯 MBP 侧加密隧道接入（零 VPS 改动、零 ACL/安全组/防火墙改动）**：复用并扩展 `tools/lxc_nodeexporter_tunnel_keepalive.sh`（安装于 `~/.local/share/fleet-ops/bin/` 同名文件），守护 7 条 MBP 本地回环隧道，远端全部指向对端 `127.0.0.1:9100`：
  - `19105` → `.205`（`fleet-svc-a`）、`19106` → `.208`（`fleet-svc-b`）（沿用 `id_ed25519_um870`）；
  - `19107` → `tencent-sv`、`19108` → `hk-vm`、`19109` → `tencent-sh`、`19110` → `bj-aly`、`19111` → `bd-bj`（均用 `id_ed25519`）。
  该脚本已更新 `manifest.json` 的 `sha256` 与 `deploy/` 快照（保持 `local` 7 项不变），逐端口核对 `node_uname_info` 节点名与预期一致（防端口错配），crontab 标记 `# fleetops-lxc-nodeexp-tunnels` 不变。
- **Prometheus 与面板口径**：① 新增独立 job **`node-exporter-vps`** 抓这 5 个隧道目标并钉 `instance` 为台账 `id`（`tencent-sv`、`hk-vm`、`tencent-sh`、`bj-aly`、`bd-bj`），实测 **5/5 `up=1`**；同时把 `hk-vm` 从 `node-fleet.json` 移除，**不再通过公网 `143.203.52.36:9100` 明文拉取指标**（`node-fleet.json` 由 24 减至 23 组，`fleet-targets-drift.sh` `removed=0` ✅，`node-exporter-fleet` 的 `up=0` 仍只有 i9）。本 job 独立于 `node-exporter-fleet`，不进入其 SLO 分母、未改任何告警规则或阈值。
- **面板与后续安全收敛建议**：LXC Grafana 与 MBP `3300` 的 `fleet-overview`/`fleet-alerts`/`node-detail`（含变量）选择器已统一扩展为 `job=~"node-exporter-fleet|node-exporter-mac04|node-exporter-containers|node-exporter-vps"`（LXC 字段级读回 7/7、3/3、11/11 实测通过）。**安全建议（P，未改防火墙）**：既然主 Prometheus 已不再抓公网 `143.203.52.36:9100`，属主可在云安全组/主机防火墙把 `hk-vm` 公网 `9100` 关闭（消除无鉴权指标公网暴露），本次按红线未自行变更。

### 3.11 本地 `-L` 隧道守护防「端口被占假绿」身份核对（2027-01-01 上线，C）

- **隐患**：`mac04_nodeexporter_tunnel_keepalive.sh` 与 `lxc_nodeexporter_tunnel_keepalive.sh` 原先只要 `lsof` 看到本地端口有监听（或 `nc` 能连通）就返回 0 视为健康——若本地回环端口被其他进程（如临时 http.server、别的转发）占用，守护会永远误判「隧道正常」而不再拉起隧道。
- **修复**：改为用 `lsof -tiTCP:<port>` 取监听 PID，再用 `ps -p <pid> -o args=` 核对命令行中**同时包含 `ssh`、精确 `-L 127.0.0.1:<lp>:127.0.0.1:9100`（mac-04 为 `19104:...:19100`）转发参数与目标主机**才返回 0；若监听 PID 命令行不匹配（陌生进程占口或同端口但转发目标不对的错配），只向 stderr 记录 `unexpected listener` 并返回 `1`，**绝不调用 `kill`、绝不另起 ssh 抢占端口**（不会干扰其他程序）。仅当 `lsof` 读不到 PID 但 `nc` 可连时才保守视为在跑（与仓库既有 lsof 权限盲区兼容口径一致）。反向 `-R` 脚本 `obs_lxc_prom_forward.sh` 本来就查远端 `nc` 端到端端口，无此问题，未改动。
- **验证（C）**：新增 `tests/test_tunnel_keepalive_behavior.py` 行为级 hermetic mock 测试（mock `lsof`/`ps`/`nc`/`ssh`/`kill`，脚本临时副本内将绝对路径 `/usr/bin/ssh` 也替换为 mock 防误连真机），覆盖「精确匹配不误拉起、转发端口不对识别为错配、陌生进程占口不 kill 不拉起、端口空闲正常拉起」四场景；26 个相关测试全绿，两脚本 `shellcheck -s sh` 0 告警，真实 MBP 运行两脚本 `rc=0` 且各端口监听 ssh 进程仍为 1 个无重复。安装副本与 manifest sha 已同步，未改任何隧道参数或 crontab 行。

## 四、服务覆盖

| 项 | 值 |
|---|---|
| 注册服务 | 60 |
| expose=none（不探测） | 8 |
| 有效探测 | 49 |
| 可达 | 42（86%） |
| 不可达 | 7（节点离线 5 + 本体不存在 1 + 未启 1） |

**探测器**：`fleet_service_probe.py`（expose=serve 走 VIP 或节点地址任一可达，expose=native 走节点地址，expose=none 不探测；并发 20；serve|native|none 之外或缺必要地址/端口的条目判为不可探测并保持 last-good）。常驻模式先绑监听再后台刷新，首轮刷新失败不会退出进程，/metrics 如实报「尚无成功刷新」。

**CI 运行注意（2027-01-01 实测；同日已落地有界重试）**：`tests/test_fleet_service_probe.py::VpsPublicTcpProbeTests.test_new_vps_tcp_entries_parse_and_probe_real_network` 对注册表内全部公网条目做**真实 TCP 探测**（`probe_tcp` 单次连接、3s 超时、无重试，注册前必须可达是契约），因此对 CI runner 的公网路径抖动敏感：2027-01-01 `4c45ca4` 的 run 曾红于此（失败项 `derp-tencent-light-01-pub`，节点在 MBP 本机实测 OPEN），`gh run rerun` 同 commit 后全绿；同日多轮本地门禁又分别命中 `derp-hk-vm-pub`/`derp-tencent-sv-pub`（均单跑即绿）。处置：**测试层有界重试已落地**——探测失败时隔 2s 最多重探 2 次（连续 3 次失败仍判真不可达），**生产 `probe_tcp` 逻辑不变**（单次、无重试的注册前可达契约保留）；红时仍先 `gh run rerun <id>` 确认。

## 五、备份

| 项 | 值 |
|---|---|
| 本地 | `~/.local/state/grafana-backup/` |
| 异机 | NAS `/volume1/backups/office/grafana-offsite/` |
| 周期 | 每日 04:30 |
| 保留 | 30 天 |
| 方式 | `sqlite3 .backup` + `cat over ssh`（NAS 不支持 scp/tar） |
| 验证 | `PRAGMA integrity_check` = ok |

### 5.2 Prometheus TSDB 备份

| 项 | 值 |
|---|---|
| 本地 | `~/.local/state/prometheus-backup/` |
| 异机 | NAS `/volume1/backups/office/prometheus-tsdb/` |
| 周期 | 每日 05:10 |
| 保留 | 7 天 |
| 方式 | 文件级（跳过 WAL，只打包 immutable block）+ split + 单 SSH 会话 cat |
| 大小 | ~370 MB（24h 窗口） |

### 5.3 备份可恢复性验证（本地）

| 项 | 值 |
|---|---|
| 脚本 | `fleet-ops/tools/fleet-backup-verify.sh` |
| 周期 | 每日 05:40（`com.genesis.backup-verify`） |
| 验证项 | TSDB tar 结构 / Grafana ini 解析 / provisioning 完整 / 变更快照 / 变更台账 |
| 回执 | `~/.local/state/fleet-ops/backup-verify.jsonl` |

### 5.4 异机备份可恢复性验证（NAS）

| 项 | 值 |
|---|---|
| 脚本 | `fleet-ops/tools/fleet-offsite-verify.sh` |
| 周期 | 每日 06:10（`com.genesis.offsite-verify`） |
| 验证项 | 与本机最新文件名 stamp **精确同名配对**（不信 `ls -t` mtime，防补传顶乱）：① TSDB 大小相等 + 双端 SHA-256 一致 + NAS 端 `tar -tzf`（gzip CRC 与 `timeout=900`）且每个 block 同时含 `meta.json`/`index`/`chunks`；② Grafana 双端 SHA-256 与大小一致 + NAS 单次只读 SSH `sqlite3.connect("file:...?mode=ro", uri=True)` 跑 `PRAGMA integrity_check`；③ 按 NAS 最新文件名内嵌 UTC stamp 算年龄 ≤48h（>48h 记 `warn` 仍计入 ok 与 `summary=ok` 的既有降级语义，阈值未改）。任一硬项失败 `summary=fail` 且退出码为失败项数（供看门狗 `item_summary` 语义判失败） |
| 回执 | `~/.local/state/fleet-ops/offsite-verify.jsonl` |
| SSOT 与测试 | 2027-01-01 已将本地加强热改正式回流 git（消除工作树热改漂移）；支持 `OFFSITE_NAS_HOST`/`OFFSITE_TSDB_DIR`/`OFFSITE_GRAF_DIR`/`OFFSITE_LOG` 环境覆盖供 `tests/test_offsite_verify.py`（8 项 hermetic 用例，mock ssh 在临时沙箱跑真 shell 管道、真 SHA-256 与真 SQLite `mode=ro` 校验，零网络）使用 |

### 5.5 监控栈自愈（Prometheus + Grafana）

| 项 | 值 |
|---|---|
| 脚本 | `fleet-ops/tools/fleet-monitor-heal.sh` |
| 周期 | 每 5 分钟（`com.genesis.monitor-heal`） |
| 职责 | Prometheus（`/-/healthy` 经 stdin 传 `curl --config -` basic auth，无认证实测返回 401）/ Grafana（`/api/health`）进程缺失或 HTTP 不健康时，通过 `launchctl kickstart -k` 按原托管标签（`com.worldgenesis.prometheus-fleet` / `sh.brew.grafana`）恢复并二次验证 |
| 边界 | 只经 launchd 按原 plist 参数/包装脚本重启，不改配置、不改防火墙、不拼裸二进制 `nohup` 重复起进程；`--dry-run` 不动作 |
| 回执 | `~/.local/state/fleet-ops/monitor-heal.jsonl`（严格单行 JSON `{"ts","service","status"}`，`status` 为 `up`/`restarted`/`failed`/`would_restart`）；任一服务最终恢复失败时退出码为 1（不假绿）；脚本文件模式已入库为 `100755` |

### 5.5.1 生产观测 LXC（genesis-obs-01）异地 NAS 备份（2026-12-31 补建，实测验证 C）

- **背景**：LXC 本地 `03:30` 备份（`backup.py`）每日正常 `ok=true`，但原温备推送 `sync_backup_to_standby.sh` 写死旧地址 `100.88.20.78` 自 12-15 每日失败（目标宿主已无 `genesis` 用户与目录、主机密钥已变）；NAS 上 `monitoring/` 每日 04:15 的 `.tgz` 实为 `unit-mac-04` 本机旧链备份（原 `omlx-gateway.tar.gz` 因 TCC 为 37B 空包、日志每日 `PARTIAL`——已于 2026-12-31 修复并上线，见 §5.5.2），不是生产 LXC 备份。
- **新链路**：`tools/lxc_obs_backup_to_nas.py` 的安装副本固定于工作区外 **`~/.local/share/fleet-ops/bin/lxc_obs_backup_to_nas.py`**（安装时与 `origin/main` 做 SHA-256 一致性核验；2026-12-31 实测共享工作区未跟踪文件会被并发 `git clean` 清理导致脚本消失，故 cron 绝不指向共享工作区未跟踪文件），由 MBP cron 每日 **04:45** 执行（行尾标记 `# fleetops-lxc-obs-nas-backup`）：只选 LXC `backup.log` 中该 `stamp` 最新记录为 `ok=true` 的目录，经 PVE `root@192.168.77.33` `pct exec 100` 只读 `tar -czf -` 直接 SSH 管道流式写入 NAS `xiamingxing@100.78.228.91:/home/xiamingxing/backups/lxc-obs-monitoring/` 的 `.part` 后原子 `mv`，写 `.sha256` 并回读 `sha256sum -c` + **6 个内层 `.tar.gz` 逐个流式 `tar -xzOf | tar tzf -` 解包完整性校验**（幂等快路径同样执行；复核失败自动清除 NAS 坏包）；保留最近 7 份。**有界自动重试（2027-01-01 上线，C）**：仅流式传输与传后复核失败自动重试（`LXC_BK_RETRIES` 默认额外 2 次即最多 3 次尝试、`LXC_BK_RETRY_BACKOFF_SEC` 默认 20s 按次线性退避，每次重试前先清 `.part`）；源目录无目录或 `backup.log` 非 `ok=true` 属硬拒绝绝不重试；多次尝试只落**最终一条** `ok` 或 `failed` 回执（防 `guard-watchdog` 失败计数放大），第 2 次及以上成功回执附 `attempts` 次数。
- **验收与回执**：回执 `~/.local/state/fleet-ops/lxc-obs-nas-backup.jsonl`（成功为 `status="ok"` 或 `"already-verified"`、`ok=true` 且 `nas_verified=true`），失败回执 `status="failed"`、`ok=false` 且退出码 1；`--dry-run` **只输出 stdout，不写生产回执文件**（2026-12-31 修复：原干跑写 `dry-run-ok` 且失败回执缺 `ok` 字段，叠加 guard-watchdog 仅判 `ok=false` 造成两类假绿；现 guard-watchdog 对 `ok=false`、`status=failed/error/dry-run-ok` 或 `dry_run=true` 均判语义失败）。首跑 `20261231-033004`（236MB）已在 NAS 独立复核 `sha256sum -c OK` 与 6 个内层包清单齐全；并已做真实恢复演练（NAS `mktemp` 隔离目录实解）：解出 `configs` 11 文件、`grafana` 17 文件（`grafana.db` 只读 `PRAGMA integrity_check` = `ok`）、`alertmanager` 3 文件，`prometheus-snapshot` 含 72 个 wal/chunks/meta 条目，演练后临时目录自动清理零残留（回执 `~/.local/state/fleet-ops/lxc-obs-nas-restore-drill.jsonl`）。

### 5.5.2 unit-mac-04 本机备份与恢复演练修复（2026-12-31 实测验证 C）

- **版本化位置**：`deploy/monitoring-scripts/` 下的 `backup.py`、`restore_real.sh`、`restore_drill_scheduled.sh`（SHA-256 钉在 `manifest.json`；线上路径分别为 `/Users/xiamingxing/monitoring/` 同名文件）。
- **根因与修复**：
  1. `backup.py` 原在 launchd 上下文直读外接卷 `/Volumes/Model/.../litellm-config.yaml` 被 TCC 拒绝（12-16 起连续 15 天 `PARTIAL`，留下 37B 空 tar）。v2 先本地直读、遇 `EPERM` 经 `sshd` 回环（`~/.ssh/id_ed25519_standby` + `StrictHostKeyChecking=yes`）兜底读取并正则脱敏 `api_key/master_key/secret_key`；所有 tar 写 `.part` 成功后原子 `os.replace`，失败不留残包。
  2. 原 `restore_real.sh` 用当前时刻查 `up`（快照 `maxTime` 距演练时间常隔数小时，超出 PromQL 默认 5 分钟回溯窗口恒返回空），仅凭 HTTP 200 判 `prom_ok=yes`（假绿）；且定时包装脚本恒 `exit 0`。v2 从快照块 `meta.json` 取 `maxTime-60s` 作为查询时间并要求 `count(up) > 0`，加 `grafana.db` 只读 `PRAGMA integrity_check`，动态分配空闲端口、`trap` 清理临时进程与目录，失败返回非零；包装脚本按真实成败返回退出码并原子更新 `latest.json`。
- **实测回执**：2026-12-31 手工实跑 `backup.py` 输出 `OK`（RC=0，`omlx-gateway.tar.gz` 32,466B 含 4 文件、20 处密钥全脱敏、0 未脱敏行）；恢复演练 `latest.json` `ok=true`（`series_count=14.0`、`db_integrity_ok=1`、prom/grafana RTO 均 1s、无残留临时目录）。
- **遗留属主 sudo 事项**：`com.genesis.restore-drill` LaunchDaemon plist 在 `/Library/LaunchDaemons/` 但状态为 `uninitialized`（12-18 迁移后未装载），需属主执行 `sudo launchctl bootstrap system /Library/LaunchDaemons/com.genesis.restore-drill.plist` 恢复每月 1 日 04:30 自动触发。

- **快照与线上热改漂移核对**：`python3 tools/monitoring_scripts_drift.py` 按 `manifest.json` 分组只读比对全部在管脚本线上 SHA-256（清单数量以 `deploy/monitoring-scripts/manifest.json` 为唯一准，含 i9 转发端、LXC 取证接收端、MBP 本机安装副本，以及 2027-01-01 新增的 `exec-host-01` 代理/看门狗与 `fleet-svc-b` 上游脚本）（`--host` 单查一组、`--manifest` 指定清单文件、`--git-repo` 直接从 `origin/main` 读取清单（避免本机工作区停在旧提交缺文件，cron 推荐）、`--jsonl` 输出单行回执）；全一致且主机均可达退出码 0（不可达视同未验证退出 1），发现线上热改不回写 git 时退出码 1 并列明 `drifted`/`unreachable_hosts`。 `guard-watchdog` 对该项用 `drift` 语义模式：只按 `drifted` 非空或回执缺失判语义失败（主机不可达由节点级告警负责，避免 i9 离线时 `ok=false` 导致每 10 分钟重复发 `GuardWatchdogStale`）。已挂 MBP cron `23 */4 * * *`（带注释 `# fleetops-monitoring-scripts-drift`，行内显式带 `http_proxy`/`https_proxy=http://127.0.0.1:7890` 保证 cron 最小环境 `git fetch` 稳定成功、避免 fetch 失败静默回退本地旧 `origin/main` manifest 造成误报；2027-01-01 最小 `env -i` 实测 stderr 0 字节、`drifted=0`）（稳定副本 `~/.local/share/fleet-ops/bin/monitoring_scripts_drift.py` 配 `--git-repo /Users/xiamingxing/.local/share/fleet-ops/runtime-repo`（专用干净运行仓，不在共享脏工作树 `~/Project/fleet-ops` 上跑 `git fetch`）从 `origin/main` 读清单，防共享工作区落后缺文件或 ref/锁竞争），回执 `~/.local/state/fleet-ops/monitoring-scripts-drift.jsonl`。2027-01-01 起频率由每日一次提升为**每 4 小时一次**（按主机 4 路有界并发后单次全量实测约 16.6s、最小 `env -i` 含 `git fetch` 约 18.4s，远小于 4h 周期无重叠风险），使线上热改漂移进入 `scripts-drift` 回执的延迟由最长 30h 缩短到最长 4h（`guard-watchdog` 新鲜度上限 `MAX_AGE_BACKUP=108000s` 不变且充裕）；实测 `in_sync` 22/23、`drifted=[]`（i9 硬断电离线归入节点级不可达告警，不触发 drift 误报）。

### 5.5.3 i9（unit-node-04）断线前 journal 实时外发取证（2026-12-31 上线）

- **背景**：i9 曾多次低负载硬停机（12-29 19:19、12-30 17:12 日志戛然而止且无 poweroff 收尾、wtmp 无 shutdown 记录，现场灯亮 WOL 不醒），断线后本机 `journalctl` 读不到死机前瞬时内核输出。本组件把 i9 内核/系统 journal 实时外发到异机 LXC，断电/死机不影响已到达 LXC 的日志。
- **组件**：仓内 `tools/i9_journal_forwarder.py`（装于 i9 `/usr/local/sbin/`，systemd `i9-journal-forwarder.service`）与 `tools/i9_journal_receiver.py`（装于 LXC `/opt/genesis/monitoring/i9-forensics/`，systemd `i9-forensics-receiver.service`）。TCP 端口 **15140**，接收端仅绑定 LXC LAN `192.168.77.214`（非 `0.0.0.0`）且应用层仅放行 i9 `192.168.77.215`。
- **保护**：发送端有界队列（2000 行，满丢最旧）绝不阻塞 journald，发送成功才弹队列；断流指数退避重连并补发队列内缓存。接收端 `umask 077` 写 `unit-node-04-YYYYMMDD.jsonl` 于 LXC `/opt/genesis/monitoring/i9-forensics/data/`，每行 `O_APPEND` + 关闭落页缓存，自动保留 3 天。
- **排查用法**：i9 掉线时直接在 LXC 查断线前尾部：`tail -n 60 /opt/genesis/monitoring/i9-forensics/data/unit-node-04-$(date +%Y%m%d).jsonl`，或过滤内核告警 `grep -iE "(kernel:|unknown:).*(error|mce|panic|thermal|watchdog|BUG)" ...`（`/dev/kmsg` 写入的内核日志在 `short-iso` 下前缀显示为 `unknown:`）。

- **取证链健康自检（2026-12-31 补）**：`python3 tools/i9_forensics_health.py --json` 一次核对 i9 转发端与 LXC 接收端是否 `active+enabled`、落盘条数与最后入库新鲜度（新鲜阈值默认 600s；允许 ≤60s 时钟偏差）；i9 已掉线时返回 `i9-unreachable` 并仍给出 LXC 最后收到的时间。已装稳定副本 `~/.local/share/fleet-ops/bin/i9_forensics_health.py` 并挂 MBP cron `*/10`（标记 `# fleetops-i9-forensics-health`，带 `--repair`：发现转发端/接收端非 active 时重启一次并复核，不做循环重启），回执 `~/.local/state/fleet-ops/i9-forensics-health.jsonl`；实测 `ok=true`（转发/接收均 active+enabled，落盘 4598 行）。

### 5.5.4 vip_health 降级、HawkUI Prometheus 认证与 service 分类口径（2026-12-31 实测入库）

- **vip_health.py（VIP 定义端口巡检）**：TSKEY（环境变量或 `~/.config/fleet-ops/tskey`）失效（HTTP 401）或缺失时，不再直接退 1 让自检变 UNKNOWN；改为 stderr 提示原因后**降级读取仓内 `config/tailscale-service-registry.toml` 的 `vip`/`vip_port` 去重端口清单**做真实探测，JSON 每项带 `source` 字段（`tailscale-api` / `registry-fallback`）。实测 `mac-03` 21/21 VIP 有响应（`source=registry-fallback`），`ops_selfcheck.py` 输出 `VIP 健康: 21/21 有响应`；待补一枚有效 Tailscale API key 后自动回到官方 API 数据源。`ops_selfcheck` 只在 `~/.config/fleet-ops/tskey` 文件存在时调用它（保持单测 hermetic）。
- **HawkUI（MBP:3000）访问 Prometheus**：`hawkui/server.py` 的 `_http_json` 与 `_dep_http_status`（含 `/api/ops-center`、`/api/ops-firing`、`/api/ops-health` 依赖检查）通过 `_prom_headers(url)` 仅对与 `PROM` **同 netloc** 的请求附 Basic Auth（读 `~/.config/genesis/prometheus-admin-password.txt`，环境变量 `FLEET_PROM_USER`/`FLEET_PROM_PASS` 兜底），修复此前 Prometheus 401 导致中枢页指标全 0、firing 空列表。修复后 `/api/ops-health` 四依赖全 200、`/api/ops-center` Prometheus 32/32、`/api/ops-firing` 返回真实活跃告警。注意 HawkUI 页面本身无需登录密码，页面底部快捷链接（Grafana:3300 / Prometheus:9091 / Alertmanager:9093）才各自要凭据。
- **classify_services.py 分类口径**：`expose="none"`（且非 `svc:` VIP 项）或 `expected="stopped"` 的服务归入新分类 **`by_design`**（单列展示、不做无谓端口探测、不计入 `dead`/`node_down` 失败退出码）。修复此前 13 个声明不对外暴露的服务被当作 `dead` 且退出码恒 1 的假告警；修复后 dead/node_down 为 0、退出码 0，`AGENTS.md` §5 已同步口径。

### 5.6 采集目标漂移检测

| 项 | 值 |
|---|---|
| 脚本 | `fleet-ops/tools/fleet-targets-drift.sh` |
| 周期 | 每 30 分钟（由 task-audit 调用） |
| 职责 | 对比 file_sd 与 tailscale，发现节点增减/IP 变化 |
| 设计 | 只读检测，不自动改 file_sd（短名映射是人工维护的） |
| 回执 | `~/.local/state/fleet-ops/targets-drift.jsonl` |

### 5.7 事件账本本地定时快照（sqlite-backup，L4 组件）

**L4 采纳与维护责任**：属主 **夏明星** 具名采纳并承担维护责任（2026-12-26 创造者指令「继续吧。往L4推进」，经非实现者 Codex `codex/gpt-6-luna` 三轮独立复核、第 3 轮五项全部 PASS 后纳入本 L4 手册组件范围）。日常运行与快照自验证由系统守护自动执行；重大变更（release 升级、备份库范围调整、plist 变更）须属主决策并登记变更台账。

| 项 | 值 |
|---|---|
| LaunchDaemon | `com.fleetops.sqlite-backup`（system 域，`UserName=xiamingxing`，plist `/Library/LaunchDaemons/com.fleetops.sqlite-backup.plist`） |
| 周期 | 每 30 分钟（`Minute` 0 / 30，`RunAtLoad=true`） |
| 备份合同 | `LOCAL_ONLY`；仅 `resident_prod`、`workspace_ledger` 两库且 `required=true`（源分别为 `~/.local/state/omostation/prod/runtime/omo/event-ledger.sqlite3` 与 `~/Workspace/runtime/omo/event-ledger.sqlite3`） |
| 基线版本（采纳时钉值） | release `sqlite-0c1e8a65726732fbe215`；`sqlite_backup_runner.py` SHA-256 `0e680171f5b5c620428fbd6fe8481c899a7ac276acf727c37afb5ed8d6cd0502`；引擎 `sqlite_backup.py` SHA-256 `763fb789f29814e7650f76fd7dbf539f7febfea6acdfa26fdbcfda5001c3db48`；plist SHA-256 `24706bf40c664ebd7767fe0675b8297c34bc40e052645cdc57909d13ce317e82`（后续升级以线上 plist 与 `fleet-change-log` 最新记录为准） |
| 快照存储 | `~/.local/share/fleet-ops/backups/sqlite-scheduled/runs/<run_id>/`，汇总回执 `runner-latest.json`、`last-success.json`、`latest-attempt.json` |
| 防收缩与回执门禁 | `report_scope` 强制配置与代码常量 `SOURCES` 完全一致（不符 `REPORT_DATASET_SCOPE`）；`verify_receipt` 强制全库 `required=true`、`SUCCESS`、SHA-256/恢复哈希与 `quick_check` 通过；仅全量 `SUCCESS` 才发心跳（fail-closed） |
| 心跳监控 | 上报至 mini（`control-01`）`~/.local/state/fleet-ops/heartbeats/sqlite-backup-mbp.json`；通过一次性 launchd job 直接运行 `/usr/bin/ssh` 且 `ControlMaster=no`；`config/heartbeats.toml` 中 `ttl = 4800`（`source_host="infer-01"` 为保留标签） |
| 自动保留 | 14 天滑动窗口自动清理 `runs/` 下标准 run_id 目录；保护当前回执、`last-success.json`、`latest-attempt.json` 引用目录；指针缺失之外的损坏/格式非法/路径不一致时整轮停止清理并记录 `prune_summary.aborted=POINTER_UNSAFE`（删除数 0） |
| 变更台账 | 组件名 `sqlite-backup`：`tools/fleet-change-log.sh snapshot/record/diff sqlite-backup`（快照对象为线上 plist） |
| 回滚 | 恢复旧 release 对应的备份 plist（存于 `/var/backups/com.fleetops.sqlite-backup.plist.bak-*` 与变更快照目录）后 `bootout` + `bootstrap`；须属主执行 |

**验证与日常巡检命令（只读）**：
```bash
launchctl print system/com.fleetops.sqlite-backup | grep -E 'state =|runs =|last exit code'
cat ~/.local/share/fleet-ops/backups/sqlite-scheduled/runner-latest.json
ssh -o BatchMode=yes mini 'cd ~/Project/fleet-ops && /opt/homebrew/bin/python3 -B tools/heartbeat.py check | grep sqlite-backup-mbp'  # 不加 --notify
```
注：本组件自验证回执为 `runner-latest.json` + manifest 哈希 + mini 心跳核对，**不在** `fleet-backup-verify.sh` 的 5/5 覆盖范围内。

**恢复操作边界（仅属主手动执行，绝不自动覆盖）**：
1. 从 `last-success.json` 或已验证 `SUCCESS` 的 `runs/<run_id>/manifest.json` 选定候选备份，核对数据集文件 SHA-256 与 manifest `sha256` 一致。
2. 将快照文件**字节拷贝**到隔离目录，仅对副本以 `mode=ro&immutable=1` 打开执行 `PRAGMA integrity_check`（严禁对活动 OMO SQLite 库建立连接，严禁 `import omo`，DS-16）。
3. 确认无误后由属主按对应服务停机窗口执行替换；生产回退演练未做，回滚前须先验证备份可恢复性。

**L4 限定边界与残余条件（C）**：
- 仅为 `LOCAL_ONLY` 本机快照：与源库共享本机故障域，**不含异机或异地数据副本**（mini 仅承担心跳监控，不存数据副本）。
- 仅覆盖 `resident_prod`、`workspace_ledger` 两库；`workspace_semantic_queue` 源文件于 12-22 消失，其 SQLite 备份合同经创造者批准正式退役，不在本组件范围。
- 恢复验证为文件哈希、`integrity_check`/`quick_check` 与行数一致性级别；未验证业务应用级恢复、未做生产回滚演练（历史回退 plist 已验证可读、可解析且前像一致）。
- 指针文件 `manifest` 字段缺失或为 `null` 时，按已严格校验格式与日期的 `run_id` 保护目录（不扩展宣称可识别任意语义损坏）。
- 生产记录中 12:00 有一次 v3 修复前的 `REPORT_OUTCOME_UNCONFIRMED`（根因 ControlMaster 复用卡阻，v3 起已修）；修复后至 19:00 连续 14 个自然周期全部 `SUCCESS + REPORTED`；v6 在采纳时已完成部署运行（`REPORTED`），首个 v6 自然调度周期在其部署后按计划观察。

## 六、访问方式

| 用途 | 地址 | 凭据 |
|---|---|---|
| 统一面板 | `http://127.0.0.1:3000` | 无需登录 |
| Grafana（本机） | `http://127.0.0.1:3300` | admin + `~/.config/genesis/grafana-admin.txt` |
| Grafana（全网） | `http://mobile-mac-01.starling-lungfish.ts.net:3300` | 同上 |
| Grafana（HTTPS） | `https://mobile-mac-01.starling-lungfish.ts.net:3343` | 同上 |
| Prometheus | `http://127.0.0.1:9091` | 无 |
| Alertmanager | `http://genesis-alertmanager.starling-lungfish.ts.net:9093` | `~/.config/genesis/prometheus-am.*` |

## 七、常用运维命令

```bash
# 查看守护状态
launchctl list | grep fleet-

# 手动跑自愈
~/Project/fleet-ops/tools/fleet-net-heal.sh
~/Project/fleet-ops/tools/fleet-tailscale-guard.sh

# 服务覆盖分类
python3 ~/Project/fleet-ops/tools/classify_services.py

# 注册表一致性校验
~/Project/fleet-ops/tools/check-registry-drift.sh

# 手动备份 Grafana
~/.local/bin/grafana-backup.sh

# 查看告警
curl -s http://127.0.0.1:9091/api/v1/alerts | python3 -m json.tool

# 重启 Grafana
brew services restart grafana

# 重载 Prometheus
pkill -HUP -f "prometheus.*prometheus.yml"
```

## 八、故障排查手册

### 8.1 tailscaled 掉线

**症状**：`tailscale status` 显示 `offline, tx N rx 0`

**原因**：launchd 未加载作业（plist 存在但没 bootstrap）

**恢复**：
```bash
sudo launchctl bootstrap system /Library/LaunchDaemons/com.tailscale.tailscaled.plist
sudo launchctl kickstart -k system/com.tailscale.tailscaled
```

**自动恢复**：`tailscale-guard`（每 5 分钟，走 LAN）

### 8.2 node_exporter 僵死

**症状**：`9100` 不可达但节点在线

**恢复**：`net-heal` 自动拉起

**注意**：Linux 上 `pgrep -x prometheus-node-exporter` 不匹配（comm 截断 15 字符），需用 `pgrep -f`

### 8.3 Grafana 起不来

**常见原因**：
1. `unified_alerting.state_history` 默认后端是外部 Loki → 需 `enabled = false`
2. 数据源引用不存在的 UID → 检查 `alertmanagerUid`
3. provisioning dashboard 不能 API 改目录 → 用多 provider

### 8.4 服务不可达

**排查顺序**：
1. 节点 22 通？→ 不通 = 节点离线
2. 端口在听？→ `lsof -iTCP:PORT -sTCP:LISTEN`
3. 绑定地址？→ `127.0.0.1` 表示只回环
4. ACL 放行？→ 查 grants
5. 转发链？→ `tailnet_forward` 目标是否运行

### 8.5 端口监听登记复核（`svc:listener-registration` / LISTENER_REVIEW）

**含义**：被观测节点存在**未在清单中登记的监听端口**（`REVIEW`），不是服务宕机。覆盖节点只有 `infra-ops-01`、`infra-net-01`。

**链路**：infra-ops-01 的事件流（`work-agent-service-incidents.timer` 产出）→ 中枢 `tools/service_alert_feed.py` 消费 → 生成 `host=<节点>`、`check=svc:listener-registration` 告警 → 同步镜像到 ops-01。

**先看证据**（只读）：
```bash
ssh ops@100.111.221.105 'python3 /usr/local/libexec/work-agent/fleet-listener-status.py'
# 明细在 ~/.local/state/work-agent-service-monitor/listener-reconcile.json 的
# nodes.<node>.unregistered_candidates（transport/address/port）
```
该脚本退出码是状态值：`PASS=0 / REVIEW=1 / STALE=2 / UNAVAILABLE=3`（REVIEW 返回 1 属正常，不要误判命令失败）。

**为什么它常显示为 stale**：事件流是**迁移触发**（只在状态变化时发 OPEN/RESOLVE），状态没变就不会重发。因此长期 REVIEW 会让告警 `last_ts` 不更新、进入 `services_api` 的 `stale` 桶；**这不代表上报源断流**。判读时用 `listener-reconcile.json` 的 `observed_at` / 脚本输出的 `FRESH` 确认源端仍在刷新。

**处置原则**：
- 已核实是属主接受的本机服务/代理端口 → 在 `inventory/hosts.toml` 对应声明（先 `tools/fleet-change-log.sh snapshot`、后 `record`），清单更新了源端 `unregistered_candidates` 才会减少。
- 是来源不明的监听 → 到节点上查进程归属（`ss -ltnp` / `lsof`），不确认归属不要为它消告警。
- **不要**直接 `notify.py resolve` 这两条：事件流只在源端发出新事件时再应用，直接 resolve 会把它从 firing/stale 移除、但源端快照仍是 REVIEW —— 等于把未复核项静默掩盖掉。

**当前实测快照（2026-12-31 早前，C）**：`REVIEW (FRESH)`，`infra-ops-01` 未登记候选 23 个、`infra-net-01` 21 个（含 3000/8080/18400/18633–18637/9443/9100 及 7890 代理、17800–17813 等端口）；因 `last_ts` 停在首次 OPEN（12-05 / 12-11），这两条告警长期留在 `stale=2` 桶中。

**归属核查与部分补登（2026-12-31 晚，C）**：已逐个用 `ss -lntup` / `lsof` 核实进程归属并做诚实补登（`hosts.toml` 新增 6 个精确 IPv4/UDP 端点，并将 `infra-net-01` 既有 `127.0.0.1:6053` 与 `17800–17813` 共 15 个已核实 TCP/UDP 双协议同绑的回环条目 `transport` 从 `tcp` 改为 `tcp+udp`；未改任何阈值、未直接 resolve）。用真实 `listener_reconcile.py` 与线上探针预演：全部新增/修改及既有行均 `PASS`（`nonpass={}`、无 `BIND_MISMATCH`），`infra-ops-01` 未登记候选 **23→19**、`infra-net-01` **21→3**。由于剩余项涉及清单规范暂不表达的 IPv6 `fd7a`/`::` 或 TCP 通配 `0.0.0.0` 绑定（`validate_endpoints` 刻意禁写 IPv6 `bind`、`expected_listeners` 对非 `IPV4_WILDCARD` 白名单的 `*` 返回空），节点状态仍为 `REVIEW`、告警保留 firing 不掩盖。剩余归属已全部查明：
- `infra-ops-01`（19 项）：3000/18400/18633/18634/18636/18637 六个端口各自的 `tailscale serve` 监听（`tailscaled` 绑在 tailnet IPv4/IPv6）与同端口 IPv4 回环后端（python3 面板/ntfy）组合，外加 node_exporter `[::]:9100`（均因同端口含未声明 IPv6 socket，单登 IPv4 会触发 `BIND_MISMATCH` 而按兵不动）。
- `infra-net-01`（3 项）：nginx `0.0.0.0:80` 与 `0.0.0.0:8443`（IPv4 通配 TCP）及 node_exporter `[::]:9100`（IPv6 通配 TCP）。
- 另查明 `infra-ops-01` UDP `43432` 为内核 WireGuard `wg-tsproxy` 接口 socket（已补登 v4/v6 UDP 绑定）。

### 8.6 `push` 推送通道失败码排查（`alerts.json` 的 `delivery_status` / `delivered`）

`notify.py` 的 `run_external` 对 `channels.toml` 的 `push`（`tools/push_dual.sh`：Bark 主路 + ntfy 副路，`ok_match="BARK_ACCEPTED"`）返回四种结果，**含义完全不同**：
- **`push-ok` / `delivered`**：脚本执行成功且 stdout 含 `BARK_ACCEPTED`（Bark 返回 `"code":200`）——手机推送已送达。
- **`push-error`**：**进程根本没执行成功**（`OSError` 如 `Permission denied`/`Exec format error`，或超过 20s `TimeoutExpired`）。典型根因是脚本**缺执行位**：`channels.toml` 用 `argv[0]` 直调，不经过 `bash`。2026-12-31 实测 `push_dual.sh` 在 git index 与线上均为 `0644` ⇒ critical 推送累计 `delivery_attempts=15` 全失败；已改 `chmod 755` 并把 git index 置 `100755`、纳入 `tests/test_launchd_direct_exec_modes.py` 防回归（commit `71f38ae8`）。
- **`push-rc<N>`**：脚本执行了但退出码非 0（如 Bark 返回非 200 或 ntfy/Bark HTTP 超时）。2026-12-31 升级 `push_dual.sh` v2.1：ntfy/Bark curl 超时调整为 **5s/12s**（串行最坏 17s 严格小于 `notify.py` 的 `timeout=20`，消除原 8+12=20s 临界超时误杀为 `push-error` 的窗口），全部加 `--noproxy '*'` 防环境代理干扰，URL 段用 `quote(safe="")` 编码 `/` 防拆段导致 Bark 400/404。每次结果在 `~/.local/state/fleet-ops/push_dual.log` 追加一行**零敏感 JSON**（`{"ts","rc","ntfy","bark"}`，`bark` 取 `accepted`/`timeout`/`curl_N`/`http_<code>`，不记标题/正文/key），`push-rc1` 或 `push-error` 后直接读该文件即可定位失败通道与 HTTP 码。
- **`push-failed`**：脚本退出码为 0 但 stdout 没有 `BARK_ACCEPTED`（被 `ok_match` 拦住，防「假成功」）。

排查第一步先看 `alerts.json` 里该 key 的 `delivered` 数组（上面四种字符串），不要盲改网络。修复通道后，仍在 firing 的 `delivery_status=failed` 条目会按重试节流（`retry_seconds`）由下一次 `send` 自动补投——恢复为 `delivered` 且 `push-ok` 即确认闭环（实测 `studio-01/panic` 修复后于 13:16:21Z 自动补投为 `push-ok`）。


## 九、扩展方式

### 9.1 新增节点

1. 装 node_exporter
2. 加入 `prometheus-fleet/file_sd/node-fleet.json`
3. 加入 `fleet-net-heal.sh` 的 NODES
4. 加入 `fleet-tailscale-guard.sh` 的 NODES（若是 Mac）

### 9.2 新增告警

Prometheus 侧：`~/monitoring/prometheus-fleet/rules/*.rules.yml`（通配符自动加载）

Grafana 侧：`/opt/homebrew/etc/grafana/provisioning/alerting/*.yaml`

### 9.3 新增服务监控

注册表加条目 → `service-probe` 自动探测（`expose != none` 才探测）

## 十、设计原则

| 原则 | 说明 |
|---|---|
| **只读探测** | 自愈只做「拉起进程」，不改配置、不改防火墙 |
| **最小权限** | sudoers 只授权 3 条 launchctl 命令 |
| **LAN 优先** | 恢复通道不依赖 tailnet（否则 tailnet 断时无法自愈） |
| **三级判据** | SSH → node_exporter → tailscale ping，避免误判 |
| **诚实声明** | 注册表 `expose` 必须与实际绑定一致 |
| **备份验证** | 不只看文件存在，要做 `integrity_check` |
| **告警可解析** | 401/403 视为正常（auth 在位），只认 000/5xx |

## 十一、备份验证与中枢切换（2026-12-25 新增）

### 11.1 备份可恢复性验证

**脚本**：`fleet-ops/tools/fleet-backup-verify.sh`  
**周期**：每日 05:40（`com.genesis.backup-verify`）  
**验证项目**：

| 项目 | 验证内容 | 通过标准 |
|---|---|---|
| Prometheus TSDB | tar.gz 解压，检查 `chunks/000001` 和 `meta.json` | block 可解析 |
| Grafana ini | `configparser` 解析，检查 `server`/`security` section | 无异常 |
| Grafana provisioning | 检查子目录 ≥3，yaml ≥3 | 目录完整 |
| 变更快照 | 检查组件数 ≥3，快照数 ≥1 | 目录完整 |
| 变更台账 | JSONL 逐行解析，行数一致 | 全部可解析 |

**退出码**：0 = 全部可恢复，1 = 有失败。

### 11.2 变更管理

**脚本**：`fleet-ops/tools/fleet-change-log.sh`  
**五个子命令**：

| 命令 | 作用 |
|---|---|
| `record <comp> <action> <reason> [detail]` | 记录变更到 JSONL 台账 |
| `snapshot <comp>` | 为组件建配置快照（回滚点） |
| `list [--component X]` | 查看变更历史 |
| `diff <comp>` | 与最近快照对比 |
| `rollback <id>` | 回滚到指定的本地新格式快照（校验组件、路径、完整树指纹，并通过备份验证后恢复；仅读回匹配才登记成功） |

历史快照及远端组件不支持自动回滚，须人工核验。自动回滚在目标同一文件系统暂存，并在首次改名之前写入及同步持久事务标记。复制/读回失败时尝试恢复原配置；成功后自动保留经指纹核验的原配置（台账 `previous_config`），无需交互选择。配置目录的两次改名不是断电原子操作；如遇中断，`.目标名.rollback.pending.json` 阻止自动重入，须人工核对台账与标记中的目标、暂存及 previous 路径和指纹后恢复或清除标记。保留的原配置由维护者核验后清理。不重启服务，不据此声明运行健康。

**配置快照自动运行**：`fleet-config-snapshot.sh`（每日 05:20，6 组件，保留 14 天）  
**配置同步到 obs-01**：`fleet-config-sync.sh`（每日 05:30，MBP → obs-01 冷备）

### 11.3 中枢切换（MBP ↔ obs-01）

- **2026-12-31 深夜 HawkUI 与主备接口修复（C）**：
  - HawkUI 部署在 `unit-mac-03`（由 cron `*/2` 的 `tools/watchdog-ops-hub.sh` 拉起，plist `com.fleetops.hawkui` 已 `.disabled-by-cron`）。当磁盘 `hawkui/server.py` 更新后路由 404（如 `/api/ops-center`）时，重启旧 `server.py` 子进程并执行一次 `sh tools/watchdog-ops-hub.sh` 即可让新路由生效（勿手动 nohup 绕过看门狗）。
  - `watchdog-ops-hub.sh` 启动 HawkUI 前若存在 `$HOME/.config/fleet-ops/hawkui.env` 会自动 source（放 `FLEET_PROM_URL`/`FLEET_PROM_USER` 等非密钥配置；密码仍只读 `~/.config/genesis/prometheus-admin-password.txt`（0600），不入库不进进程参数）。舰队主 Prometheus（32 targets）在 MBP 回环 `127.0.0.1:9091`（Basic Auth）。曾尝试 MBP `tailscale serve --https=19443` 暴露 HTTPS，但实测 `tailscale ping` 与 22 通而 `19443` TCP 被现有 ACL 过滤（`port 19443 closed/filtered`），按不改 ACL 红线**已回滚撤掉 19443**；最终采用**既有放行端口 22 的 SSH 回环本地转发**：`watchdog-ops-hub.sh` 以 `ensure prom-forward 19091` 拉起 `/usr/bin/ssh -N ... -L 127.0.0.1:19091:127.0.0.1:9091 xiamingxing@100.68.80.44`（仅绑 `mac-03` 回环、`GatewayPorts=no`、KeepAlive 15s），`hawkui.env` 配 `FLEET_PROM_URL="http://127.0.0.1:19091"`、`FLEET_PROM_USER="admin"`。回滚：删 `hawkui.env` 对应行并重启 HawkUI，或移除 `prom-forward` ensure 行。 同机制补 `ensure service-probe-forward 19200`：MBP 服务探测器 `fleet_service_probe` 仅绑回环 `127.0.0.1:9200`，经 `ssh -N -L 127.0.0.1:19200:127.0.0.1:9200 xiamingxing@100.68.80.44` 映射到 `mac-03` 回环 `19200`，`hawkui.env` 配 `FLEET_PROBE_URL="http://127.0.0.1:19200"`，解决中枢 HawkUI `services` 显示 `UNKNOWN (service-probe metrics unavailable)`（2027-01-01 实测上线后 `services` 恢复 `state=NORMAL, total=48, up=48`）。
  - **LXC 备 HawkUI（`genesis-obs-01` 内 `:3010`）口径说明（2027-01-01 实测）**：从 LXC 本机 `127.0.0.1:3010` 与 `mac-03` 经 LAN `192.168.77.214:3010` 均 HTTP 200，本机 Prometheus `up=14/14`（鉴权热补有效）；但其 unit 配 `FLEET_PROBE_URL=http://127.0.0.1:9200` 而 LXC 本机无探测器，故 `services` 显示 `total=0, up=0`（这是**探测器指标未接入**而非 0 个服务存活，该独立旧副本尚未带 `state=UNKNOWN` 语义）。因 MBP 探测器仅绑回环且 LXC 无 SSH 私钥直连 MBP、本机 Prometheus 联邦也未收 `fleet_service_up`，按最小复杂度不强加跨机隧道。日常访问用 VIP `http://hawkui-fleet.starling-lungfish.ts.net/`（200）或中枢 `mac-03:3000`（已恢复 `services` NORMAL 48/48）；MBP 直连 `100.108.26.53:3010` 超时属 ACL 未放行该来源端口。
  - LXC `obs-01` 备观测台（`/opt/genesis/hawkui/server.py` 为 12-25 独立快照副本，非仓库同步目录）：其旧 `_http_json` 不带 Basic Auth 导致查本机 Prometheus `127.0.0.1:9090` 401 后 `ops-center` 假报 `0/0`。2026-12-31 已对该独立副本做最小热补（仅 `_http_json` 对 `FLEET_PROM_URL` 前缀请求从 `FLEET_PROM_PASSWORD_FILE` 读密码附 Basic Auth；密码落 LXC `/etc/hawkui-prom-pass` `0600 root`，systemd drop-in `/etc/systemd/system/hawkui.service.d/10-prom-auth.conf` 配 `FLEET_PROM_USER=genesis`）。实测返回真实 `up=14/14` 与 13 条规则。备份 `LXC:/var/backups/hawkui-promauth-20261231T160053Z/server.py.orig`（回滚：恢复该备份并删 drop-in 后 `daemon-reload` + 重启 `hawkui.service`）。若未来从新版仓库整目录重部署 LXC HawkUI，须确认包含鉴权逻辑且不覆盖本地密码文件。
  - `/api/ops-backup` 不再写死把 `127.0.0.1:3000` 标成 `"MBP 中枢"`：URL/标签可由 `FLEET_OPS_PRIMARY_OPS_URL`、`FLEET_OPS_BACKUP_OPS_URL`、`FLEET_OPS_PRIMARY_LABEL` 覆盖，默认标签 `中枢 HawkUI`，HTTP 探测超时 12s（避免跨机慢响应误报「异常」）。
  - LXC `genesis-standby-sync.timer`（每日 04:00 跑 `sync_backup_to_standby.sh`，即 manifest 中已标注 `broken-legacy` 写死旧 IP `100.88.20.78`、自 12-15 每日 exit 255 失败的旧链）已于 2026-12-31 经 `systemctl disable --now` 退役并 `reset-failed`（unit 与状态备份在 LXC `/var/backups/genesis-standby-sync-retire-*`；回滚：`systemctl enable --now genesis-standby-sync.timer`）。现行生产异地备份为每日 04:45 的 `lxc_obs_backup_to_nas.py`（NAS 备份）+ 05:52 恢复演练，均在 `guard-watchdog` 守护内。



**主**：MBP:3000（HawkUI，舰队全景，27 targets）  
**备**：obs-01:3010（HawkUI，观测栈自监控，只读）

| 场景 | 操作 |
|---|---|
| MBP 在线 | 访问 `http://127.0.0.1:3000`（舰队全景） |
| MBP 离线 | 访问 `http://100.108.26.53:3010`（obs-01 观测中枢） |
| 数据源 | obs-01 读自身 Prometheus 9090（观测栈），不抓舰队节点 |

**切换触发**：MBP `tailscale ping` 不通，或 `http://127.0.0.1:3000` 返回非 200。

### 11.4 故障处理

#### 11.4.1 Alertmanager 挂了

**症状**：`/api/v2/status` 返回 502，无告警投递  
**恢复**：
```bash
# obs-01 上
systemctl restart genesis-alertmanager
# 验证
curl -s -u user:pass http://genesis-alertmanager.starling-lungfish.ts.net:9093/api/v2/status
```

#### 11.4.2 Prometheus 抓取超时（scrape > 5s）

**症状**：`NodeScrapeSlow` firing  
**处理**：检查该节点负载与网络；若节点物理离线，不处理（已知）。

#### 11.4.3 服务不可达

**排查顺序**：
1. 节点 22 通？→ 不通 = 节点离线
2. 端口在听？→ `lsof -iTCP:PORT -sTCP:LISTEN`
3. 绑定地址？→ `127.0.0.1` 表示只回环
4. ACL 放行？→ 查 grants
5. 转发链？→ `tailnet_forward` 目标是否运行

## 十二、变更记录（摘自变更台账）

| 时间 | 组件 | 动作 | 原因 |
|---|---|---|---|
| 2026-12-25 | prometheus | 联邦 obs-01 | 单一查询入口 |
| 2026-12-25 | alertmanager | 抑制规则扩展 | 跨组件抑制 |
| 2026-12-25 | grafana | 中枢主备 | obs-01:3010 只读终端 |
| 2026-12-25 | backup-verify | 新增脚本 | 备份可恢复性验证 |
| 2026-12-25 | change-log | 新增脚本 | 变更管理台账 |
| 2026-12-26 | sqlite-backup | L4 组件采纳（§5.7） | 事件账本本地快照+心跳+14天保留；非实现者 Codex 第3轮复核 PASS |
## 十三、守护防呆（2026-12-26 新增）

**问题**：`tailscale status --json` 在 DERP 抖动时可能无响应，导致自动发现返回空。
修复前 net-heal 会产出 `checked=0`（全网"消失"假象）、tailscale-guard 产出 `checked=1`
（只剩自己），误导排查方向。

**修复**：两个守护（net-heal / tailscale-guard）发现为空时写入 `_guard` 记录
（`status=discover_empty, action=skip_round`）并跳过本轮——不计 down、不发全网告警、
不清上一轮失败记录。网络恢复后自动回归正常巡检。

**识别方法**：台账中出现 `_guard` 记录即表示该轮因 tailscale 无响应被跳过，
**不代表**任何节点状态变化；连续多轮 `_guard` 才说明本机 tailscale 本身有故障。

**MBP 本地告警与镜像目录隔离（2026-12-31 实测 C）**：
- `com.fleetops.sync`（系统守护，`StartInterval=60`）每 60 秒执行 `tools/sync_state.sh --sync`，把 `~/.config/fleet-ops/hub` 指向的中枢（`unit-mac-03`）的 `alerts.json`、`state.json`、`history.jsonl` 等同步覆盖到 MBP 同名路径。
- 因此 MBP 本机运行的任何 `notify.py` 生产者都不能写默认 `FLEET_OPS_STATE`。MBP crontab 中 `anycast_http_probe.py` 已改为 `FLEET_OPS_STATE=/Users/xiamingxing/.local/state/fleet-ops-mbp-local`（台账 `CHG-20261231T115429Z-1ac5ed18`）；LaunchAgent 巡检脚本经核对均不调用 `notify.py`（`net-heal` 直发 Alertmanager API）。此前 `anycast-http-blackhole-mbp` 每 5 分钟重复 `sent` warn 即由「每分钟镜像覆盖导致 prev 丢失」放大，非纯后端故障。
- 同期 MBP crontab 中针对 12-30 已退役 SOCKS5 拓扑的 `ts_socks5_tunnel_check.py --notify` 已退役（备份 `~/.local/state/fleet-ops/crontab-backups/crontab.bak-20261231T112224Z`）。

**守护的守护覆盖范围（`com.local.fleet-guard-watchdog`，10 min，13 项检查）**：
- launchd 守护回执（net-heal、task-audit、tailscale-guard、grafana-backup、backup-verify、offsite-verify）：判新鲜度与语义轮（`discover_empty` / `checked=0` 空转判失败；2027-01-01 加固 `847de1e`：新增拒绝最新 `_summary.checked==0`，且当尾部 `_alert` 等元行时间戳略晚独占 `max(ts)` 分组导致 `work_rows` 为空时，回退取尾部最近真实节点行兜底，根治近 20 轮中 8 次健康轮被误判 stale 并无谓 `kickstart` net-heal）；异常先 `launchctl kickstart` 自拉，连续 2 次失败才向 alert-sink 发 `GuardWatchdogStale`。另有 grafana 常驻进程在跑检查、本机 tailscale `_guard` 连续 ≥3 轮判异常。
- cron 回执判据（无 launchd job 可拉，只判新鲜度 + 回执显式 `ok` 字段 + 连续 2 次异常告警，不做 kickstart）：最大龄超限，或最新 JSON 回执含 `"ok": false`（如恢复演练失败、脚本漂移不一致）均记为失败（`sem_ok=0`），连续 2 次发 `GuardWatchdogStale`；
  | 检查名 | 周期 / 最大龄 | 回执文件（`~/.local/state/fleet-ops/` 下） |
  |---|---|---|
  | `i9-forensics-health` | 10 min / 30 min | `i9-forensics-health.jsonl` |
  | `scripts-drift` | 每日 05:23 / 30 h | `monitoring-scripts-drift.jsonl` |
  | `lxc-nas-backup` | 每日 04:45 / 30 h | `lxc-obs-nas-backup.jsonl` |
  | `tsdb-backup`（路径为 `~/.local/state/prometheus-backup/backup.jsonl`） | 每日 05:10 / 30 h | 见左注（TSDB 备份回执，`ts` 为紧凑格式 `YYYYMMDDTHHMMSSZ`） |
  | `lxc-nas-restore-drill` | 每日 05:52 / 30 h | `lxc-obs-nas-restore-drill.jsonl`（NAS 恢复演练回执，`ok=true` 才算通过；守护判新鲜度，演练本身判内容） |
- 时间戳字段同时兼容 `ts` 与 `checked_at`（i9 取证与脚本漂移回执用后者）。

### 13.1 `guard-watchdog` 自身加固与回执防假绿（2026-12-31 深夜，commit `685fa701` / 本轮加固）

- **2027-01-01 04:46 瞬断恢复记录（C）**：04:45 定时备份恰逢凌晨办公出口中断窗口，流式传输报 `pve_rc=2 nas_rc=255` 并在 `lxc-obs-nas-backup.jsonl` 落下 `status=failed`。核查确认 08:43 NAS 目录已补入 `20270101-033004.tgz`（259,494,588 B）与 `.sha256`，经脚本自带 `nas_archive_verified` 全量复核 `sha256sum -c` + 6 内层包校验全部通过；手动幂等运行官方安装副本返回 `rc=0` 并将 `.jsonl` 与 `.log` 尾部刷新为 `status=already-verified, ok=true`（stamp `20270101-033004`），未重复传输。本次提交补上有界自动重试以防同类单窗口瞬断再卡到次日。
- **LXC NAS 备份防假绿（`685fa701`）**：`lxc_obs_backup_to_nas.py` `--dry-run` 不再写生产回执；成功/失败回执补 `ok=true/false`。`check_cron_receipt` 对 `ok=false`、`status=failed/error/dry-run-ok` 或 `dry_run=true` 一律判语义失败（修掉干跑冒充成功与 `status=failed` 缺 `ok` 字段两类假绿）。已在生产实测干跑前后回执 SHA 不变、真实备份 `already-verified` 核验通过。
- **守护自身四项加固**：
  1. **单实例 `mkdir` 锁**（`guard-watchdog.lock.d`，默认 900s 陈旧上限，mv 墓碑接管、绝不 kill 持锁进程，EXIT trap 释放）：修掉重叠实例并发改 `STATE`/回执的风险。抢不到锁时输出 `skip` 退出 0 且不动任何生产文件或锁。
  2. **launchctl 12s 有界封顶**（`lc_call` → `run_capped`，可用 `GW_LC_TIMEOUT_SEC` 覆盖测试）：子进程输出落临时文件而非继承 stdout 管道，避免被 TERM 后孙进程残留管道句柄把外层拖住 30s+；`list` 输出先收变量再用 here-string `grep` 判（避 SC2337 pipefail 竞态）。
  3. **`--dry-run` 默认零生产副作用**：未显式指定 `GW_LOG`/`GW_STATE` 时自动落临时文件并在 EXIT 清理；测试显式传路径时仍写到指定路径供断言。
  4. **状态文件同目录 `mktemp` + `mv` 原子写**（`clear_fail_count` / `bump_fail_count`），替换原先 `sed -i` 与固定 `/tmp/.gw.$$` 的非原子写法。测试覆盖新鲜锁跳过、陈旧锁接管并释放、dry-run 生产文件逐字节不变、挂死 launchctl 超时内完成整轮（29 项全过）。

## 十四、GitHub Actions self-hosted Runner 代理与安全重启（2026-12-27 新增）

- **运行实例与守护**：world-genesis 仓的 `Read-only Validation` 跑在本机 self-hosted runner `genesis-mac-01`（根目录 `~/actions-runner-genesis`），launchd 标签为 `com.github.actions.runner-genesis`（`KeepAlive=true`，plist 位于 `~/Library/LaunchAgents/com.github.actions.runner-genesis.plist`，直跑 `run.sh`）。**注意**：目录内自带 `svc.sh` 写的是旧标签 `actions.runner.starlink-awaken-world-genesis.genesis-mac-01`，不要拿 `svc.sh stop/start` 管本实例。
- **出站代理配置（2026-12-27 配置，`C` 已生效并 online）**：`~/actions-runner-genesis/.env` 写入 `http_proxy` / `https_proxy` / `HTTP_PROXY` / `HTTPS_PROXY` = `http://127.0.0.1:7890`，以及 `no_proxy` / `NO_PROXY`（排除 `localhost,127.0.0.1,::1,.local,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10,.ts.net`）。原因：runner 无代理环境时 checkout 直连 GitHub 拉 pack 曾卡超过 5 分钟并触发 checkout 多次重试。另 `_work/world-genesis/world-genesis/.git/config` 配置了仅对 `https://github.com` 生效的 `http.https://github.com.proxy` 作为双保险（`.git/config` 改动不入库；若 runner 重建 `_work` 目录需以 `.env` 为准）。`.env` 原文件备份在 `/tmp/runner.env.bak-20261227T060304Z`。
- **安全重启流程（严禁在有任务执行时重启，会打断正在跑的 job）**：
  1. 确认空闲：`gh run list --limit 15 --json databaseId,status` 无 `in_progress`/`queued`；`pgrep -fl Runner.Worker` 无输出；`gh api repos/starlink-awaken/world-genesis/actions/runners` 中 `genesis-mac-01` 为 `busy=false`。
  2. 重启：`launchctl kickstart -k gui/$(id -u)/com.github.actions.runner-genesis`。
  3. 回读：等约 15–20 秒后用上面的 `gh api` 确认 `status=online`，且 `~/actions-runner-genesis/logs/runner.log` 尾部出现 `Connected to GitHub` 与 `Listening for Jobs`。（注：macOS `ps eww` 只显示启动栈初始环境，看不到 .NET 后续加载 `.env` 的变量；代理是否在 job 内生效应以运行时 `git-remote-https` 子进程 `lsof` 连接目标 `127.0.0.1:7890` 或 fetch 表现实证。）
  4. 回滚：用备份恢复原 `.env` 后按同样空闲门禁重复重启；该变更须同步 `tools/fleet-change-log.sh record github-runner ...` 登记台账。

## 附录：2026-12-30 运维韧性迭代与关键运维不变量（C）

1. **控制面代理并行竞速与自适应熔断**（`tools/ts_controlplane_proxy.py`）：
   - `open_upstream` 默认并行竞速各健康上游（首成功胜出，败者取消并关闭 writer 防 fd 泄漏），连续 2 次失败熔断 20s；若全部上游熔断则自动半开竞速全部（绝不 fail-closed）；直连降级仍保留重试与 DNS 缓存契约。
   - `--allow-partial-bind` 供跨网段移动节点使用：显式绑定地址不在本机网卡上时跳过该地址、保留其余监听；默认未开启时仍严格报错（安全默认不变）；所有绑定均失败则退出。
   - **当前生效救援拓扑**：`exec-host-01:17890` 启用 `20-http-upstream-rescue.conf`（`--http-upstream 192.168.77.2:17890`），借道 MBP `com.fleetops.ts-controlplane-proxy`（绑 `auto`、`127.0.0.1`、`192.168.77.2`）直连干净出口。**撤除前提**：在 `exec-host-01` 实测直连 `82.156.154.76:8443` 5/5 快速可达且 `tailscaled` 不再出现 relay Health 告警后，方可恢复纯隧道/直连模式。
   - `ts_proxy_watchdog.sh` 出口判活除主探针 `http://223.5.5.5/` 外增加备用纯 IP 字面量探针 `http://119.29.29.29/`，任一非 000（TCP 连通）即判出口可达，避免单探针被丢包误判全站无出口而不敢自愈。
   - `ts_proxy_watchdog.sh` 三类 curl 探针显式钉死 `--noproxy`：出口直连探针 `--noproxy '*'`（防环境 `http_proxy` 污染直连出口判定），SOCKS 隧道与 e2e `--proxy` 探针 `--noproxy ""`（防 `NO_PROXY`/`no_proxy` 使 curl 绕过 `--proxy`/`--socks5-hostname` 直连目标造成假绿；已用真 curl + `NO_PROXY=127.0.0.1` 实测对照复现绕过与修复效果）。
2. **Prometheus 抓取地址的 macOS 本地网络（TCC）约束**：
   - MBP 上 Prometheus 二进制（非 `utun` 直连套接字）抓取 `192.168.77.0/24` 局域网 IP 会被 macOS 本地网络隐私权限拦截报 `dial tcp ...: connect: no route to host`（errno 65），而同机 shell Python 套接字实测正常。
   - ⇒ **`monitoring/prometheus-fleet/file_sd/node-fleet.json` 目标地址必须保持 tailnet IP（`100.x`）**，不可直接改 LAN IP；`tools/fleet-targets-drift.sh` 同时兼容台账 `lan_ip` 判定以免误报其它消费方。
3. **节点与 LaunchAgent 运维不变量**：
   - `fleet-service-probe` 的 LaunchAgent `com.local.fleet-service-probe` 已改为直接托管 Python 进程 + `KeepAlive=true`（禁止改回 shell `nohup` 包装后自行退出，否则子进程会被 launchd 回收）。
   - `tools/tailnet_forward.py` 的 `serve_port` 开机遇到 `Errno 49`（utun 地址未就绪）会持续重试绑定；主循环检查监听器线程存活、异常退出以 rc=1 让 launchd/cron 拉起，防止僵尸进程占 PID 文件不重启。
   - `tools/fleet-task-audit.sh` 禁止写 `done < <(python3 <<'EOF')`（macOS bash 3.2 fd 冲突引发递归 fork 风暴）；Python 先落临时文件再循环读清单；输出 `.jsonl` 仅含合法 JSON 行；输出落盘必须走 `$TMP_DIR` 内 `OUT_TMP` 写完后 `mv -f` 原子替换（2027-01-01 `847de1e`，禁止开头 `: > "$OUT"` 先清空，防看门狗读到半截/空文件误 stale 并 `kickstart -k` 杀掉运行中巡检）。
4. **Tailscale Service VIP 后端摘除与恢复**：
   - 某后端 tailnet 故障拖累 `svc:` VIP 时，可在该后端执行 `tailscale serve clear svc:<name>` 撤下其服务（个人非 Service serve 不受影响）。恢复命令：`tailscale serve set-config --service=svc:<name> <备份.json>`（官方 `get-config`/`set-config` 文件格式为 `{"version":"0.0.1","endpoints":{"tcp:80":"http://127.0.0.1:8000"}}`）。
   - `omlx-studio-01` 在 `unit-mac-02` 的持久恢复备份存于 `unit-mac-02:~/.config/fleet-ops/omlx-svc-restore.json`。**2026-12-31 20:03 变更（C）**：因 `unit-mac-01`（`studio-01`）tailscaled 代理指向失效上游导致 DERP 不可用，anycast VIP `100.83.24.16` 的主路由落在它身上造成 VIP 全超时（MBP 与 mac-03 均 000）；已按上述流程在 `unit-mac-01` 执行 `serve clear svc:omlx-studio-01`（无需 sudo，走 `/var/run/tailscale.brew.sock`），备份已存 `unit-mac-01:~/.config/fleet-ops/omlx-svc-omlx-studio-01-restore-latest.json`（另有时间戳副本）。当前为 `unit-mac-02`（`unit-studio-01`）单后端健康服务，实测 VIP HTTP 0.1s 应答、`anycast_http_probe.py --check` **21/21 全 alive（rc=0）**（台账 `CHG-20261231T120439Z-461e61b0`）。修复 `unit-mac-01` tailscaled 后可恢复双后端：在该机执行 `tailscale --socket=/var/run/tailscale.brew.sock serve set-config --service=svc:omlx-studio-01 ~/.config/fleet-ops/omlx-svc-omlx-studio-01-restore-latest.json`，并确认 `serve status` 已重新包含该项（未自动重新发布则跑 `serve advertise --service=svc:omlx-studio-01`），再复测 VIP 与健康路径。`tailscale serve drain` 仅标记摘流，部分客户端 netmap 仍可能将流量发往旧后端，必要时用 `clear` 彻底摘除。
5. **尚未闭环的外部/需现场事项**（如实保留，不标完成）：
   - 飞鱼星网关 `192.168.77.1` 对特定内网源 IP 存在异常丢弃（`exec-host-01` 到网关 TCP 80/53 超时但 ping 通、`mac-02` 经网关 UDP NAT 丢包）；NAT-PMP 上报占位公网 IP `1.2.3.4`（`GetExternalIPAddress` SOAP 实读）。需在飞鱼星后台排查安全拦截/UPnP 绑定或重启网关（重启网关会断全网，由属主决定）。
   - `mac-03` 的 `audiomxd` 与 `configd` 持续高 CPU（实时约 61%/58%），重启系统守护需属主 sudo，未擅自操作。
   - `mac-03`/`mac-02` 可选彻底去代理直连脚本（自带备份与回滚）：`/tmp/fix-mac03-tailscale-direct.py`、`/tmp/fix-mac02-tailscale-direct.py`（需属主 sudo 密码；当前经 HTTP 上游救援 tailnet 已恢复在线，属可选直链加固而非紧急阻塞）。

## 十五、单位网 Linux tailscaled 控制面代理与 NO_PROXY 不变量（2026-12-30 实测钉死）

- **统一口径**：单位局域网 Linux 节点 tailscaled 统一使用 `HTTP_PROXY=http://192.168.77.10:17890`、`HTTPS_PROXY=http://192.168.77.10:17890`、`NO_PROXY=localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,.local,.ts.net`（落盘于各机 `/etc/systemd/system/tailscaled.service.d/` 的高序号 drop-in）。
- **硬约束（根因实证）**：`NO_PROXY` **严禁**包含 `controlplane.tailscale.com` 或 `login.tailscale.com`。一旦包含，tailscaled 绕过代理直连控制面，在单位网关出口丢包/每 ~90–150s 重置长连接下反复 `Online=False`、长轮询超时，并触发 `tailscaled-health-watchdog` 连续重启循环（`285h-01` 实测 `deactivating` 反复重启）。
- **代理侧配套**：`exec-host-01` 的 `ts_controlplane_proxy.py` 支持 `--no-controlplane-direct-first`（已配置于 `ts-controlplane-proxy.service.d/30-disable-cp-direct-first.conf`）——关闭控制面域名 `direct_first` 直连优先，改为 HTTP 上行（MBP `192.168.77.2:17890`）与 SOCKS 隧道并行竞速，直连仅作上行全失败后的最后兜底。同时 `handle_client` 对舰队自建 DERP（`DEFAULT_ALLOW_FLEET_DERP_HOSTS`）自动跳过 SSH SOCKS 上行（隧道公钥 `permitopen` 只允许控制面域名，自建 DERP 走隧道必被拒），只走 HTTP 上行或直连兜底。
- **退役依赖**：`infra-ops-01` 上的 `ts-relay-tunnel.service`（SSH `-D 11080` 至 VPS `43.173.115.36`）因直连每 ~90s 被重置、重启计数达 419 次并导致 SOCKS 间歇 `connection refused`，已在全部消费者（`infra-ops-01`、`infra-net-01`、`genesis-obs-01`）切到 HTTP 代理后停止并 `disable`（回滚：`sudo systemctl enable --now ts-relay-tunnel.service` 并移除各机 `40-http-controlplane-proxy.conf`）。
- **本轮覆盖节点（9 台）**：`exec-host-01`（`.10`）、`285h-01/02/03`（`.33/.34/.35`）、`infra-ops-01`（`100.111.221.105`）、`infra-net-01`（`100.127.82.84`）、`genesis-obs-01`（LXC 100，`192.168.77.214`）、`fleet-svc-a`（`192.168.77.205`）、`fleet-svc-b`（`192.168.77.208`）。验收：9 台均连续 3–4 次采样 `BackendState=Running`、`Online=True`、`Health=[]`；`mac-03` 上 `tools/audit-tailscaled-health.sh --fleet` 由持续 `rc=1` 恢复为 **`rc=0`**（耗时 ~34s，`Online=False` 清零，`unit-ops-02` 后来也已通过 `hv-01 pct exec` 旁路改为真实体检 OK（见下 §16））。
- **VIP 注册补齐**：`svc:aetherforge` 正式登记为 `aetherforge-control-01`（`host=home-mac-01`、`local_port=4000`、`expose="serve"`），`config/vip_ip_map.json` 补齐至 **21 个 VIP**（`svc:aetherforge=100.83.100.1`）。
- **观测读数口径提醒**：`SLO_NodeAvailabilityLow` 表达式为 `avg_over_time(up[1d]) < 0.99`（`for: 30m`），属 24 小时滑动均值欠账——网络恢复后告警仍需等待历史离线时段逐步滚出窗口才消退，**不代表节点现时不可达**（现时可达性看 `up` 或 `FleetTargetDown`）。按纪律未修改告警阈值。

### 15.1 2026-12-31 晚间实测更新：代理上游失效与 6 台回切直连

- **背景（事实变化）**：本节 §十五 的 12-30 口径基于「单位直连控制面每 ~90–150s 被重置、MBP 在办公 LAN（`192.168.77.2:17890`）作代理上游」。2026-12-31 晚间 MBP 已不在办公 LAN，而 `ts-controlplane-proxy`（`192.168.77.10:17890`）的 HTTP 上游仍写死 `192.168.77.2:17890`（连接超时 `Errno 113`）；同时 12-30 21:57 下发的 `20-clean-noproxy.conf` 又把 `controlplane.tailscale.com` 从 `NO_PROXY` 里删掉了，导致多台节点 tailscaled **把控制面和 DERP 都送进失效代理**，`Health` 报 `could not connect to the 'Tencent-Light' relay server`、relay 只有 `tx` 无 `rx`，`tailnet:9100` 超时但 **LAN:9100 全部 200**。
- **当时实测直连恢复**：`285h-01`、`285h-03` 等用 `curl --noproxy '*'` 直连控制面连续 3/3 返回 302、直连 DERP 204（办公网直连出口此时是通的）。对上述代理 drop-in 做备份移除并清代理环境后，以下 **6 台** 验收 `Online=True` 且 `Health=[]`，并连续 **15 分钟** 稳定（MBP 从外网 tailnet 测各机 `9100` 全部 `200`）：
  `285h-01`(.33)、`285h-02`(.34)、`285h-03`(.35)、`bot-07`（`unit-bot-07` .27）、`infra-ops-01`（`unit-ops-01` .31）、`infra-net-01`（`unit-net-01` .237）。
  **后续观察订正（同日 19:31–19:42，C）**：其中 **5 台**（除 `unit-ops-01` 外的 5 台）保持 `Online=True` 且 `Health=[]`、`tailnet:9100` 持续 200；`infra-ops-01`（`unit-ops-01`）因该机被飞鱼星丢 UDP 53 导致域名解析失败而退回 `Online=False`（Health 报未收到网络图，journal 见 `DNS lookup error for "derp.fshwjw.top"`）。已在该机 `/etc/hosts` 加最小钉扎块（`controlplane.tailscale.com` / `login.tailscale.com` 各 2 个已验证 302 的 `192.200.0.x` IP、`derp.fshwjw.top=43.142.115.242`，备份 `/var/backups/hosts.bak-ts-20261231T113108Z`，删除 `# BEGIN/END tailscale-direct-pins` 块即可回滚），并保持 `90-direct-clean.conf` 直连。此后 `DNS lookup error` 降为 0、Prometheus `up=1`、tailnet `9100` 连续 200；但**直连控制面长轮询仍约每 167s 超时一次**（`control: map response long-poll timed out!`、NetInfo `udp=false`，即 §十五 记录的网关周期重置现象），而该机经代理访问 `/key` 又会超时 ⇒ 当前保留在数据面可用的直连状态（长轮询断开后 DERP `#906` 数据面仍能服务 `9100`），彻底消除长轮询超时需属主查飞鱼星网关/控制面链路（台账 `CHG-20261231T113953Z-67648600`）。
  台账记录：`CHG-20261231T112405Z-7a1d4d6e`。各机原 drop-in 备份在 `/var/backups/tailscale-direct-<UTC>`（用脚本 `--rollback <目录>` 回滚）。
- **追加回切（同日 20:13–20:16，C）**：再排查发现 **LXC `genesis-obs-01`**（`genesis-*` 核心 VIP 载体）tailscaled 同样挂着 `192.168.77.10:17890` 代理 drop-in 且已变为 `Online=False`（VIP 靠残余数据面维持，属定时炸弹），`fleet-svc-a`（.205）/`fleet-svc-b`（.208）也带同一坏代理。三台直连预检均 `controlplane=302`、`Tencent-Light DERP=204`、LXC 域名解析正常后，用同一 `fix-linux-tailscaled-direct.sh` 切直连，三台全部验收 `Online=True Health=[]`（原 drop-in 备份在各机 `/var/backups/tailscale-direct-20261231T1213*/1214*`）。切后实测 `genesis-*` 五个 VIP 健康端点全部按预期应答（200 / 401）、LXC 自身 Prometheus `count(up)=14` 且 `up==0` 与 `probe_success==0` 均为空（台账 `CHG-20261231T121536Z-41804754`）。
  ⇒ 至此累计 **9 台**回切直连（前述 6 台 + 本轮 3 台）。原 §十五 12-30 的 9 台代理名单中，**除 `exec-host-01` 因飞鱼星丢其源 IP 仍依赖代理外，其余 8 台均已回切直连**（其中 `infra-ops-01` 有上述长轮询残余但数据面可用，其余全部持续 `Online=True Health=[]`）。
- **i9（`compute-i9-01` / `unit-node-04`）tailscaled 也切直连（同日 20:28，C）**：中枢 `compute-i9-01/reach` 报「i9 固定 SSH 连接超时（连续 32 次）」，而 LAN SSH 秒通、机器存活；查得 i9 tailscaled 同样挂 `HTTP_PROXY=http://192.168.77.10:17890` 导致 `Health` 报连不上 `Tencent-Light` DERP——**这正是属主多次观察到的「i9 老自己掉」的尾网原因**（机器与 node_exporter 没掉，是 tailnet 中继被失效代理掐断）。预检直连 `cp=302`、`derp-light=204`、`derp-sh=204` 后，仅移除 `10-controlplane-proxy.conf` 并加 `90-direct-clean.conf`（**保留** `90-work-agent-respire-acme-no-proxy.conf` 的 ACME `NO_PROXY` 不动），验收 `Online=True Health=[]`（备份 `/var/backups/tailscale-direct-20261231T122853Z`）。结果：`mac-03` → i9 tailnet SSH 立即恢复、MBP Prometheus 抓 i9 `9100` 为 `health=up`（注：从 mac-03 直 curl i9 `9100` 得 000 是 hub tag ACL 限制，非服务故障）。台账 `CHG-20261231T122954Z-119308b3`。累计 **10 台**节点完成 tailscaled 去失效代理直连。

- **看门狗防误重启（同日 20:21，C）**：直连下部分节点控制面出现**严格每 120 秒一次**的 `map response long-poll timed out`（`PollNetMap ... context canceled`，同秒并发于多台机 ⇒ 飞鱼星/NAT 固定 120 秒会话老化切断长轮询；期间 DERP 数据面持续在线，`up` 不变，但 `tailscale status` 的 `Online` 会出现 1–2 分钟 False 窗口）。`tailscaled-health-watchdog` 默认阈值仅 3 次（约 3 分钟）会把这种瞬态判成故障并重启 tailscaled（`.33` 实测 20:18 被重启一次）。已把属主在 `unit-net-01` 设定的基线 `20-less-aggressive-restart.conf`（`FAILURE_THRESHOLD=30`、`COOLDOWN_SEC=3600`）同步到 `.33/.34/.35` 三台并 reload（tailscaled PID 未变；`.27`/`.205`/`.208` 未安装该 unit，不配置，台账 `CHG-20261231T122221Z-72bce762`）。因此横向审计若看到瞬时 `Online=False` 的 `TRANSIENT` 行属预期控制面重连，判服务是否可达仍看 `up` / `9100` / `probe_success`。

- **与 §十五 旧硬约束的关系**：「`NO_PROXY` 严禁含 `controlplane.tailscale.com`」是当时直连被周期重置背景下的历史救援约束，**不是永恒真理**。12-31 晚已证明直连路径可用时应以实测为准；要判断某台是否适合切直连，一律跑带备份 + 90 秒健康验收（不过自动回滚）的工具，不要徒手 `rm` drop-in：
  - Linux：`tools/fix-linux-tailscaled-direct.sh`（`sudo bash ...`，回滚 `--rollback <备份目录>`）
  - macOS：`tools/fix-mac-tailscaled-plist.sh`（`sudo bash ...`；编辑 `com.tailscale.tailscaled.plist` 的 `EnvironmentVariables` 并 `launchctl bootout/bootstrap` 重载；`--dry-run` 可离线测试，回滚 `--rollback <目录>`）
- **退役 MBP 旧 SOCKS5 巡检 cron**：`ts_socks5_tunnel_check.py` 检查的 SOCKS5 `11080` 拓扑已于 12-30 退役（脚本头也写明生产运行会报预期内不匹配），但 MBP crontab 仍每 5 分钟 `--notify` 发 3 条 warn（`ts-socks5:relay`，事件累计 970 条，仅走 log/swiftbar 未推手机）。2026-12-31 已备份 crontab 至 `~/.local/state/fleet-ops/crontab-backups/crontab.bak-20261231T112224Z` 并注释这一条（台账 `CHG-20261231T112405Z-3df232fb`）。脚本文件保留仅供历史/回滚核对。
- **剩余未通节点（2 台，如实标注原因）**：
  - `exec-host-01`：属于已知的**飞鱼星网关 `192.168.77.1` 丢特定源 IP**问题（见 §十四 第 5 条；实测其到网关/公网 TCP 全超时、LAN 内正常）。tailscaled 只能依赖本机 `ts-controlplane-proxy`，而代理对自建 DERP 因 VPS `permitopen` 限制不能走 SOCKS（只能走 HTTP 上游 `192.168.77.2` 或直连，两者都不通）。根治需属主在飞鱼星后台处理或重启网关；不在此机上强切直连。
  - `studio-01`（`unit-mac-01`）：`/Library/LaunchDaemons/com.tailscale.tailscaled.plist` 的 `EnvironmentVariables` 写死代理 `192.168.77.10:17890`。`xiamingxing` 无免密 sudo 且 root SSH 关闭 ⇒ 需属主在 `unit-mac-01` 上执行一条 sudo 命令：`sudo bash /Users/xiamingxing/fix-mac-tailscaled-plist.sh`（脚本已放到该机主目录并与仓内 `tools/fix-mac-tailscaled-plist.sh` SHA-256 一致，内置 90s 验收 + 失败自动回滚原 plist；因该机直连控制面曾测超时，若直连仍被重置会自动恢复）。

### 15.2 2026-12-31 20:01 收尾：`ts-controlplane-proxy` 上游修复使 `exec-host-01` 与 `studio-01` 无 sudo 自愈

- **根因闭环**：`192.168.77.10:17890`（`ts-controlplane-proxy`）对 DERP 不走 SSH SOCKS（VPS `permitopen` 限制，见 §十五），只走 HTTP 上游或直连；其 HTTP 上游 `192.168.77.2:17890` 是 MBP 旧办公 LAN 地址（MBP 离开后失效），而 `exec-host-01` 本机直连公网又因飞鱼星策略异常不通 ⇒ 代理 DERP 全断，把指向它的 `exec-host-01` 与 `unit-mac-01`（`studio-01`）tailscaled DERP 一起拖坏。
- **修复**：在内网找到 `unit-net-01` 常驻 LAN 代理转发 `192.168.77.237:7890`（`net01-lan-forward.service` → `land-proxy.service` mihomo，systemd 托管，实测经它 `controlplane=302`、`Tencent-Light DERP=204` 且仅 0.1s）。在 `exec-host-01` 写入 `/etc/systemd/system/ts-controlplane-proxy.service.d/40-http-upstream-net01.conf`：`--http-upstream 192.168.77.237:7890 --upstream 127.0.0.1:17893 --no-controlplane-direct-first`（替换失效的 `192.168.77.2:17890` 与已死的 `17891/17892`，代理自检不过会自动删除该 drop-in 回滚；备份 `/var/backups/ts-cp-proxy-20261231T130101Z`）。重启 `ts-controlplane-proxy.service` 与 `exec-host-01` 的 `tailscaled`（台账 `CHG-20261231T130251Z-a1333a19`）。
- **实测结果（C）**：`127.0.0.1:17890` 代理自检 `controlplane=302`、`derp-light=204`；`exec-host-01` `Online=True Health=[]`；`unit-mac-01` 的 DERP 也走同一 `192.168.77.10:17890`，**未执行任何 sudo 便自动恢复 `Online=True Health=[]`**；两机 tailnet `9100` 从 MBP 均返回 200，`mac-03` 到两者 22/8000/8006 TCP 均 OPEN，MBP Prometheus **`count(up)=32`、`up==0` 为空、非 SLO 告警清零**。
- **后续可选**：`studio-01` 若要改为直连（少一层代理依赖）可再跑 `/Users/xiamingxing/fix-mac-tailscaled-plist.sh`（当前已非紧急）；`svc:omlx-studio-01` 若需恢复双后端可按 §14.4 的 `set-config` 恢复备份（当前 `unit-mac-02` 单后端健康运行，不急于改动）。


### 15.3 `studio-01` 内核 panic 真因：Thunderbolt Bridge 引发的 ACIO Dead-End 固件重启风暴（2026-12-31 深夜 C）

- **告警现象**：`studio-01/panic`（critical）不是单纯 24h 旧窗口残留——`unit-mac-01`（Mac Studio `Mac17,14` / Apple M5 Max / 64GB LPDDR5 / macOS 27.0.1 `26A434`）在 2026-12-29 19:42 至 12-31 18:31 间共产生 **13 份 `.panic` 报告**：其中 **12 次**全部为 `LLC Bus error (SLVERR) from core-id N ... addr=0x2a9fd0010 cmd=0x18(ACC_CIFL2C_CMD_RD_LD ...) @peh.c:422`，另 1 次为 `Halt/Restart Timed Out`（11:59）。故障地址 `FAR=0x2a9fd0010` **跨 12 次重启、不同内核 slide 与不同核心完全不变**。
- **硬件定位（C）**：该物理地址不在设备树 `memory` DRAM 常规偏移内，而落在 `arm-io` 下 **`acio1@A9F00000`**（`reg` 基址 `0xA9F00000`、大小 `0x100000`，映射物理 `0x2_A9F00000`–`0x2_AA000000`）内部偏移 **`+0xD0010`**，所挂驱动为 `AppleThunderboltHALType7` / `AppleThunderboltNHIType7`（Thunderbolt 5 NHI 环形队列寄存器区）。
- **排除项（C）**：12 次报告中第三方 kext 列表为空；panic 时 `memoryPressure=false`、`compressorSize` 多次为 0、空闲页约 20–26 GB、无 swap 耗尽——**排除内存容量不足与第三方内核驱动**。
- **触发链（C）**：两次当日 panic（16:35、18:31）前约 10 分钟起，统一日志均出现 `AppleThunderboltIPTransmitter processTimeout - WARNING: out of logout retries, giving up` → `IOThunderboltXDomainService finalize network` → `ACIO was not powered off after 2 seconds in Dead-End state` → `checkForCableStateChange ... PHY off/on` 循环。最近 40 分钟实测 `Dead-End` **936 次**（ACIO1 636、ACIO0 298）、`out of logout retries` 1154 次、`ACIO FW IS READY` **1764 次**（约每秒 0.7 次固件重启）。内核在控制器断电/复位窗口读 NHI MMIO 寄存器收到 SLVERR 即触发 panic。
- **现场拓扑与对端（C）**：本机 macOS 网络服务 `Thunderbolt Bridge`（`bridge0`，手工 IP `10.251.247.1/28`，成员 `en2/en3/en4/en9`，仅 `en3` active，STP `root id 0:0:0:0:0:0`），桥 MAC 为异常值 `02:00:00:00:00:00`；雷电对端为 `unit-mac-02`（`192.168.77.200`，`bridge0`=`10.251.247.2/28`），对端已稳定 `up 2 days` 且最近 5 分钟 **0 次 Dead-End**。两端 `lsof -i` 在 `10.251.247.0/28` 上均**无任何业务 TCP 连接**（空闲雷电网桥）。
- **处置（工具已入库，待属主 sudo 执行）**：使用 `tools/fix-studio-01-thunderbolt-bridge-panic.sh` 关闭 `studio-01` 的 `Thunderbolt Bridge` 网络服务以切断 IP-over-Thunderbolt 登出超时与网桥流量（**不影响** `en0` 有线 LAN `192.168.77.202`、Wi-Fi 与 Tailscale）。脚本内置默认路由保护（默认路由走 `bridge0` 拒绝执行）、活动 TCP 连接保护（`10.251.247.x` 有 ESTABLISHED 连接须显式 `--force`）、备份与 15s 验收失败自动回滚：
  ```bash
  # 在 studio-01 上执行（或将脚本 scp 到该机后执行）：
  sudo bash fix-studio-01-thunderbolt-bridge-panic.sh
  # 回滚：
  sudo bash fix-studio-01-thunderbolt-bridge-panic.sh --rollback <输出中的备份目录>
  ```
- **闭环验收判据（U 待执行后实测）**：关闭后 5–10 分钟内 `log show --last 5m --style compact --predicate 'eventMessage CONTAINS[c] "Dead-End"' | wc -l` 降为 0（或显著下降且不再周期性出现 `FW IS READY`）；若关闭网络服务后 ACIO 仍持续 Dead-End，则为**物理层问题**（雷电线缆/接口接触不良或对端 PHY 协商异常），需属主现场重新插拔或更换雷电 5 线缆（只保留单条链路至 `unit-mac-02`）后再评估是否重开服务。`studio-01/panic` 告警仍按 24h 窗口自然消退，不改阈值。
- **持续发作实证（21:31:22，C）**：21:31:22 本机再次内核 panic（`panic-full-2026-12-31-213122.0002.panic`），`FAR=0x2a9fd0010` 与此前 12 次完全相同（累计 13 次同地址 LLC SLVERR + 1 次 Halt 超时），机器自动重启后 SSH 恢复。证明不关闭 Thunderbolt Bridge 就会继续周期性 panic。
- **前兆早警指标 `tb_ip_acio`（2026-12-31 新增，不改存量阈值）**：`probes.d/thunderbolt_acio.sh` 仅在 `bridge0` 为 UP 且绑定非 169.254 IPv4 时统计近 2 分钟 `ACIO FW IS READY` 次数（3s 封顶，超时整行不输出），否则输出 `0`。阈值 `[tb_ip_acio_fw_2m]` `warn=20` `crit=40`（正常 `unit-mac-02` 约 1 次/2m，panic 风暴约 90~110 次/2m；中枢 `mac-03` 桥未绑 IPv4 输出 0 不误报）。关闭 `Thunderbolt Bridge` 后指标归零并自动 resolve（T1 机器 crit 按路由推手机，冷却 600s）。中枢仓库经 `sync-fleet-repo.sh` 同步后下一轮采集自动生效。

- **联动保护**：`svc:omlx-studio-01` VIP 已于早前从故障反复的 `unit-mac-01` 摘除（§14.4），现由健康的 `unit-mac-02` 单后端承载，不受本机 panic 影响；`unit-mac-01` 上的 oMLX 负载在 panic 根除前不宜承接关键唯一后端角色。
- **2027-01-01 复发证据（19:24:30，C）**：当日 `02:25:43`、`05:09:11`、`05:14:41`、`05:25:06` 共 4 次之后，`19:24:30` 再次发生第 5 次 panic（`panic-full-2027-01-01-192430.0002.panic`），`panicString` 仍为 `LLC Bus error (SLVERR) ... FAR=0x2a9fd0010 ... cmd=0x18`（与 §15.3 同一 `acio1` NHI 寄存器偏移 `+0xD0010`），内核回溯 kext 栈为 `IOThunderboltFamily` / `AppleThunderboltNHI` / `AppleThunderboltIP`。`Thunderbolt Bridge` 仍为 `Enabled`、`bridge0` 仍桥接 4 个雷电接口（`en2/en3/en4/en9`）；19:25 实测桥接段无活动业务连接（`ESTABLISHED=0`），而 19:24–19:25 平静窗口近 2m `FW IS READY` 暂为 0（风暴间歇性发作，平静期不代表已根治）。已把 `origin/main` 的 `tools/fix-studio-01-thunderbolt-bridge-panic.sh` 免 sudo 预置到 `studio-01:/tmp/fix-tb-bridge.sh`（0755）并真机 `--dry-run` 通过（默认路由 `en0`、0 条桥网段连接），只待属主执行 `ssh -t studio-01 'sudo bash /tmp/fix-tb-bridge.sh'`（该机 `sudo` 需密码，助手不代跑）。
- **勘误与升级（19:34:37 第 6 次 panic 与持久路径，2027-01-01 19:41 C）**：
  - ① 上一条给出的 `/tmp/fix-tb-bridge.sh` 路径已因 19:34 重启被 macOS 清空（`/tmp` 非持久）——**勿再用 `/tmp` 命令**。现脚本已改放到持久家目录 **`studio-01:/Users/xiamingxing/fix-tb-bridge.sh`**（0755，重启后已实测 `--dry-run` 通过）。正确属主命令：**`ssh -t studio-01 'sudo bash /Users/xiamingxing/fix-tb-bridge.sh'`**（或人在机旁时执行 `sudo networksetup -setnetworkserviceenabled "Thunderbolt Bridge" off`）。对端 `unit-mac-02` 桥也为 Enabled 但 `up 3 days` 稳定未 panic，先不动对端。
  - ② 当日第 **6** 次 panic：`panic-full-2027-01-01-193437.0002.panic`（内核启动 `19:34:31`、panic `19:34:37`，距 `19:24:25` 上次启动仅 **10 分 12 秒**），同一 `FAR=0x2a9fd0010` LLC SLVERR；AM 已触发 `NodeRebooted{instance="studio-01"}`（info）与 `panic` / `tb_ip_acio`（均 `push-ok` 送达）。发作间隔已缩短到约 10 分钟量级。
  - ③ **实时风暴确认（`19:39–19:41` 用 `/usr/bin/log` 实测近 15 分钟）**：`ACIO FW IS READY` **631 次**、`Dead-End` **276 次**、`out of logout retries` **391 次**，`ACIO0` 与 `ACIO1` 固件每秒级交替重启，正在形成下一次 panic 窗口。
  - ④ **诊断坑（新 agent 必读）**：`studio-01` 默认登录 shell 为 **zsh**，SSH 单行里直接写 `log show` 会命中 zsh 内建 `log`（报 `zsh:log:1: too many arguments`），若配 `2>/dev/null` 会返回**假的 0 计数**。SSH 查系统日志必须写绝对路径 **`/usr/bin/log show ...`**，且不要盲吞 stderr。早警探针 `probes.d/thunderbolt_acio.sh` 由 `sh` 执行不受 zsh 内建影响，保持原样。
  - ⑤ **`unit-mac-04` 同类桥触发 ACIO1 风暴且直接冲击 2TB 模型外接盘（2027-01-01 19:45–19:50 新实证，C）**：用 `/usr/bin/log` 重查后发现 `unit-mac-04` 的 `bridge0` 虽无 IPv4（`inet` 未配置）但 `Thunderbolt Bridge` 网络服务同为 `Enabled`、4 个雷电口全桥入 `bridge0`，且近 15 分钟实测 `ACIO FW IS READY` **299 次（全在 `ACIO1`）**、`Dead-End` **162 次**、`disconnect` **298 次**、`AppleThunderboltIP processTimeout` **581 次**（即每约 30 秒一次总线重连）。该机 Bus 3 直连 **`ACASIS TB504 mini`（USB4 v2 / 80Gb/s 硬盘盒）**，其内 Lexar NM1090 PRO **2TB** 卷挂载于 **`/Volumes/Model`**，上面正跑着 `litellm`（venv 本身在 `/Volumes/Model/omlx/gateway/venv`）和两个 `oMLX` `mlx_lm.server`（23 个文件句柄打开），模型库与网关 Python 环境均在剧烈抖动的雷电链路上（当前 SMART Verified、未抓到真实磁盘 I/O error 行，但持续总线复位下卡死/崩溃风险极高）。另一块 `/Volumes/TimeMachine` 为 **USB** 机械盘且实测 `tmutil status` `Running=0`，不走该雷电链路。**早警盲区**：`probes.d/thunderbolt_acio.sh` 在桥无 IPv4 时直接输出 `0`，对该机 ACIO1 风暴完全不可见（为不改告警阈值口径，暂不改探针逻辑，先消除源头——关桥）。`unit-mac-04` 默认路由为 `en0`、桥网段 0 业务 TCP 连接，关闭 `Thunderbolt Bridge` 网络服务不影响 `en0`/Tailscale/外接盘的 PCIe 数据链路本身。已把脚本持久预置到 **`unit-mac-04:/Users/xiamingxing/fix-tb-bridge.sh`**（0755、真机 dry-run rc=0），待属主执行 `ssh -t unit-mac-04 'sudo bash /Users/xiamingxing/fix-tb-bridge.sh'`（与 `studio-01` 同时处置效果最佳）。
  - ⑥ **修复脚本 UTF-8 locale 兼容 bug（commit `52e7549`，C）**：原 `fix-studio-01-thunderbolt-bridge-panic.sh` 有 5 处未加花括号且紧邻非 ASCII 的变量展开（含回滚路径 `$prev（`/`$cur，`、前置检查 `$IFACE，` 与 `$estab（`），在 `unit-mac-04` 真机 UTF-8 locale 下 `$estab（` 实测报 `unbound variable` rc=127 退出（回滚路径若触发也会一并失败）；`studio-01` 早前 locale 未生效退回单字节故未暴露。已全部改为 `${VAR}` 花括号，附静态防回归测试 `test_no_unbraced_var_adjacent_to_non_ascii`（RED→GREEN）、`bridge_is_up` 改 `awk` 全读消除 `head -1` 管道关闭风险、末尾日志提示改为绝对路径 `/usr/bin/log`。修好后两台真机 `--dry-run` 均 `RC=0`，7 测试全过。
  - ⑦ **`unit-mac-04` 关桥后风暴仍持续 ⇒ 物理层问题（2027-01-02 08:4x CST 实测，C）**：属主已执行关闭（`Thunderbolt Bridge=Disabled`、`bridge0` flags 无 `UP`），但 `/usr/bin/log` 近 5 分钟仍有 `ACIO FW IS READY` **101 次**、`Dead-End` **83 次**（风暴域仍是 `ACIO1`，即直连 `TB504 mini` 硬盘盒的那条雷电链路）。按 §15.3「关网桥后仍 Dead-End = 物理层」判据成立：**需现场重新插拔该硬盘盒雷电线/换雷口或换雷电 5 线**。同期存储与服务仍健康：`/Volumes/Model`/`TimeMachine` 挂载正常、`litellm` 本地 health `200`、两个 `mlx_lm.server` 连续运行 >3 天未退出。注意 **studio-01 侧尚未执行关桥**，其 panic 循环仍在继续。

### 15.3b 单位 LAN 多点中断与告警链静默（2027-01-01 21:20– ，C/P）

- **现象（21:20 起实测，C）**：MBP 侧 ping 网关 `192.168.77.1`、PVE 宿主 `192.168.77.33`、`unit-mac-02/03/04`（200/202/203/204）全部 100% 丢包；Tailscale 侧 `genesis-obs-01`（`100.108.26.53`）SSH 超时、`tailscale ping` 无应答；`unit-net-01`（`100.127.82.84`）offline 40 分钟级；`studio-01`（`unit-mac-01`）tailscale 仍 active 但 sshd 连续 15 分钟+ 不应答、`up{instance="studio-01"}=0`。
- **影响面（C）**：① Prometheus 主 ① 采集正常但被监控端 down：`node-exporter-fleet` 18/23（down=`infra-ops-01`/`exec-host-01`/`infra-net-01`/`studio-01` + 已知硬断电 `compute-i9-01`）、`obs-stack-federation` 0/1（即 obs-01 掉线）；VPS/mac04/containers/exporters 全 up。② **告警链完全中断**：Alertmanager 与 `genesis-alert-sink`（`:9099/health`）均不可达（http=000），恢复前所有告警（含 studio-01 panic、i9 断电）**不会外发到手机**，重要状态需人工巡检。③ LXC 观测栈（Prom ②/AM/Loki/Grafana）整体掉线。
- **性质判定（P/H）**：多节点同时 ping 不通指向单位侧网络/供电/网关问题（非单机故障）；`studio-01` 的「tailscale 在线但 sshd 不应答」是独立疑点（可能是又一次 panic 后启动未完成或 Remote Login 未起），需现场确认。
- **恢复后验收清单（待执行）**：(1) 网关/交换/供电恢复后逐台 ping+SSH 验证；(2) `genesis-obs-01` 上 Prom ②/AM/Loki/Grafana 进程与 `obs-stack-federation` 回 up；(3) `genesis-alert-sink` `/health` 恢复并补观察看门狗 `send_alert_failed` 是否累计；(4) `studio-01` 确认最新 `.panic` 时间戳与 sshd 状态，并按 §15.3 关闭其 `Thunderbolt Bridge`；(5) `unit-mac-04` 关桥并复测 `ACIO FW IS READY` 归零；(6) 核对 24h SLO 窗口新增残留并更新预测。
- **演进（21:47 CST 追加，C）**：down 面扩大为 `node-exporter-fleet` **17/23**——新增 `unit-nas-01`（NAS，备份/归档核心）不可达，现有 down=`infra-net-01`/`unit-nas-01`/`exec-host-01`/`infra-ops-01`/`studio-01` + 已知 `compute-i9-01`（硬断电）；`genesis-obs-01` 在 DERP 上反复上下线（`rx=0`、last seen 抖动）。**正向验证**：21:58 CST `net-heal` 产生 `_alert status="send_failed"`（AM POST 失败如实记录），是 `0579a7f` 加固上线后首次在真实故障中生效——旧逻辑此处会谎报 `sent`；这也再次实测确认**告警外发在当前中断下完全不可达**。
- **恢复验收与韧性候选（2027-01-02 08:2x CST，C/P）**：内网逐步恢复后实测——`genesis-obs-01` 四个进程在跑、AM `http=200`、alert-sink `/health` `200`、`obs-stack-federation` 回 `up=1`；`net-heal` 08:18 CST 轮对 `infra-net-01`/`compute-i9-01` 发出 `_alert status="sent"`（`send_failed` 无新增，证明 AM 恢复后外发自动恢复）；AM active 7 条类别正常无洪水；`node-exporter-fleet` 21/23（仅剩 `infra-net-01`、`compute-i9-01` 待现场）。**遗留风险（P，待属主拍板）**：推送渠道无公网旁路，单位内网整体中断时关键告警会全静默（本次已实测）。候选旁路（成本由低到高）：① ntfy.sh（topic 即密钥、手机装 App，零部署，建议先 PoC）；② Bark（iPhone 设备 key，更快）；③ 现有 5 台 VPS 之一自建中转（可控性最高、需维护）。落地涉及 notify/alerts 配置改动，须属主批准后按最小清单执行；密钥不入仓不打印。



- **根因（C）**：`audit-tailscaled-health.sh --fleet` 首轮各节点 SSH 审计已是并行（约 40s），但 §0.90「`BackendState=Running` + `Online=False` 瞬态签名延时 30s 复测」放在**串行汇总循环**里逐节点执行。当飞鱼星网关周期重置控制面长轮询时（`unit-net-01`、`285h-01`、`infra-ops-01` 等命中 `Online=False`），4~6 个节点串行各睡 30s + 复测，把 `t0_audit` 拖到 **3m20s–3m42s**、整个 `cycle.sh` 拖到约 **7.5 分钟**，导致每 5 分钟一次的 cron 频繁触发 `skip: 上一轮 cycle 仍在运行`（21:35、21:45 实测均被跳过），推迟采集与告警重试。
- **修复（不改任何判据/阈值/文案计数口径）**：在汇总循环前先 `wait` 首轮全部完成，对所有命中瞬态签名的节点**并行**执行一次 `sleep 30` 延时复测并落盘 `.rc2`，汇总循环只读取预跑结果与退出码。输出顺序仍严格按 `T0_NODES` 名单顺序；`TRANSIENT`/`UNKNOWN`/`FAILED` 判定与「过半 UNKNOWN 判观测面失效」规则原样保留。`tests/test_audit_tailscaled_parallel.py` 锁定并行墙钟（4×3s sleep 实测 <8.5s 远低于串行 12s）与三种判定分支。
- **基线**：修复前 `--fleet` 实测约 200–220s；修复后预期为「首轮 max + 30s + 复测 max」≈ 70–100s，单轮 `cycle.sh` 回到 5 分钟预算内。

### 15.5 直连长轮询约 120s 重置节点切回控制面代理的标准工具（2026-12-31）

- **判据（C）**：部分 Linux 节点在 `90-direct-clean.conf` 直连模式下 `BackendState=Running` 但 `Online=False`，journal 每约 110–120s 出现 `control: map response long-poll timed out!` / `read tcp ...192.200.0.x:443: read: connection reset by peer`，`Health` 报 `Tailscale hasn't received a network map ... in 2m..s`（数据面 DERP 仍工作，`tailscale ping` 可走 DERP 但后台标 `offline`）。`fleet-svc-b` 灰度实测切回 `http://192.168.77.10:17890`（`ts-controlplane-proxy`，上游已修复为 `unit-net-01` `192.168.77.237:7890`）后 20/60/125/155s 全部 `Online=True Health=[]`。
- **标准工具**：`tools/restore-linux-tailscaled-cp-proxy.sh`（`sudo bash ...`，支持 `--dry-run` 与 `--rollback <备份目录>`）：
  1. 预检本机经该代理访问 `https://controlplane.tailscale.com/key` 必须 HTTP 200，否则不改任何文件直接退出（注意：curl 的 `--noproxy '*'` 会连 `-x` 显式代理一并绕过导致误测直连，预检必须用 `env -u` 清代理环境变量 + `--noproxy ""` + `-x`，已有回归测试锁定）；
  2. 备份 `tailscaled.service.d/*.conf` 到 `/var/backups/tailscale-cp-proxy-<UTC>`，写入 `40-http-controlplane-proxy.conf`（含 `NO_PROXY` 本机/内网/tailnet 段）并将 `90-direct-clean.conf` 移入备份目录 `moved/`；
  3. 重启 `tailscaled` 后按 `20 60 125 155` 秒（跨过 120s 长轮询失败窗口）`Running + Online=true + Health=[]` 验收：`BackendState` 为 `Starting`（拉取初始 netmap 的正常中间态）只记软观察不中断；`BackendState` 非 `Running/Starting` 或 `Health` 非空（且非 Starting）立即判败并**自动回滚**；`Health=[]` 下的 `Online` 瞬时值抖动在 `t < steady-after`（默认 100s，重启初始收敛期）只记录不判败，**`t >= steady-after` 的稳态采样点必须全部健康**且非空（确保跨过 120s 长轮询窗口后持续在线）。
- **注意**：`unit-mac-01`（macOS）不适用本工具；`unit-net-01` 自身若需执行，须先确认其经 `.10` 代理预检 200（其上游 `192.168.77.237:7890` 就在本机）。

### 15.5.1 `exec-host-01` 代理上游切换为 `fleet-svc-b` LAN 直连出口（2026-12-31 深夜，C/H）

- **背景（C）**：`ts-controlplane-proxy`（`192.168.77.10:17890`）原 HTTP 上游为 `192.168.77.237:7890`（`unit-net-01` mihomo）。mihomo 实时规则实测 `DomainSuffix(tailscale.com) -> DIRECT`，即控制面流量仍从 `unit-net-01` 本机直连出去；而 `unit-net-01`（`.237`）出向公网存在间歇性整片 SYN 丢包窗口（同期连外部代理节点也大面积超时），导致 `.10` 代理 `/key` 一度 1/12 成功，`.10` tailscaled `Online=False`、MBP 抓 `.10:9100` 超时。同网段 `fleet-svc-b`（`192.168.77.208`）直连公网健康（百度/控制面连接 25–170ms）。本机直连 SOCKS `17893` 实测 0/12 不可用。
- **结构**：在 `fleet-svc-b`（`192.168.77.208`）安装仓内白名单脚本为 `/usr/local/bin/ts_controlplane_upstream.py`，运行 systemd 服务 `ts-controlplane-upstream-lan.service`（源文件 `hosts/fleet-svc-b/systemd/ts-controlplane-upstream-lan.service`），绑定 LAN `192.168.77.208:17894` + 回环、`--quiet-allow`、默认控制面直连优先（`direct_first`）、严格白名单（非白名单目标 403，不是开放代理）。`.10` 新增 `50-http-upstream-fleet-svc-b.conf`（`ExecStart=` 清空后指 `--http-upstream 192.168.77.208:17894`），删除该 drop-in 并 `daemon-reload` + 重启 `ts-controlplane-proxy` 即回滚到 `40-` 原配置。
- **已上线实测结果（C）**：① `.10` 经 `.208:17894` 代理与本地 `127.0.0.1:17890` 各 12/12 返回 200（真实代理均值 0.566s），`.10` tailscaled 20/60/125/155s 全 `Online=True Health=[]`（relay 稳定 `tencent-light`），MBP 抓 `.10` tailnet `9100` 恢复 200 且 Prometheus `exec-host-01 up=1`。② 修复 `restore-linux-tailscaled-cp-proxy.sh` 预检 `curl --noproxy '*'` 绕过 `-x` 的 bug（commit `cadeb9a0`）后，`unit-net-01` 用 `--proxy http://192.168.77.208:17894` 切换四点全 PASS（切换前 `Online=False` 带 2 条 Health，切换后全绿）；`mac-03` 视角 `unit-net-01` `active`，`svc:alerts` VIP 从超时恢复为 23ms 返回（404=服务在应答）。③ MBP Prometheus 全舰队 `up` 恢复 **32/32**（`down=[]`）。台账 `CHG-20261231T155903Z-*`。

### 15.5.2b `exec-host-01` 代理上游切回 net-01 land-proxy，整批节点恢复（2027-01-02，C）

- **背景（C）**：2027-01-01 内网中断后 `.10`（`exec-host-01`）的 `ts-controlplane-proxy` 生效 drop-in 为 `50-http-upstream-fleet-svc-b.conf`（`--http-upstream 192.168.77.208:17894`），而 `.208` 自身出外网在 01-01 晚失败（DNS/TCP 全断、本机 SOCKS `17891/17892` 无人监听）；于是经 `.10:17890` 出控制面的一整批单位节点在 `2027-01-02T04:18:27Z` 同一时刻 `Online=false`（18 台，含 obs-01/nas/bot-*/hv-* 等，多数机器本地正常）。
- **授权变更（属主回「C」批准，一步可回滚）**：备份 `/etc/systemd/system/ts-controlplane-proxy.service.d/50-http-upstream-fleet-svc-b.conf` 到 `/var/backups/ts-cp-proxy-c-fix-20270102T083917Z/` 后将该文件移开（保留原文件于备份目录），使既有的 `40-http-upstream-net01.conf`（`--http-upstream 192.168.77.237:7890 --upstream 127.0.0.1:17893 --no-controlplane-direct-first`）生效；`daemon-reload && restart ts-controlplane-proxy.service`。回滚：把 `50-` 移回 + reload/restart。
- **验收（C）**：重启后 e2e（`-x http://127.0.0.1:17890 https://controlplane.tailscale.com/key`）由 **000 → 200**；journal 大量 `[ALLOW] ... via=http://192.168.77.237:7890`；尾网 offline **18 → 11**，抽查 nas/bot-01/02/08/hv-02 **SSH 全部正常**（剩余为 Online 标记滞后，长轮询一轮后转 true）。台账 `CHG-20270102T084228Z-1b5deab8`。
- **说明**：这与 §15.5.5（net-01 tailscaled 改走本机 land-proxy）同源——以「可用出口」替代坏上游；后续若再遇 `.208` 故障，优先复用本节路径而非等待 `.208` 修复。

### 15.5.2c `doc-backup` ai-history 挂起与 NAS sshd 劣化（2027-01-02，C；含后续清理与旁路打通记录）

- **现象（C）**：01-01 内网中断导致当轮 `doc-backup`（LaunchAgent `com.fleetops.doc-backup-run`，每日 04:35）三段全失败：`unit-nas-01:18730 rsync daemon 未就绪`；nas 恢复后 01-02 补跑，`documents` 段成功（snapshot `20270102T061552Z`），但 **`ai-history` 段的一个 rsync 挂起 1.5h+**（MBP PID，CPU 0%，经本地转发 `127.0.0.1:18731` → NAS `18730`），同期 **NAS sshd 反复「Connection timed out during banner exchange」**、负载 ~3.2。`conf` 段仍停留旧 error。
- **定性（C）**：非脚本缺陷——NAS 会话/负载异常使已建立的 rsync 通道停滞；按红线不 kill 该进程、不重启 nas，待属主现场或授权清理后重跑 `doc-backup run`（CLI 支持 `run/status/archive-verify`）。
- **同批 failed LaunchAgent 定性（01-02 task-audit 报告，C）**：① `com.work-agent.pve-audit-role`（每 6h）多数轮 PASS，退出 1 出现在被审计节点不可达时 `status=CHECK_REQUIRED` 的设计语义（非故障）；② `com.local.magpie-weekly-review`（每日 09:05）日志正文完整，退出 1 为注意项级（含「风暴掐除 guard_killed 1 次」记录）；③ `com.fleetops.doc-backup-run` 即本节，唯一真实失败项。
- **LAN 侧处置（2027-01-02 17:3x CST，属主授权「授权清理」，C）**：经 mac-04 LAN 跳板从 `xiamingxing@192.168.77.235` 登录 NAS——LAN 侧 sshd 正常（负载低于 tailscale 视角）；查明所谓「3 个重复 rsync daemon」实为 **1 主守护（PID 1607440，监听 `0.0.0.0:18730`）+ 2 个挂起连接的 worker**（同一 ESTABLISHED 会话 `100.78.228.91:18730 ← 100.68.80.44:61079`，对应挂起的 ai-history 传输）。`kill -TERM` 清理两个 worker（1651818/1651845），保留主守护；随后 NAS 负载回落至 ~3.5。MBP↔NAS 的 tailscale 通道仍劣化时，可优先走该 LAN 路径（或重跑 `doc-backup run`）。
- **公网告警旁路打通（2027-01-02 17:38 CST，C）**：属主提供 Bark key 并放于 `~/.config/fleet-ops/bark.key`（600），`push_dual.sh` 端到端自检 **`NTFY_ACCEPTED BARK_ACCEPTED`**（ntfy 内网归档 + Bark APNs 到人）双通道可用；net-heal 在 AM POST 失败时自动走该旁路的代码已由其他轨落位生产树（`fleet-net-heal.sh` 与 main 字节一致，手册 §15.5.2 旁路条）。密钥不入仓、不回显。
- **慢通道量化与暂停策略（2027-01-02 17:4x–19:5x CST，C）**：补跑中实测 `ai-history` 经 tailscale→hv-04 中继的传输速率约 **130 KB/s**（12 分钟仅写入 92MB；快照 `20270102T114742Z`），据此剩余 ~20GB 需数十小时——判定等待不可行，已按属主「A」终止该轮（保留 `.rsync-partial` 供续传）。期间已实施**瘦身配置**：`~/.config/fleet-ops/doc-backup.toml` 的 `ai-history.excludes` 增加可再生项（`antigravity-cli/`、`extensions/`、`worktrees/`、`packages/`、`plugins/`、`cache/`、`transcripts/`，原文件备份于 `tool-backups/doc-backup.toml.before-slim-*`）；但量化后明确大头仍是核心数据（`.codex/sessions` 8.6G + `thread_history_1.sqlite` 5.8G、`.claude/projects` 等），**瘦身后总量仅 31G→~24G，不足以根治慢通道**。**结论**：`ai-history/conf` 两段的现实解是「MBP 接回单位 LAN 后由脚本 LAN 直连执行」（脚本已内建 LAN 探测→NAS `192.168.77.235` 与 hv-04 中继两条路径）；LAN 未通时其余通道均会复现此类慢速挂起。

### 15.5.2d `unit-hv-03` tailscaled 掉线经 LAN 修复；「Online=false」标记与实况分离（2027-01-02 晚，C）

- **发现（C）**：LAN 侧探测矩阵（mac-04 跳板 ping/TCP）显示 hv-03（`.35`）、hv-04（`.34`）其实 **LAN 全通**，NAS `.235`/网关 `.1` 也在线；但 tailscale 的 `Online=false` 标记把它们与 nas/net-01/studio-01 一并标为 offline——**该标记与控制面长轮询滞后有关，不能作为可达性判据**（实测 SSH：nas OK、net-01 曾通后抖动、studio-01 sshd banner 超时）。
- **hv-03 修复（C）**：经 mac-04 LAN 跳板登录，其 tailscaled 为 `NoState / logged out`（`fetch control key: ... EOF`）；对照 hv-04 的健康配置（`90-direct-clean.conf` 清空代理=直连）——把 hv-03 的 `40-http-controlplane-proxy.conf`（指向 `.10:17890`）改名禁用（保留为 `40-...conf.disabled-20270102T133933Z`），重启 tailscaled → **`BackendState=Running`、`Health=[]`**（恢复在线）。回滚：把该文件改回原名 + reload/restart。
- **hv-04**：无需处置，`Running Health=[]` 自行健康。
- **遗留**：`studio-01` 仍 ICMP DOWN + TCP22 closed（需现场）；`hv-03` 直连模式依赖其直连出网质量（若再劣化可参照 §15.5.1/§十五 的标准工具切换代理）。

### 15.5.3 云 VPS 公网关键端口 TCP 存活监控接入（2027-01-01 上午，C）

- **缺口背景**：盘点发现 `fleet_service_up` 仅覆盖 42 个服务，`tencent-sv`、`hk-vm`、`tencent-light-01`（主力 DERP）、`aly`、`bj-aly` 等承载 DERP/SSH 隧道的 VPS 公网服务面未纳入服务探测；同时各 VPS 主机 `node_exporter` 未纳管，直接抓 tailnet `100.x:8443/9100` 受 ACL/nftables 来源限制。
- **实测前置**：MBP（家侧）经**公网 IP** 直连各 VPS 端口实测：`tencent-sv`/`hk-vm`/`tencent-light-01`/`aly`/`tencent-sh` 的公网 `8443` 全部 TCP 秒通；`bj-aly`（`39.105.203.11`）公网 `8443` 不通但 `22` 通。
- **落账与生效**：在 `config/tailscale-service-registry.toml` 新增 6 条 `expose="native"`、`health_path="/"`（纯 TCP 探测，避免明文 HTTP 打 TLS 假失败）、无 `vip` 的条目：`derp-tencent-sv-pub`、`derp-hk-vm-pub`、`derp-tencent-light-01-pub`、`derp-aly-pub`、`derp-tencent-sh-pub`、`ssh-bj-aly-pub`。`expose="native"` 只被直连探测，`tailscale_vip_reconcile`/`serve_guard` 不会对其下发 `serve`，零防火墙/ACL 变更。同步原子追加到运行中 `fleet_service_probe` 读取的注册表文件（未动其它本地未提交条目），等其自然 60s 刷新周期生效。
- **实测结果**：`fleet_service_up` 总数由 42 升至 48，6 条新序列值全部为 `1`；Prometheus `job="fleet-service-probe"` 目标 `up=1`。`fleet_service_probe.py` 同时支持环境变量 `FLEET_SERVICE_REGISTRY` 覆盖注册表路径（默认路径不变）。远端主机 CPU/内存/磁盘级监控仍待属主授权后以「exporter 绑回环 + SSH 隧道转发」补齐。
- **事实订正与暴露面提示（同日 09:20 SSH 实证，C）**：更正 §15.5.3 背景段「各 VPS 主机 node_exporter 未纳管/未运行」的笼统表述——`tencent-sv`、`tencent-sh`、`bj-aly`、`hk-vm` 四台 VPS 上的 systemd 单元均为 `node_exporter.service`（下划线命名，非标准 `node-exporter`/`prometheus-node-exporter` 名）且全部实测 **`active` + `enabled`（开机自启正常）**，仅未被纳入 `node-fleet.json` 抓取清单；其本机 nftables 对 `tailscale0` 为 accept 直通，MBP 经 tailnet `100.x:9100` 抓不到**纯因 Tailscale ACL 未放行这些目标 9100**，非本机防火墙或服务未跑（`aly` 确实 tailscaled 与 exporter 均未跑，单独属实）。**安全暴露面提示**：`hk-vm` 公网 `143.203.52.36:9100` 当前对公网无鉴权开放（云安全组放行），本次接入后已自动被 `FleetTargetDown`（按 job 匹配）与 `net-heal` 覆盖；建议后续由属主决定是否在 Tailscale ACL 放行 MBP→相关 VPS 的 9100（若放行，Prometheus 可改回 tailnet IP 抓取），并将云安全组 9100 收敛来源或关闭公网 9100，消除无鉴权指标公网暴露。红线未改任何 ACL/防火墙/阈值。
- **补充（同日 09:02，C）**：SSH 只读核查发现 `hk-vm`、`tencent-sv`、`tencent-sh`、`bj-aly` 等 VPS 其实已运行 `node_exporter`（监听 `:9100`），只是未入抓取清单且 tailnet 9100 被 ACL/安全组拦截；其中 `hk-vm` 公网 `143.203.52.36:9100` 从 MBP 实测直接 200。已将 `hk-vm` 公网地址按仓库 VPS 惯例记入 `hosts.toml` 的 `lan_ip` 字段（commit `73b36c99`），并在 Prometheus 策展 `file_sd/node-fleet.json` 中加入 `hk-vm`（`143.203.52.36:9100`，`job=node-exporter-fleet`），1 分钟热加载实测 `up{instance="hk-vm"}=1`、`node_load1` 入库（`node-exporter-fleet` `up==1` 由 23 升至 24，总目标 25、唯一 `up=0` 为硬断电 i9）。同时修复 `fleet-targets-drift.sh` 行首正则未兼容 TOML 缩进字段导致漏读 `lan_ip` 的 bug（commit `cd6683d5`）。其余 VPS（公网 9100 被安全组拦、tailnet 9100 需 ACL 放行）及 `.205`/`.208` 主机指标仍未覆盖，不强行改防火墙/ACL。另核实 `aly`（`47.253.89.56`）本机 tailscaled 未运行，tailnet 中的 `cloud-vps-05`（`100.103.168.72`）为 12-22 起离线的陈旧节点，故 `aly` 的 `tailnet_ip` 保持空不填。
- **控制面 SOCKS 隧道间歇断连定位（同日 09:19 实证，C/H）**：`.10` 开启 `node_systemd_service_restart_total` 后实测三条隧道累计重启计数为 `17891(sv)=206`、`17892(hk)=198`、`17893(wg-hk)=75`；查近 1h journal 发现走公网直连（经 `192.168.77.1` 移动 5G 出口）的 `sv` 与 `hk` 在 `08:45:50` **同一秒**报 `Connection reset by peer`（另于 `09:04:09`、`09:12:42` 断开），30s 后由 systemd 自动重连成功；而走 tailnet 层的 `wg-hk`（连 `100.102.71.17`）近 1h **0 断连**。服务端 `tencent-sv` 的 `sshd` 自 11 月起 `NRestarts=0`、无 OOM、无主动 kill 会话记录，且重连来源 IP 均为移动出口 `117.136.38.29`——高置信（H）指向移动 5G NAT/CPE 对长 TCP 会话的中间重置（非 VPS sshd 故障）。当前 `ts-controlplane-proxy` 已配 4 路上行并行竞速且单路断连可自动转移，无需改拓扑；观测隧道抖动请用 `increase(node_systemd_service_restart_total{instance="exec-host-01"}[1h])`（看增量，勿用累计值直接告警）。

### 15.5.3d MBP 干净生产运行时仓 `runtime-repo`（2027-01-01，C）

- **背景**：MBP 开发工作树 `~/Project/fleet-ops` 存在本地分叉提交与多会话在途未提交改动，`sync-fleet-repo.sh` 按 G2 安全门禁拒绝快进；而本机部分工具仍指向工作树路径。为提供不受开发工作区污染的干净运行时副本，建立 `~/.local/share/fleet-ops/runtime-repo`（独立 clone，跟踪 `origin/main`），官方同步器在其上 `--dry-run` 与实跑均返回 `in-sync`。
- **自动保鲜**：已挂 MBP cron `7,37 * * * *`（带注释 `# fleetops-runtime-repo-sync`，与中枢 0/30 同步错峰），调用官方 `sync-fleet-repo.sh --repo <runtime-repo>`（含 G1–G7 门禁、G4 写前备份、G6 仅 `--ff-only`、G7 派生自检不过自动回滚），行内显式注入本机回环 `http_proxy`/`https_proxy=http://127.0.0.1:7890`（实测无代理变量的最小 cron 环境直连 GitHub fetch 不稳会被同步器判 `remote unreachable` 跳过，加回环代理后最小环境连续实测均 2s 返回 `synced`/`in-sync`），日志写 `~/.local/state/fleet-ops/runtime-repo-sync.log`；crontab 变更前备份在 `~/.local/share/fleet-ops/tool-backups/crontab-before-rt-sync-*`。
- **当前用途**：供只读核对工具、人工干净环境验证与后续逐步解耦使用；未擅自改动现有 17 个 LaunchAgent 的执行路径（因其中部分脚本在工作树仍有真在途未回写改动）。

### 15.5.3c 安全维护窗口工具 `MaintenanceMode`（2027-01-01，C）

- **已有 AM 抑制底座**：Alertmanager `inhibit_rules` 第 5 条定义了源告警 `alertname="MaintenanceMode"` 抑制 `alertname=~".+"` 全部告警（AM 内建跳过相同 fingerprint 自抑制），本工具只发带 `alertname="MaintenanceMode"` 的标记告警触发该既有规则，不改 AM 配置与阈值。
- **工具 `tools/maintenance_window.py`**（凭据读 `~/.config/genesis/prometheus-am.*` 0600 文件、禁用环境代理、不打印密钥）：
  - 只读查看当前维护标记：`python3 tools/maintenance_window.py --status`（2027-01-01 实测返回 `ok=true, active_maintenance_count=0`）。
  - 开启维护窗口（**默认 dry-run 只打印 payload 不发请求**；确认后加 `--apply`）：`python3 tools/maintenance_window.py --duration 30m --apply`。**强制带 `endsAt` 到期自动恢复告警**，时长限 5m–240m，超 4h 需显式 `--allow-long`，最短不得小于 5m。
  - 提前结束维护：`python3 tools/maintenance_window.py --end --apply`。
- **注意**：维护窗口生效期间全部告警被抑制，真实故障也不会通知，因此只开完成维护所需的短时长；本工具只被人工显式调用，未接入任何自动周期任务，不会自行开启维护窗口。

### 15.5.3b 告警规则文件版本化快照与漂移核对（2027-01-01，C）

- **背景（C）**：线上主 Prometheus 的 `rule_files` 指向 `/Users/xiamingxing/monitoring/prometheus-fleet/rules/*.rules.yml`（4 个文件、5 个 groups，`reloadConfigSuccess=True`），此前这些核心告警规则（`FleetTargetDown`、`SLO_*`、`NodeDisk*` 等）仅存于 MBP 本地磁盘，仓内无版本化副本；`*.bak` 后缀文件不匹配 `*.rules.yml` 通配不会被加载。
- **SSOT 落地**：4 个现役 `.rules.yml` 原样字节入库到 `deploy/prometheus-rules/`（附 `README.md` 回写/SIGHUP 热重载纪律；本实例未启用 `--web.enable-lifecycle`）。配套只读核对工具 `tools/prometheus_rules_drift.py` 与 CI 测试 `tests/test_prometheus_rules_snapshot.py`（校验 YAML 结构、规则名全局唯一、哈希一致/缺失/多出漂移检出）。
- **当前核对结果**：`python3 tools/prometheus_rules_drift.py` 实测 `{"ok": true, "snapshot_count": 4, "live_count": 4, "issues": []}`，未改动线上任何规则或阈值。
- **AM 策略漂移纳入 30 分钟自动巡检（2027-01-01，C）**：`fleet-task-audit.sh` 在既有「告警规则与主配置快照漂移」检查后新增 `alertmanager_policy_drift.py` 块（经 AM `/api/v2/status` 的 `config.original` 脱敏配置与 `deploy/alertmanager-config/alertmanager.snapshot.yml` 逐字节比对并拒绝非 `<secret>` 明文 url），输出 `Alertmanager 策略快照漂移: ✅/⚠️` 文本行（只报告不处置，`task-audit.sh` 退出码恒为 0）。共享工作树 `tools/alertmanager_policy_drift.py` 与快照已同步至与 `origin/main` 一致。

### 15.5.4 `guard-watchdog` 告警发送 URL 路径错误导致全部告警被 404 静默吞掉（2027-01-01 修复，C）

- **根因（零副作用探针实锤）**：`tools/fleet-guard-watchdog.sh` 的 `send_alert` 原目标地址为 `http://genesis-alert-sink.starling-lungfish.ts.net:9099/`（路径 `/`），而 `sink.py` 只接受 `/alert` 或 `/alerts`（POST `/` 返回 **404**，不写审计文件也不转发）。实测用非法 JSON 探针验证：`POST /` → `http=404`（空 body），`POST /alert` → `http=400 invalid json`（进入路由校验但拒绝落盘，零污染）。由于 curl 未加状态码判定，HTTP 404 下 `curl` 退出码仍为 0，脚本 `&& emit ... "alert":"sent"` 一直把「发送失败」写成「已发送」——**历史所有 `GuardWatchdogStale` 告警均在此被 404 吞掉，从未到达告警网关或手机推送**。
- **顺带确认的事实**：告警网关 `alert_gateway.py` 的 `OBS_PUSH_ENABLED=1` 与 `OBS_PUSH_URL` 实测处于开启状态，`push.py` 不按 severity 过滤且网关 `do_POST` 无去重冷却——一旦修好 URL，未做收敛的告警会真实推到手机。正因先做了 `scripts-drift`（仅 `drifted` 报警）与 `i9-forensics-health`（`i9-unreachable` 不重复报警）的语义收敛，本次修复通道后才不会产生派生告警刷屏。
- **修复内容**：默认 sink 地址改为 `http://genesis-alert-sink.starling-lungfish.ts.net:9099/alert`（支持 `GW_SINK_URL` 覆盖）；curl 加 `--noproxy '*'` 与 `-w '%{http_code}'` 显式捕获 HTTP 状态码，**只有 `rc=0` 且 HTTP 2xx 才记录 `"alert":"sent"`**，否则记录 `"alert":"failed"`（含 `http_code`/`rc`）并 `logger` 报错。同时 `summary` 文案按 `sem_ok` 区分「回执结果异常」与「检查未通过/超龄未产出」（改用 `python3 json.dumps` 防引号注入），并避免双引号内 `$name` 紧邻全角中文括号导致 bash 变量名吞字节触发 `unbound variable`（统一用 `${name}`）。
- **验证**：本地 35 个单测 + shellcheck 零告警通过；用本地真实 HTTP 服务模拟 sink（只收 `/alert`）实测：`/alert` 200 时记录 `sent` 且服务端收到合法 JSON，`/` 404 时记录 `failed` 且 `/alert` 处理器零调用。
- **重发节流安全闸（同日补充，已上线实测）**：因该通道绕过 Alertmanager 的 `repeat_interval` 直接进推送网关，`send_alert` 增加按告警 `instance`（即守护名）维度的本地重发冷却，默认 **3600s**（`GW_NOTIFY_COOLDOWN_SEC` 可调），冷却记录默认存 `${GW_STATE}.notify-cooldown`（可用 `GW_NOTIFY_COOLDOWN_FILE` 覆盖）。规则：**仅 HTTP 2xx 确认送达后才写入上次发送时间**，冷却期内重发只记 `"alert":"cooldown_skip"` 且不发 HTTP、不计入 `send_alert_failed`；**发送失败（404/超时）绝不写冷却**，下一轮（10 分钟）立即重试防漏报；冷却文件损坏时 fail-open 发送不吞告警。已用真实本地 HTTP 服务验证连续 3 轮告警服务端仅收到 1 次 POST。

### 15.5.2 控制面代理秒级停机修复与 `50-` 多路径上行竞速（2027-01-01 早晨，C）

- **凌晨事件（C）**：01-01 `03:11`–`05:00` `.10` 本机直连公网出站中断（watchdog 测 `http://223.5.5.5/` 为 `HTTP 000`，05:00 后恢复 `404`），`.10` 代理 e2e 连续失败 48 次（期间三条 SSH 隧道 `17891/17892/17893` 多次端口未监听）；同期 `compute-i9-01`（i9）于 `03:20:43` 硬断电离线（journal 无 oops 戛然而止、ARP incomplete、WoL 未唤醒，待属主现场查电开机），`studio-01` 于 `05:25:01` 再次 panic 重启。i9 与网关出口同窗口中断、且来电后 i9 不自启，指向办公网局部供电/插排或上联 CPE 异常（H，待现场确认）。05:01:36 `ts-proxy-watchdog` 重启代理时，systemd 记录 **`Failed with result 'timeout'`**（5s 未退出被 SIGKILL，05:00:30 前后全远端 target 同秒 `up=0` 约 30–60s）。
- **根因代码缺陷（C，已本地正负对照复现）**：`ts_controlplane_proxy.py` 原 `main()` 用 `asyncio.run(_serve())`。当默认 `ThreadPoolExecutor` 中存在阻塞的 DNS `getaddrinfo` 等任务时，`asyncio.run()` 内置的 `Runner.close()` → `loop.shutdown_default_executor()` 会**无界等待线程池任务完成**，导致停机清理完成后进程仍卡死直至 systemd 超时 SIGKILL。本地测试模拟默认 executor 卡 30s 线程 + 活跃长连接，旧版收到 SIGTERM 后卡满 5s 被 `kill -9`（`rc=-9`）。
- **修复（C）**：改为显式 `loop.run_until_complete(_serve())`，停机 `shutdown_servers(..., timeout=1.5)` 完成后 flush stdout/stderr 并直接 `os._exit(0)`（跳过 `loop.close()` / `shutdown_default_executor`）。同一测试下新版 **<0.5s 以退出码 0 干净退出**。
- **上行冗余收敛（C）**：线上此前 5 个 drop-in 层层覆盖（`10/20/30/40/50`），`50-` 生效参数只剩 `--http-upstream 192.168.77.208:17894 --upstream 127.0.0.1:17893`（单条当时未监听的 WG 隧道），闲置了已恢复健康的 `17891`(tencent-sv)/`17892`(hk-vm)。现 `50-http-upstream-fleet-svc-b.conf`（已落账仓内同路径）收敛为：`--http-upstream 192.168.77.208:17894 --upstream 127.0.0.1:17891 --upstream 127.0.0.1:17892 --upstream 127.0.0.1:17893 --no-controlplane-direct-first --quiet-allow`（4 路并行竞速 + 直连最后兜底，去掉 `--no-direct-fallback` 语义不变因原本未带）。回滚：恢复备份的原 `50-` 文件（或删 `50-` 回 `40-`）后 `daemon-reload` + `restart ts-controlplane-proxy`。
- **同步升级**：`.10` 原线上 `/usr/local/bin/ts_controlplane_proxy.py` 为旧版（不支持 `--quiet-allow`），本次与 `.208` 的 `/usr/local/bin/ts_controlplane_upstream.py` 一并原子升级至同一新版（先备份 `/var/backups/ts-cp-proxy-sigexit-<UTC>/`）。
- **线上实测验收（C，commit `706323f5`）**：两台脚本 SHA256 均为 `d02852ae43e4bd9c9bf67219ee0551a432bc95cf117413542126681d07e3411d`；`.208` 重启干净 `Stopped→Started` 无 timeout、e2e `302`（0.53s）。`.10` 连续两次手动 `systemctl restart` 命令耗时 **40ms / 12ms**，均在 2s 内 e2e 恢复 `302`，journal 无任何 `timeout`/`Failed`；tailscaled `BackendState=Running`，`17890` 双地址正常监听；切换后 MBP Prometheus `up` 保持 `31/32`（唯一 `down` 为硬断电待现场开机的 `compute-i9-01`）。备份：`.10` `/var/backups/ts-cp-proxy-sigexit-20270101T003411Z`（含一键 `rollback.sh`）、`.208` `/var/backups/ts-cp-upstream-sigexit-*`。

### 15.5.5 `unit-net-01` tailscaled 上游切回本机 land-proxy（2027-01-02，C）

- **背景（C）**：§15.5.1 将 `unit-net-01` 的 tailscaled 控制面代理指向 `fleet-svc-b` 的 `192.168.77.208:17894`；2027-01-01 21:20 单位内网中断期间 `.208` 自身出外网失败（journal 对 `derp*.tailscale.com:443`/`controlplane.tailscale.com` 全部 `TimeoutError`、伴随 DNS `Temporary failure in name resolution`；本机直连 controlplane=000），导致经它代理的 net-01 tailscaled 拉不到控制密钥 → `logged out / NoState`、从 tailnet 消失 4h+（机器本身未关机，sshd/9210/9443 正常，LAN 与 tailnet SSH 均可经 LAN 跳板直达）。
- **授权变更（属主回「A」批准，可回滚）**：备份 `/etc/systemd/system/tailscaled.service.d/40-http-controlplane-proxy.conf` 到 `/var/backups/tailscale-cp-proxy-20270102T054324Z/`，把 `HTTP_PROXY/HTTPS_PROXY` 由 `http://192.168.77.208:17894` 改为 **`http://127.0.0.1:7890`**（本机常驻 land-proxy mihomo，实测 controlplane=200、DERP probe=200），`NO_PROXY` 原样保留；`daemon-reload && restart tailscaled`。回滚：还原备份文件 + reload/restart。
- **验收（C）**：`BackendState=Running`、`Health=[]`；MBP 侧 `tailscale ping unit-net-01` 经 DERP(tok) 通（约 300ms，时通时断为该中继现状）；tailnet SSH 可用；`svc:alerts` VIP 恢复应答——注意 **serve 配置的是 `http://` 而非 https**（`tailscale serve status` 显示 `http://alerts.starling-lungfish.ts.net (svc:alerts) |-- / proxy http://127.0.0.1:9210`），正确探针为 `curl http://alerts.starling-lungfish.ts.net/`（返回 404=服务在应答；`/alert` 为写入路径，POST 无 body 得 400 属预期）；`ops-https`(:9443) 服务在跑。台账 `CHG-20270102T05xxxxZ-*`。
- **遗留**：`.208`（fleet-svc-b）自身出外网仍断（网关 `192.168.77.1` 不响应 ICMP、TCP 出站超时，DNS 已恢复；其本机 `17891/17892` SOCKS 上行无进程监听）——仍指向 `.208:17894` 的其他消费者会同样掉线，需要修 `.208`（候选：给其代理配一条可用上行如 `.237:7890`）。
- **`.208` 后续复核（2027-01-02 20:4x CST，C）**：该行候选方案**实测无效并已回滚**——配 `--http-upstream http://192.168.77.237:7890` 并重启后 e2e 仍 000；诊断发现 `.208` **本机 curl 直连 controlplane=200**、DNS/fd 均正常、到 `.237:7890` 与 `.10:17890` 的 TCP 也都通，但其代理反复报 `direct -> TimeoutError`（日志实测），即**问题在该 LXC 容器网络栈/进程状态而非上游配置**。按纪律已删除 drop-in 恢复原状（无残留、服务 active）。该代理当前**无生产消费者**（net-01 走本机 land-proxy、exec-host-01 走 `.10` 代理指向的 `.208` 仅作上游候选且已被 C' 绕过），不紧急；**根治手段为宿主侧重启该容器**（宿主 hv-03 当时 SSH 不可达，待现场/网络恢复后执行）。

- **适用判据**：网卡链路 UP 在 2500/10000Mb/s，但 TCP SYN 间歇无应答/需重传，而本机 conntrack、iptables、ARP、错包计数均正常（如 `unit-net-01` `enp171s0` `igc` 案例：连网关 `192.168.77.1` TCP 也偶发需重传，同网段其他机器同时段正常）。
- **工具**：`tools/test-linux-1g-link.py`（标准库 Python3，只临时执行 `ethtool -s` 不写任何持久化配置）。
  - 安全设计：测试前后完整备份 `ethtool` 输出到 `/var/backups/nic-1g-test-<UTC>/`；`try/finally` 恢复原 `Auto-negotiation` 与原始 `Speed`（自动剥 `Mb/s` 单位传纯数字）；**另有独立会话 Python 看门狗**每 0.2s 轮询恢复标记，若父进程被杀/SSH 断开导致标记未写，在 `hold+60s` 后兜底恢复原设置（脚本进程崩溃/挂死也会轮询后立即退出，不卡正常收尾）；若 1G 下 15 秒未 Link Up 立即恢复原设置。
  - 非 root 与 `--dry-run` 只读：`--dry-run` 绝不调用 `ethtool -s`。
  - 用法（在目标 Linux 机器本机终端或带 sudo 执行，不建议在唯一远程跳板口上盲目跑）：
    ```bash
    # 只读基线：
    python3 test-linux-1g-link.py --iface enp171s0 --dry-run
    # 正式对照（默认 1G 下测 40s 后自动恢复 2.5G）：
    sudo python3 test-linux-1g-link.py --iface enp171s0 --hold 40 --probe-port 443
    ```
  - 判读：对比返回 JSON 中 `baseline.success_pct`（2.5G）与 `test_1g.success_pct`（1G）及 `avg_ms`/`max_ms`——若 2.5G 掉包明显而 1G 全通，支持物理层 2.5G 信号裕量问题（换线/换交换机口或固定 1G 方案交属主决定）；若 1G 仍掉包，则更偏向上游网关/交换策略问题（H）。测试结束已自动恢复原网卡配置。

## 十六、采集探针、仓同步与日志轮转运维不变量（2026-12-30 夜间迭代实测入库）

- **远端探针禁用反向 DNS 阻塞命令**：macOS 采集脚本里 `netstat` **必须带 `-n`**（`/usr/sbin/netstat -inb`）。不带 `-n` 时 `netstat -ib` 会对每个接口 IP 做反向 DNS 解析，在 DNS 上游阻塞时卡死吃满 40s 探针预算（实测 `unit-studio`/`studio-ts` 停在 `swap_pct` 后超时，`unit-studio-01` 连续 26 轮 partial）。修复后两者 `partial_streak=0`（commit `2e7b320`）。
- **`probes.d/` 模板红线由 CI 机器把关**：`tests/test_probes_template_contract.py` 对全部现役片段断言 `sh -n` 通过、无行首裸 `exit`（禁吞后续片段）、`netstat` 带 `-n`、`curl` 带 `--max-time`。新增/修改探针必须过该契约。
- **云 VPS 固定观察探针预算与回落**：`collect.py` 用 `VPS_PUBLIC_DEADLINE = 35`（覆盖远端内层 `timeout 16s+1s` 上限 + 跨境 RTT 抖动；原 `22s` 紧贴上界曾把 `aly`/`hk-vm` 误报为 `down`）；公网 `subprocess` `TimeoutExpired`（`reply=None`）**同样进入 tailnet 回落**（有 tailnet 目标时），不再因 `if reply is not None` 跳过（commit `5a22751`）。
- **`cycle.sh` 单实例防重叠锁**：hub 分支在角色门禁后、`collect` 前加原子 `mkdir` 锁 `$STATE/cycle.lock.d`（活锁未超 30min 直接 `rc=0` 打印 `skip` 退出且不写事件；死锁/超龄 hung 锁用 `mv` 到唯一墓碑后接管；退出 `trap` 释放，绝不 kill 持锁进程）。commit `1786224`。
- **全仓同步 `sync-fleet-repo` 闭环**：
  - **排期**：`config/hub-crontab.toml` 为唯一调度声明源（当前 22 条，含 `sync-fleet-repo` `*/30 * * * *` 与 `fleet-log-rotate` `40 3 * * *`），用官方 `tools/hub_crontab.py --install` 安装；未声明的 cron 会被 `hub-crontab` 对账报 `undeclared`。
  - **网络前提（2026-12-31 二次实测更新为 ProxyJump 救援，已生效 C）**：`mac-03` 直连 GitHub 无论 SSH（`github.com:22`、`ssh.github.com:443`）还是 HTTPS 都存在中间链路假握手后的 TLS/协议黑洞（单次 TLS 握手失败率约 50%，突发窗口连续 3 次全超时）。实测 **OpenSSH 原生 `ProxyJump mbp`** 走 MBP 本机干净出口（MBP 自身经本地代理连 GitHub）4/4 次约 3.5s 完成认证且端到端校验 GitHub 主机密钥（`mbp` 别名指向 `192.168.77.2`、自身无 ProxyJump 不嵌套）。现行生效配置：`mac-03:~/.ssh/config` 的 `Host github.com ssh.github.com` 块内为 `ProxyJump mbp`（原直连/死代理行移除，原文件有备份），`origin` URL 为 `git@github.com:starlink-awaken/fleet-ops.git`。同步器自带的 3 次有界重试与 20s 超时仍作为额外兜底保留。注意同步依赖 `mbp` 可达（MBP 离线时按原逻辑在 24h 窗口内 `skipped` 安全跳过，`drift_check` 不误报）。
  - **状态回执与退出码**：`sync-fleet-repo.sh` 在所有非 dry-run 结果（`in-sync`/`skipped`/`blocked`/`synced`/`failed`，含 G3 `paths`）原子写 `~/.local/state/fleet-ops/repo-sync/state.json` 并更新 `last-fetch-ok.epoch`。远端不可达在阈值内（默认 24h，`FLEET_REPO_SYNC_STALE_SEC` 可调）返回 `skipped` exit 0；**超 24h 持续不可达升级 `blocked` exit 4**。
  - **G3 现场保护与当前收敛状态（2026-12-31 实测 C）**：原 8 个 `KEEP` 分歧项经逐行核对均为上游旧版本残留（含旧 `top` CPU 探针/旧三条件 swap 判据）、与上游逐字节相同的未跟踪文件及 1 个 `.bak`，全部本地旧件备份至仓外 `~/.local/state/fleet-ops/converge-bak-20261231T014855Z`（附 SHA-256）后，经官方 `sync-fleet-repo.sh` 一次快进 224 提交收敛。当前 `mac-03` 为 `HEAD == origin/main`、`behind=0`、`status=synced`、工作区 `git status --porcelain` 全空，自动快进链路已恢复。未来若再遇 G3 `blocked`：先核对 `KEEP` 路径是否为上游旧版/同内容未跟踪项（注意 G3 对未跟踪目录 `?? dir/` 整目录判 KEEP；`git rev-parse` 查路径须加 `--verify --quiet` 防回显误分类），确认有价值独有改动先合入上游，再把本地件**移入仓外备份目录**后重跑官方同步器，严禁在共享中枢裸 `git reset --hard`/`git clean` 丢数据。
  - **巡检告警**：`drift_check.py` 在中枢跑 `repo_sync_findings`——状态文件缺失/不可读（`status-file`）、`last_fetch_ok` 超 24h（`fetch-stale`）、状态回执超 90min（`status-stale`）报 `warn` 并自动 resolve 恢复；G3 在途保护且拉取新鲜时不告警。该检查已纳入 `test_drift_check_coverage.py` 防删契约。
- **横向 `tailscale` 审计防挂与反假绿**：`audit-tailscaled-health.sh` 用 `run_capped`（节点 SSH 默认 45s、`tailscale status` CLI 10s 上限）封顶卡死进程，超时归 `UNKNOWN(2)`；`rc=0` 但无 `local audit rc` 标记一律判 UNKNOWN 拒绝假绿；stdin 用 `( ... ) 3<&0` 子 shell 组重定向传给后台任务（禁直接 `exec 3<&0`，避免 Linux 命令替换下 139 异常；禁裸 `<&0` 后台自复制，会被 bash 重置成 `/dev/null`）。`unit-ops-02`（LXC 100）走 `root@192.168.77.33` `pct exec 100` 旁路体检，NAS 走接口级 OK。
- **服务暴露声明与 VIP**：`svc:aetherforge`（`aetherforge-control-01`）与 `svc:cockpit` 双后端（`cockpit` + `cockpit-home-mac-01`）已正式登记；`ollama`（MBP 上无进程无自启）已改 `expose="none"`，`fleet_service_probe` 跳过 `expose=none` 后为 41/41 全 up。`config/vip_ip_map.json` 共 21 个 VIP，分发走 `tools/refresh_vip_ip_map.py --distribute`。
- **日志轮转统一口径（2026-12-31 起全部 Mac 单轨 `rotate_logs.py`）**：
  - `mac-03`：已收敛至标准 `tools/rotate_logs.py`（读 `config/logs.toml` 的 4 个 `host = "unit-mac-03"` 声明块，覆盖 `~/Library/Logs/fleet-ops/*.log`、`omlxc/daemon-error.log`、`ollama-launchd.log` 及 `events/jobs/jobs-all/history/slo-history/station-gateway.jsonl`，`max_mb=20`，对 `events.jsonl` 自动持 `state_lock`），每日 `40 3 * * *` 经 `$REPO/tools/run-rotate-logs.sh`（条目名 `fleet-log-rotate`）执行，日志落 `logrotate.log`。原 `17 4 * * *` 的 `fleet_log_rotate.py` 临时 cron 已撤除（`fleet_log_rotate.py` 脚本本身仅作独立原地尾部截断工具保留，不再作为中枢调度轮转器）。`tools/run-rotate-logs.sh` git 文件模式已修正为 `100755`（原 `100644` 会让直接执行它的 cron/plist 报权限拒绝，commit `710f95f`）。
  - **其它 Mac（MBP / `unit-mac-04` / `studio-01` / `unit-studio-01` 等）**：统一走官方 `tools/rotate_logs.py`（读 `config/logs.toml` 声明，gzip 归档 + `keep` 保留 + 原地 `copytruncate`），调度由官方 `tools/install-logrotate-agent.sh` 安装（有图形会话装 `com.fleetops.logrotate` LaunchAgent 每日 03:40，无图形会话装 `# fleetops-logrotate` cron）。`rotate_logs.py` 已带 `flock` 互斥（并发实例安全跳过 exit 0）与 PID 唯一临时文件（commit `afd3244`）。**同一台机器不要对同一目录同时跑两套轮转器**。
  - **MBP 代理降噪**：MBP `com.fleetops.ts-controlplane-proxy` 已带 `--quiet-allow`（抑制逐连接 `[ALLOW]` INFO，保留 `[DENY]`/`[FAIL]`/启动日志，避免中继流量把日志刷到数百 MB）。
- **`tailnet_forward.py` 加固与遗留边界**：转发器已加 `TCP_NODELAY`、30s 收发超时、`finally` 关闭及 `Thread.start` 失败不退出 accept 循环的保护（commit `b7806c2`），已部署 `mac-04` 9100 转发。遗留观测：`unit-mac-04` 的 9100 端口仍有偶发 TCP SYN 丢弃（同刻同机 18634 正常、tailscale ping 8ms、后端回环 3ms），排除转发器代码慢/线程泄漏，疑端口级 `pf` 限速/包过滤（**H**），需属主 sudo 运行 `sudo pfctl -s rules; sudo pfctl -s Tables` 核查，**不得靠私自改防火墙规则绕过**。

## 十七、crontab 极简 PATH 与自愈守护可达性（2026-12-31 实测入库）

- **crontab 内 Python 脚本严禁裸调 `tailscale`**：hub crontab 无 `PATH=` 行，cron 默认 `PATH=/usr/bin:/bin`，macOS 上 `tailscale` 位于 `/opt/homebrew/bin/tailscale` ⇒ 裸调必抛 `FileNotFoundError` 且静默把整轮守护打死。实测 `stall_watchdog.py`（控制面 stall 自愈与版本升级回读断言）因此每 5 分钟崩溃、`stall-watchdog.log` 堆栈刷屏且 `stall_watchdog.json` 长期不落盘，失速自愈形同虚设。
- **统一解法**：所有守护/探针脚本调用 tailscale CLI 必须走 `tools/tailscale_runtime.py` 的 `tailscale_command(..., require_binary=False)`（解析固定候选全路径、`PATH` 与 socket/wrapper），并对 `TimeoutExpired`/`OSError`/非 JSON 输出做安全降级（不抛出未捕获异常打断主循环）。修复见 commit `61c090b`（`tests/test_stall_watchdog.py` 含真实子进程极简 PATH 测试）。
- **验收口径（C）**：修复后 `env -i HOME=$HOME PATH=/usr/bin:/bin python3.13 -B tools/stall_watchdog.py --check` 返回 rc=0（两目标 `OK`），真实 `*/5` cron 完整模式已写入 `exec-host-01: OK` / `unit-ops-02: OK` 并落盘 `~/.local/state/fleet-ops/stall_watchdog.json`（版本基线 `1.104.7`）。
- **`tailnet_peer` 必须填 `tailnet_name` 而非 `access_name`（`45a2030`）**：`inventory/hosts.toml` 中 `genesis-obs-01` 的 `access_name` 是 `unit-ops-02`，而 tailscale `Peer.HostName` 是 `genesis-obs-01`。原 `stall_watchdog` 第二个目标把 `tailnet_peer` 写成 `unit-ops-02`，在 `Peer` 里永远查不到 ⇒ `pv={}` ⇒ 控制面信号被静默旁路（只靠 `not pv` 兜底）。已改为 `genesis-obs-01` 并由测试断言所有 `TARGETS.tailnet_peer` 等于台账 `tailnet_name`。
- **`pct exec` 复合探针必须用 `shlex.quote` 整体封入 `sh -c`（`85ec408`）**：`pct exec 100 -- cmd1; cmd2` 未加引号时，外层宿主 shell 按 `;` 切分，只有 `cmd1` 在容器内执行，`cmd2` 及之后全跑在 PVE 宿主上（实测 `systemd-detect-virt` 分号前 `lxc`、分号后宿主 `none`；宿主 tailscaled `1.104.7` 掩盖了 LXC 真实 `1.106.6`）。`stall_watchdog` 已改为 `pct exec <id> -- sh -c <shlex.quote(probe)>`，并加核 `BackendState` 为 `Running`（`systemctl is-active` 在 `NeedsLogin`/`NoState` 时也为 active）。校准真实版本基线后实测 `unit-ops-02` 与 `exec-host-01` 双目标均为 `OK` 且 `peer_online=True`。排查其它「按 cron 跑但像没跑」的守护时，先看对应日志末尾是否有近期时间窗内的 `Traceback`，再看对应状态 JSON 是否新鲜——不能只看进程表或历史旧回执。

- **`net-heal` 守护范围与 `NetHealUnreachable` 告警口径（2026-12-31 实测收敛）**：MBP `net-heal` 默认以 Prometheus `node-fleet.json` 全部目标（`instance` 标签为节点名）为守护范围；旧 `EXCLUDE_PREFIXES` 仅作用于无清单时回落的 Tailscale 自动发现路径（避免把策展清单内的 `control-01`/`unit-nas-01`/`studio-01` 等真实 exporter 目标误跳过，同时不再把全体 Tailscale 手机/VPS/DERP 设备当 exporter 误报）。`NetHealUnreachable` 改为按**单节点 `instance`** 独立发送与恢复（省略 `startsAt` 保留首触发时间），修复了原先拼接整串节点名导致集合变动生成多份并存 fingerprint 告警、以及 `_resolve` 重复 `node` 键的问题。2026-12-31 补：加**告警防抖**——新增状态文件 `.net-heal-alerted`，仅当节点「连续两轮失败」或已在告警中才发/续发 `NetHealUnreachable`（单次 9100 探针瞬断不再制造 `studio-01` 类假告警，真实故障最多延后一轮 ~5 分钟确认），恢复时对上轮已告警且本轮不在失败集的节点发 resolve；缺失 `.net-heal-alerted` 时沿用旧 `.net-heal-last-failed` 兼容迁移。

- **`tailscale-guard` 防误重启三不变量（2026-12-31 实测根因修复）**：① 判活以 `BackendState == Running` 为准，禁止单看本机 `tailscale status --self` 的 `Self.Online`（长轮询重连时 `Self.Online` 会单帧抖成 False 而 daemon 正常，曾致 `unit-vm-02`/`unit-bot-05`/`unit-mac-02` 24h 被误重启 16–24 次）；② 非 `STOPPED` 的 `OFFLINE` 在冷却/宽限通过后必须先短隔二次确认仍非 `RUNNING` 才执行恢复；③ 主循环只管理台账 `inventory/hosts.toml` 中有 `lan_ip` 的节点（恢复铁律只走 LAN），无 `lan_ip` 的手机/个人设备/纯公网 VPS 直接跳过，不再反复 SSH 空转刷 `unreachable`。

- **VIP `/v1/standby` 数据文件补齐（2026-12-31 实测）**：`services-api` 在 SSOT 注册表中归属 `unit-ops-01`，而 `standby-uptime.jsonl` 只在中枢 `mac-03` 产出；原有跨机状态同步不含该文件导致 VIP `/v1/standby` 恒返回 `samples: 0`（`mac-03` 本地实为 417 条）。已新增 `tools/sync-standby-uptime-cache.sh`（rsync 单文件原子替换推送至 `ops@100.111.221.105` 的 `/home/ops/.local/state/fleet-ops/`），并登记进 `config/hub-crontab.toml`（中枢 crontab 条目数 **22→23**，`*/5` 执行）。注意样本中 `standby_uptime.py` 的 `ok` 只代表扫描执行完成，近期样本 `nodes_scanned=1/35` 表明备用机实际可达节点覆盖偏低，解读 `success_rate` 时须同时看 `nodes_scanned`。

- **公网旁路落地（2027-01-02，C）**：`fleet-net-heal.sh` 的 AM POST 失败（`send_failed`）时自动走 `push_dual.sh` 公网 Bark APNs 通道（候选②，最小清单实现）：`NET_HEAL_PUSH_DUAL` 缺省取 `tools/push_dual.sh` 同目录文件，存在且可执行才尝试；旁路成功回执 `_alert status="bark_bypass_sent"`，失败回执 `"bark_bypass_failed"`（不重试——net-heal 每轮自带重试语义不变）。ntfy 内网通道与 AM 主路语义均不变。契约测试 `test_am_send_failure_falls_back_to_bark_bypass` / `test_am_send_failure_bypass_failure_records_bark_bypass_failed` 钉住。生产启用条件：**MBP** 上 `~/.config/fleet-ops/bark.key` 就位（net-heal 由 MBP LaunchAgent `com.local.fleet-net-heal` 每 5 分钟运行 `/Users/xiamingxing/Project/fleet-ops/tools/fleet-net-heal.sh`，旁路代码须随生产树更新到 main 后才生效；密钥不入仓）。

- **旁路代码已落位生产树（2027-01-02 16:4x CST，C）**：`/Users/xiamingxing/Project/fleet-ops/tools/fleet-net-heal.sh` 已与 main 的旁路版本字节一致（该文件生产树未提交改动本就等于已合并 main 内容，仅缺旁路 14 行，最小落位不动其它 19 个他轨差异文件）。`push_dual.sh` 通道自检：ntfy ACCEPTED、Bark no-keyfile 如实 exit 1。**当前唯一剩余依赖：属主在 MBP 放 `~/.config/fleet-ops/bark.key`（600 权限）**——放好前 `send_failed` 时旁路回执为 `bark_bypass_failed`，AM 恢复不受影响。08:45 CST 起单位 LAN 部分恢复、AM 已回 `sent`。

- **断电事件闭环核验（2027-01-02 17:1x CST，C）**：§15.3b 单位 LAN 断电恢复验收清单逐项核验——(2) obs-01 四进程在跑、AM active 正常、`obs-stack-federation up=1`；(3) alert-sink `/health` 200，AM→sink 转发 `fwd_status:200` 正常收（01-01 252 行 / 01-02 162 行，SLO_NodeAvailabilityLow 9 节点 firing 与 FleetTargetDown(compute-i9-01) 均如实入档）；(6) 24h SLO 残留实测（09:12 快照）：`bot-01/02/03/06` ≈0.69、`exec-host-01` 0.347、`infra-net-01` 0.432、`infra-ops-01` 0.352、`studio-01` 0.348、`unit-nas-01` 0.407——12h 中断窗口留痕，随恢复自然回升，无需人工干预。(1)(4)(5) 为现场物理项（compute-i9-01 供电、studio-01/mac04 关桥），归属主执行。网络面：net-heal 09:08 起 `up=22/down=1`（唯一 down=compute-i9-01 硬断电）、AM `sent` 正常。

- **ai-history 慢速根因：NAS 杀毒全盘扫描（2027-01-02 17:4x CST 实测，C）**：01-02 17:13 补跑的 doc-backup `ai-history` 段 rsync 以 ~100KB/s 爬行（ESTABLISHED 且 30s 仅涨 3MB；源 29.6GB 已传 9.4GB ⇒ 剩余约 55h），NAS load 3.5、sshd banner 超时同源。**根因实锤**：`ugscan -d /volume1/@appstore/com.ugreen.antivirus/db --file-list=...`（绿联 NAS 杀毒，ClamAV 引擎，17:37 启动、94% CPU、sde/sdf 磁盘读 4.8MB/s+写 47MB/s、kswapd0 70%）独占磁盘带宽。01-01 断电后 NAS 重启触发定时全盘扫描。**处置建议（待属主）**：① 等——扫描通常数小时内自结束，结束后 rsync 自然提速（不动任何进程，符合红线）；② NAS 管理界面把杀毒扫描计划改到夜间（如 02:00）避开 04:35 备份窗口；③ 备份策略考虑 rsync 限速/时段错开。kill ugscan 不在授权范围（系统服务）。conf 段的 `18730 未就绪` 错误在 NAS 恢复后消失，等本轮 ai-history 完成后重跑 `doc-backup run` 补齐。

- **公网旁路真实故障验证成功（2027-01-02 18:2x CST，C）**：属主 17:38 放置 `bark.key` 后，18:04–18:23 单位 LAN 再次波动（down=13）期间，net-heal 连续 3 轮（10:04/10:14/10:23Z）完整走通 `send_failed → bark_bypass_sent` 链——每轮 AM POST 失败后 8~9 秒内公网 Bark 送达。**§15.3b 遗留风险（内网整体中断时告警全静默）正式闭环**：内网断 → AM 不可达 → Bark APNs 公网通道自动接管。旁路设计的三道保险（默认取同目录 push_dual.sh / 失败只回执不重试 / net-heal 每轮自带重试）在真实故障中按预期工作。

- **「第二波 13 台 down」定性：MBP 观察位置切换（2027-01-02 19:5x CST，C）**：11:41Z 起 down=13（bot-01~08/285h-03/infra-ops-01/infra-net-01/exec-host-01/unit-nas-01/studio-01/compute-i9-01）持续 80min+，但分层探测证实**非新故障**：MBP 已从单位 `192.168.77.x` 切至 `192.168.31.x` 网段（en0，经 31.1 网关出公网正常、tailscale 控制面 200），77 网段 LAN 直连（192.168.77.33/.235/.10 的 9100 与网关 .1 ping）全部不可达——**观察者换网导致的整片失联**，与 §15.3b 断电无关。旁路链路依旧每轮工作（`bark_bypass_sent` 累计 12+ 轮）。值班判读提示：**看到整批 77 网段节点 down 时，先查 MBP 自身所在网段**（`ifconfig en0 | grep inet`）再判单位侧故障——net-heal 的 `_summary` 不含观察者位置元数据，容易误读为第二次断电。
