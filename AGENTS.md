# AGENTS.md — fleet-ops 运维工具集（Agent 执行契约）

> **定位**：Fleet 运维体系的工具仓。本文件是 agent 在此目录工作的**唯一入口契约**。
> 完整架构与 Runbook 见 `docs/INDEX.md`；运维手册权威见 `docs/OPS-HANDBOOK.md`（L4，属主具名采纳）。
> 权威分层：创造者决定 > `docs/OPS-HANDBOOK.md`（运维权威）> 本文件 > 各脚本内注释。

## 0. 你是谁、能做什么

Agent 在本仓的角色是**运维操作者**：执行巡检、自愈、备份验证、变更登记。
**不是**决策者：重大变更（改告警阈值、删服务条目、改 ACL）须属主（夏明星）确认。

## 1. 运维自愈与守护（LaunchAgent，全部自动运行）

| 守护 | Label | 周期 | 职责 | 脚本 |
|---|---|---|---|---|
| 网络自愈 | `com.local.fleet-net-heal` | 5min | node_exporter 僵死重启（Tailscale 节点自动发现 + SSH 白名单） | `tools/fleet-net-heal.sh` |
| Tailscale 守护 | `com.local.fleet-tailscale-guard` | 5min | tailscaled 掉线恢复（LAN 优先双通道） | `tools/fleet-tailscale-guard.sh` |
| 守护的守护 | `com.local.fleet-guard-watchdog` | 10min | 守护自身健康 + 关键回执新鲜度与结果语义 13 项检查（单实例锁防重叠、launchctl 12s 有界封顶、`--dry-run` 默认零生产副作用；告警收敛：`scripts-drift` 仅按 `drifted` 非空报警，`i9-forensics-health` 在 i9 主机本身离线 `i9-unreachable` 时不重复报警而由 `FleetTargetDown` 负责、i9 在线但转发/接收故障照常告警） | `tools/fleet-guard-watchdog.sh` |
| 监控栈自愈 | `com.genesis.monitor-heal` | 5min | **Prometheus/Grafana 进程不在自动拉起** | `tools/fleet-monitor-heal.sh` |
| 任务面巡检 | `com.local.fleet-task-audit` | 30min | LaunchAgent/服务巡检 + 注册表一致性 + 采集目标漂移 + Prom 规则/主配置漂移 + Alertmanager 策略漂移（后三项仅报告文本行不外发） | `tools/fleet-task-audit.sh` |
| 服务探测 | `com.local.fleet-service-probe` | 60s | 60 注册服务存活（VIP 优先 + 并发） | `tools/fleet_service_probe.py` |

**Agent 使用方式**：手动跑任意脚本验证（如 `tools/fleet-net-heal.sh`），输出 JSONL 回执到 `~/.local/state/fleet-ops/`。**不要**直接改 LaunchAgent plist——用 `launchctl list | grep fleet-` 查状态。

**MBP 告警状态目录铁律（2026-12-31 实测）**：MBP 上的 `~/.local/state/fleet-ops/alerts.json`（及 state/history 等）是中枢 `unit-mac-03` 的**只读镜像**，由系统守护 `com.fleetops.sync`（每 **60 秒**）运行 `tools/sync_state.sh --sync` rsync 覆盖。在 MBP 本机调用 `tools/notify.py` 或带默认告警的脚本（如 `tools/anycast_http_probe.py`）时，**必须显式指定 `FLEET_OPS_STATE=$HOME/.local/state/fleet-ops-mbp-local`**（不要改 `FLEET_OPS_CONFIG`，保持原通知渠道）。否则刚写入的告警下轮被镜像覆盖抹掉，去重/cooldown/resolve 全失效，表现为每轮巡检都重复发新告警（`events.jsonl` 里反复 `action=sent`）。在 MBP 上手工只读探测请用 `--check`。

**执行位纪律（2026-12-31 实测事故）**：LaunchAgent `ProgramArguments[0]` 直接执行的 `.sh` 脚本，必须在 **git index** 里记录为 `100755`（`chmod +x` 后用 `git update-index --chmod=+x` 入库）。只做本地 `chmod`、或用干净 worktree 里 644 的副本覆盖线上脚本，会让 `git pull`/同步后丢执行位 ⇒ launchd `access(X_OK)` 失败、`exit(78) EX_CONFIG` 卡死在 `spawn scheduled`（`kickstart` 也会挂住），守护静默停摆。恢复：`chmod 755 <脚本>` 后 `launchctl bootout gui/$(id -u)/<label>` + `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/<label>.plist`。防回归测试：`tests/test_launchd_direct_exec_modes.py`。

