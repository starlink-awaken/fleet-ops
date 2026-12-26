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
│  Prometheus(9091) ──┬── node-exporter(9100) × 24 节点        │
│                     ├── grafana(3300) 自监控                  │
│                     └── service-probe(9200) × 60 服务         │
│  Loki(3100) ──── 12 个 job 的日志                             │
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
| `com.local.fleet-guard-watchdog` | 10 min | 守护自身健康 | `fleet-ops/tools/fleet-guard-watchdog.sh` |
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

## 四、服务覆盖

| 项 | 值 |
|---|---|
| 注册服务 | 60 |
| expose=none（不探测） | 8 |
| 有效探测 | 49 |
| 可达 | 42（86%） |
| 不可达 | 7（节点离线 5 + 本体不存在 1 + 未启 1） |

**探测器**：`fleet_service_probe.py`（VIP 优先、并发 20、三次探测）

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
| 验证项 | NAS TSDB tar 列表含 chunks / Grafana SQLite 文件头 / 备份新鲜度 ≤48h |
| 回执 | `~/.local/state/fleet-ops/offsite-verify.jsonl` |

### 5.5 监控栈自愈（Prometheus + Grafana）

| 项 | 值 |
|---|---|
| 脚本 | `fleet-ops/tools/fleet-monitor-heal.sh` |
| 周期 | 每 5 分钟（`com.genesis.monitor-heal`） |
| 职责 | Prometheus / Grafana 进程不在时自动拉起 |
| 边界 | 只拉起进程，不改配置、不改防火墙 |
| 回执 | `~/.local/state/fleet-ops/monitor-heal.jsonl` |

### 5.6 采集目标漂移检测

| 项 | 值 |
|---|---|
| 脚本 | `fleet-ops/tools/fleet-targets-drift.sh` |
| 周期 | 每 30 分钟（由 task-audit 调用） |
| 职责 | 对比 file_sd 与 tailscale，发现节点增减/IP 变化 |
| 设计 | 只读检测，不自动改 file_sd（短名映射是人工维护的） |
| 回执 | `~/.local/state/fleet-ops/targets-drift.jsonl` |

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
| `rollback <id>` | 回滚到指定变更（回滚前自动验证备份可恢复性） |

**配置快照自动运行**：`fleet-config-snapshot.sh`（每日 05:20，6 组件，保留 14 天）  
**配置同步到 obs-01**：`fleet-config-sync.sh`（每日 05:30，MBP → obs-01 冷备）

### 11.3 中枢切换（MBP ↔ obs-01）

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
## 十三、守护防呆（2026-12-26 新增）

**问题**：`tailscale status --json` 在 DERP 抖动时可能无响应，导致自动发现返回空。
修复前 net-heal 会产出 `checked=0`（全网"消失"假象）、tailscale-guard 产出 `checked=1`
（只剩自己），误导排查方向。

**修复**：两个守护（net-heal / tailscale-guard）发现为空时写入 `_guard` 记录
（`status=discover_empty, action=skip_round`）并跳过本轮——不计 down、不发全网告警、
不清上一轮失败记录。网络恢复后自动回归正常巡检。

**识别方法**：台账中出现 `_guard` 记录即表示该轮因 tailscale 无响应被跳过，
**不代表**任何节点状态变化；连续多轮 `_guard` 才说明本机 tailscale 本身有故障。