### 1.1 MBP crontab 托管项（非 LaunchAgent，手工维护自增）

> **安全红线**：MBP 的 crontab 同时承载 omostation / zhixing / b08 / clash 等**其他体系**的任务，**严禁 `crontab -r` 或整表重写**。增改前先 `crontab -l > 备份文件`（存 `~/.local/share/fleet-ops/tool-backups/`），单行精确修改后核对 `diff` 再 `crontab <文件>`；新加行务必带注释标记（下表「标记」列）便于幂等查找。

| 周期 | 作用 | 脚本 / 回执 | 行内标记 |
|---|---|---|---|
| `* * * * *` | mac-04 真 node_exporter SSH 回环隧道守护（MBP `19104` → mac-04 `19100`；详见手册 §3.5） | `~/.local/share/fleet-ops/bin/mac04_nodeexporter_tunnel_keepalive.sh`（源 `tools/mac04_nodeexporter_tunnel_keepalive.sh`） | `# fleetops-mac04-nodeexp-tunnel` |
| `* * * * *` | LXC Grafana 取主 ① 数据的反向 SSH 隧道守护（LXC 回环 `19091` → MBP `9091`，远端 `nc` 端到端探活；详见 §3.6） | `~/.local/share/fleet-ops/bin/obs_lxc_prom_forward.sh`（源 `tools/obs_lxc_prom_forward.sh`，已纳入 `deploy/monitoring-scripts` 漂移清单） | `# fleetops-obs-lxc-prom-forward` |
| `* * * * *` | LXC 与 VPS 回环 node_exporter 隧道守护（MBP `19105`–`19111` → 各端回环 `9100`；VPS 用 `id_ed25519`、两台 LXC 用 `id_ed25519_um870`） | `~/.local/share/fleet-ops/bin/lxc_nodeexporter_tunnel_keepalive.sh`（源 `tools/` 同名文件，已纳入 manifest 漂移钉值） | `# fleetops-lxc-nodeexp-tunnels` |
| `23 */4 * * *` | 监控脚本线上 SHA 漂移核对（按主机 4 路并发，输出 `drifted`；供 `guard-watchdog` `drift` 模式消费） | `~/.local/share/fleet-ops/bin/monitoring_scripts_drift.py --git-repo ~/.local/share/fleet-ops/runtime-repo`（源 `tools/monitoring_scripts_drift.py`，改它必须同步 deploy 快照 + manifest + 安装副本） | `# fleetops-monitoring-scripts-drift` |
| `7,37 * * * *` | 专用干净运行仓 `runtime-repo` 定时保鲜（不在共享脏工作树上做 `git pull`） | `runtime-repo/tools/sync-fleet-repo.sh --repo ~/.local/share/fleet-ops/runtime-repo`（行内带 `http_proxy`） | `# fleetops-runtime-repo-sync` |
| `*/10 * * * *` | i9 取证链健康检查与自动修复（仅 i9 可达时修 forwarder/receiver，不碰 i9 电源） | `~/.local/share/fleet-ops/bin/i9_forensics_health.py --json --repair` | `# fleetops-i9-forensics-health` |
| `*/5 * * * *` / `*/5 * * * *` | VIP anycast HTTP 探测与 Tailscale VIP 对账（前者显式指定 `FLEET_OPS_STATE` 独立目录，遵循上文告警目录铁律） | `tools/anycast_http_probe.py` / `tools/tailscale_vip_reconcile.py` | 无尾标，按脚本名识别 |

注：每日 `04:45` NAS 异地备份与 `05:52` 恢复演练两条 cron 已列在下方 §2 表中；`crontab -l` 中被注释的 `ts_socks5_tunnel_check.py` 为 12-31 已退役旧拓扑，**不要取消注释**。
## 2. 备份与验证（每日自动）

| 项 | Label | 周期 | 脚本 | 回执 |
|---|---|---|---|---|
| Grafana 备份 | `com.genesis.grafana-backup` | 04:30 | `~/.local/bin/grafana-backup.sh`（异机 `.db`/config 独立 `.part` 原子推送 + SHA-256 核验 + 有界重试） | `~/.local/state/grafana-backup/backup.jsonl` |
| TSDB 备份 | `com.genesis.prometheus-tsdb-backup` | 05:10 | `~/.local/bin/prometheus-tsdb-backup.sh`（本地打包校验；异机推送走 `.part` 原子替换 + SHA-256 核验 + 有界重试，见 `offsite.jsonl`） | `~/.local/state/prometheus-backup/backup.jsonl` |
| 配置快照 | `com.genesis.config-snapshot` | 05:20 | `tools/fleet-config-snapshot.sh` | `change-snapshots/` |
| 配置同步 obs-01 | `com.genesis.config-sync` | 05:30 | `tools/fleet-config-sync.sh` | `config-sync.jsonl` |
| 本地备份验证 | `com.genesis.backup-verify` | 05:40 | `tools/fleet-backup-verify.sh` | `backup-verify.jsonl`（**5/5 必须通过**） |
| 异机备份验证 | `com.genesis.offsite-verify` | 06:10 | `tools/fleet-offsite-verify.sh`（同名 stamp 配对 + SHA-256 + CRC/block + `mode=ro` integrity_check，手册 §5.4） | `offsite-verify.jsonl`（**3/3 必须通过**） |
| 生产观测 LXC 异地 NAS 备份 | cron `# fleetops-lxc-obs-nas-backup` | 每日 04:45 | `~/.local/share/fleet-ops/bin/lxc_obs_backup_to_nas.py`（源 `tools/lxc_obs_backup_to_nas.py`；安装到工作区外防 `git clean` 清理，源 LXC 经 PVE pct exec 只读流式拉取） | `lxc-obs-nas-backup.jsonl`（成功 `status=ok/already-verified` 且 `ok=true`、`nas_verified=true`；`--dry-run` 不写生产回执；源端 PVE 自动回退 tailnet）；NAS 目录 `lxc-obs-monitoring/` 保留 7 份，与 `unit-mac-04` 旧链 `monitoring/` 区分 |
| LXC NAS 异地备份恢复演练 | cron `# fleetops-lxc-obs-nas-restore-drill` | 每日 05:52 | `~/.local/share/fleet-ops/bin/lxc_obs_nas_restore_drill.py`（源 `tools/lxc_obs_nas_restore_drill.py`；NAS 上隔离目录解包最新 .tgz，验 sha256、内层 3 包文件数、grafana.db `integrity_check`、prometheus 成员数及 `/tmp` 残留为 0） | `lxc-obs-nas-restore-drill.jsonl`（`ok=true` 且 `temp_cleaned=true`；已纳入 guard-watchdog 第 13 项新鲜度守护） |
| unit-mac-04 本机监控栈备份 | `com.genesis.backup` | 每日 03:30 | `/Users/xiamingxing/monitoring/backup.py`（源 `deploy/monitoring-scripts/backup.py`，sshd 回环兜底读外接卷） | `~/monitoring/backups/backup.log`（`OK` / `PARTIAL`） |
| unit-mac-04 月度恢复演练 | `com.genesis.restore-drill`（LaunchDaemon 已生效，2027-01-01 04:30 已按期自动跑通） | 每月 1 日 04:30 | `~/monitoring/restore_drill_scheduled.sh` → `restore_real.sh`（源 `deploy/monitoring-scripts/`） | `~/monitoring/restore-drills/latest.json`（`ok=true` 且无残留临时目录） |

**Agent 使用方式**：任何备份声称"可用"前，先跑 `tools/fleet-backup-verify.sh` 和 `tools/fleet-offsite-verify.sh`，以回执 JSONL 为准，不以文件存在为准。

**补充组件（L4 手册 §5.7 管辖）**：`com.fleetops.sqlite-backup` 为系统 LaunchDaemon（每 30 分钟快照 `resident_prod` + `workspace_ledger` 两库并上报 mini 心跳，14 天自动保留，`LOCAL_ONLY` 无异地副本）。其自验证回执为 `~/.local/share/fleet-ops/backups/sqlite-scheduled/runner-latest.json` 与 mini 上 `heartbeat.py check`（不加 `--notify`），**不走**上面的 5/5 或 3/3 脚本。运行与恢复细则、基线版本钉值及回滚边界一律以 `docs/OPS-HANDBOOK.md` §5.7 为准。

## 3. 变更管理（强制纪律）

**任何配置变更（grafana.ini / prometheus.yml / rules / alertmanager.yml / 注册表）必须**：

```bash
# 1. 变更前建快照（回滚点）
tools/fleet-change-log.sh snapshot <组件>

# 2. 执行变更...

# 3. 变更后登记台账
tools/fleet-change-log.sh record <组件> <动作> "<原因>" "<详情>"

# 4. 需要回滚时（自动先验证备份可恢复性）
tools/fleet-change-log.sh rollback <CHG-ID>
```

组件名：`grafana-ini` / `grafana-ds` / `grafana-alert` / `grafana-dash` / `prometheus` / `prometheus-rules` / `alertmanager` / `loki` / `registry` / `sqlite-backup`。
台账：`~/.local/state/fleet-ops/change-log.jsonl`（23+ 条，JSONL，含内容指纹）。

## 4. 监控与告警查询

```bash
# 主 fleet Prometheus（32 targets，含 obs-01 联邦；Basic Auth：127.0.0.1:9091 用 admin + ~/.config/genesis/prometheus-admin-password.txt）
# 注意 VIP genesis-prometheus 是 LXC 的另一套 Prometheus（14 targets），用 ~/.config/genesis/obs-prometheus-auth.txt（整行 user:pass），手册 §3.4
curl -s http://127.0.0.1:9091/api/v1/query?query=up | python3 -m json.tool

# 告警规则与 firing
curl -s http://127.0.0.1:9091/api/v1/rules | python3 -m json.tool

# Alertmanager（需凭据 ~/.config/genesis/prometheus-am.*）
curl -s -u "$(cat ~/.config/genesis/prometheus-am.username):$(cat ~/.config/genesis/prometheus-am.password)" \
  http://genesis-alertmanager.starling-lungfish.ts.net:9093/api/v2/alerts

# HawkUI 中枢（聚合视图：节点/规则/服务/守护/变更/主备）
curl -s http://127.0.0.1:3000/api/ops-center
curl -s http://127.0.0.1:3000/api/ops-backup     # 主备状态
curl -s http://100.108.26.53:3010/api/ops-center  # obs-01 备份中枢
```

**当前已知告警基线（2026-12-31 晚实测更新）**：
- **非故障/历史窗口类（勿反复排查，未改阈值）**：`SLO_FleetAvailabilityLow`（critical）与 `SLO_NodeAvailabilityLow`（warning）为 24 小时滑动窗口残留（先前停电/断网时段滑出窗口后自行消退）；`HubDomainMemoryFixtureOnly`（info，MOS 仍处 fixture 模式，待 D-4/记忆小样授权后切换，不属运维故障）；`Watchdog`（none 心跳）。`compute-i9-01`（i9）已复机在线且取证链健康（自然 cron `ok=true`）。
- **已知凭据降级（非服务故障）**：Tailscale API key（`TSKEY`）过期/401，`vip_health` 自动降级读本地注册表端口清单探测（结果带 `source=registry-fallback`，`ops_selfcheck` 会注明降级来源）；`vip_health` / `ops_selfcheck` 手动跑请用 `/opt/homebrew/bin/python3.13`。
- **网络恢复状态（2027-01-01 08:30 更新）**：`ts-controlplane-proxy`（`192.168.77.10:17890`）当前生效 drop-in 为 `50-http-upstream-fleet-svc-b.conf`（上游 `192.168.77.208:17894` HTTP + `17891/17892/17893` 三 SOCKS 并行竞速，`--quiet-allow`；`unit-net-01` `192.168.77.237:7890` mihomo 因本机直连丢 SYN 已不再作首选，详见 §15.5.1/§15.5.2），代理脚本已修复 SIGTERM 停机卡 `shutdown_default_executor` 超时被 SIGKILL 的缺陷（§15.5.2）。`SLO_NodeAvailabilityLow` 16 条 warning 为凌晨 03:11–05:00 站点出口中断+i9 硬断电导致的 24h 窗口残留，窗口滑出后自行消退（未改阈值）。i9（`compute-i9-01`）于 01-01 `03:20:43` 再次硬断电离线、WoL 未唤醒，待属主现场查电开机并开 BIOS AC 恢复自启。`studio-01` 当日第 6 次于 `19:34:37` 再次 panic（间隔缩至约 10 分钟，同一 `FAR=0x2a9fd0010` LLC SLVERR，`ThunderboltNHI` 栈，ACIO 固件风暴实测进行中），`Thunderbolt Bridge` 仍为 Enabled；脚本已持久预置并真机 dry-run 通过于 `studio-01:/Users/xiamingxing/fix-tb-bridge.sh`（勿用会被重启清空的 `/tmp`），只待属主 `ssh -t studio-01 'sudo bash /Users/xiamingxing/fix-tb-bridge.sh'`（§15.3；SSH 查系统日志须用 `/usr/bin/log`，zsh 内建 `log` 会假零）。`unit-mac-04` 亦检出同桥触发的 `ACIO1` 风暴（15m FW 重启 299 次，桥无 IPv4 致早警探针盲区，冲击其上 `/Volumes/Model` 2TB 模型盘与 `litellm`），修复脚本亦已预置 `unit-mac-04:/Users/xiamingxing/fix-tb-bridge.sh`（commit `52e7549` 修 UTF-8 locale 变量花括号 bug）待属主 sudo（§15.3）。

## 5. 服务覆盖与漂移

```bash
# 服务可达性分类（healthy/flaky/dead/node_down/by_design；expose=none/stopped 归 by_design；VIP 探不通不再因宿主 22 不通误标 node_down，建议从成员侧跑）
python3 tools/classify_services.py

# 注册表一致性
tools/check-registry-drift.sh

# 采集目标漂移（file_sd vs tailscale，含 Self 节点修正）
tools/fleet-targets-drift.sh

# 服务漂移日检
python3 ~/monitoring/service_drift_check.py

# VIP 定义端口健康（TSKEY 失效/缺失时降级本地注册表端口清单，结果带 source 字段）
python3 tools/vip_health.py --json

# 监控脚本快照与线上热改漂移核对（远程 19 项含 exec-host-01 / fleet-svc-b 代理与看门狗 + MBP 本机 4 个安装副本共 23 项 SHA-256；本机项与 3 个代理/看门狗快照 CI 强制与 tools/ 源一致；远程主通道失败自动回退；一致且全可达退出码 0）
python3 tools/monitoring_scripts_drift.py
```

**诚实声明纪律**：注册表 `expose` 字段必须与实际绑定一致。服务不可达且节点离线 → 改 `expose = "none"`，不保留 `native` 假声明。

## 6. 核心红线（继承 world-genesis AGENTS.md §4）

1. **只读探测 + 最小动作**：自愈只拉起进程，不改配置、不改防火墙、不 reboot。
2. **最小权限**：sudoers 仅 3 条 launchctl 命令，不含 `(ALL) ALL`。
3. **密钥不入库**：`~/.config/genesis/` 下凭据文件 0600，不打印、不提交。
4. **ACL 只增不减**：Tailscale ACL 变更须备份（`world-genesis/genesis-collaboration/evidence/tailscale-acl-backups/`）。
5. **L4 声明纪律**：本体系成熟度为 L4（属主具名采纳）。任何新组件上线前须有实测回执，未验证标 U/UNKNOWN，禁止写 L4。
6. **变更台账强制**：见 §3，跳过台账的配置变更视为违规。

## 7. 常见故障速查（Runbook 摘要）

| 症状 | 处理 | 詳见 |
|---|---|---|
| 节点 9100 不可达但在线 | net-heal 自动重启；告警防抖：连续两轮失败才发 `NetHealUnreachable`（单轮瞬断不告警）；查 `pgrep -f node_exporter` | OPS-HANDBOOK §8.2 |
| tailscaled 掉线 | tailscale-guard 自动恢复（LAN 通道）；`launchctl kickstart -k system/com.tailscale.tailscaled` | §8.1 |
| Prometheus/Grafana 进程不在 | monitor-heal 自动拉起；手动 `tools/fleet-monitor-heal.sh` | §5.5 |
| 备份验证失败 | 查 `backup-verify.jsonl` 明细；TSDB meta.json 路径修正已内置 | §5.3 |
| 服务 dead 但节点活 | 查节点侧服务进程；注册表 `expose` 是否与事实一致 | §8.4 |
| Loki 保留策略不生效 | 需 `retention_enabled: true` + `delete_request_store: filesystem` | §2 |
| i9 再次硬停机/失联 | 到 LXC `genesis-obs-01` 查 `/opt/genesis/monitoring/i9-forensics/data/unit-node-04-*.jsonl` 断流前尾部（`kernel:`/`unknown:`） | §5.5.3 |
| tailscale `Health` 报 `could not connect to ... relay`，节点 tailnet `9100` 超时但 LAN `9100` 200 | 多半是 drop-in 代理指到失效上游；查 `systemctl show tailscaled -p Environment`，用带备份/自动回滚的 `tools/fix-linux-tailscaled-direct.sh`（macOS 用 `fix-mac-tailscaled-plist.sh`）切直连或 `--rollback` | §15.1 |
| `svc:listener-registration` / LISTENER_REVIEW（常显示 stale） | 端口未登记复核，非宕机；在 ops-01 跑 `python3 /usr/local/libexec/work-agent/fleet-listener-status.py`（REVIEW 退出码 1 属正常）看 `unregistered_candidates`；迁移触发故 `last_ts` 不更新≠断流；不要直接 resolve 掩盖 | §8.5 |

## 8. 权威文档索引

| 文档 | 内容 |
|---|---|
| `docs/OPS-HANDBOOK.md` | **运维权威手册（L4，12 章）**：架构、组件、告警、备份、变更、故障处理 |
| `docs/INDEX.md` | 全仓导航 |
| `docs/ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md` | 网络架构规范 |
| `generated/INVENTORY.md` | 机器清单（自动生成） |
| world-genesis `genesis-collaboration/evidence/` | 变更回执与证据（append-only） |
