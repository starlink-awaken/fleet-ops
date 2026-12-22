# unit-mac-03 系统域 LaunchDaemon 迁移（用户域 LaunchAgent → 系统域）

## 背景

2026-12-18 按 unit-mac-04 / studio-01 同一模式（清单 + 模板 + 带备份/回滚的通用安装器 + 只读监控器）准备 unit-mac-03 迁移材料。目标：让不依赖登录会话的服务在重启后无人登录时也能由系统域 LaunchDaemon 拉起。

**当前状态**：清单、模板、README 与契约测试已就绪，远端只读 dry-run **OK（零写入）**；**尚未在 unit-mac-03 实际安装**（远端 `sudo` 需要用户终端输入密码）。

## 只读筛查结论（2026-12-18）

`~/Library/LaunchAgents` 共 37 个 plist；全部 37 个均在清单中给出归属（无遗漏/无重复）：

- **迁移 26 个**为系统域 LaunchDaemon（11 个 keepalive + 15 个 scheduled）；
- **应缺席 1 个**（`ai.modelfleet.d`）：de-mac 轨已把 model-fleet 迁往 `fleet-svc-b`，本机用户域 plist 已被改名 `.plist.retired-de-mac-20261218`（未加载、18690 无监听）⇒ 清单声明它**必须不在本机**，不安装、不复活；
- **退役清理 6 个**（cron 已直接驱动的遗留重复 LaunchAgent 4 个 + 程序体已不存在的 /tmp 调试探针 2 个）；
- **跳过 disabled 2 个**（不迁移、不启用）；
- **留用户域 2 个**（RsRs 应用运行时待核查；offhost 备份因 FileVault Off 持续失败，先不迁入避免监控持续 FAIL）。
- 全局 `/Library/LaunchAgents/` 的 Google Keystone（`com.google.keystone.agent`、`com.google.keystone.xpcservice`）不在 `~/Library/LaunchAgents`，本清单不触碰。

### 迁移的 26 个

| label | 生命周期 | 端口 / 健康检查 | 角色 |
|---|---|---|---|
| `ai.hermes.gateway` | keepalive | — | Hermes 网关（多平台消息/邮件接入） |
| `com.agora.daemon` | keepalive | — | Agora 2.0 守护进程（shell wrapper 拉起 uvicorn 7432） |
| `com.fleetops.lmstudio-ensure-loop` | keepalive | — | LM Studio 保活循环（cron ensure 按 pgrep 跳过运行中进程） |
| `com.kems.cockpit-mcp` | keepalive | 7431（仅端口 pid） | Cockpit KEMS MCP HTTP 服务 |
| `com.l4.governance.watch` | keepalive（`clean_exit_ok`） | — | L4 治理 WatchPaths 事件触发（成功退出后等待，clean_exit_ok） |
| `com.lifeos.pulse` | keepalive | 31337（仅端口 pid） | LifeOS Pulse 服务 |
| `com.omlxc.daemon` | keepalive | — | omlxc 守护进程 |
| `com.omostation.agent-tick-daemon` | keepalive | — | OMO Station agent tick 守护进程（模板补 KeepAlive=true） |
| `com.omostation.embed-node` | keepalive | 18700（仅端口 pid） | OMO embedding 节点（uvicorn） |
| `com.omostation.sunset-redirector` | keepalive | 43910（仅端口 pid） | Panorama sunset 重定向服务（模板补 KeepAlive=true） |
| `com.worldgenesis.node-exporter` | keepalive | 9100 / `http://127.0.0.1:9100/metrics` | node_exporter 指标端点 |
| `com.l4.bet-claim-gc` | scheduled | — | 每日 BET claim 垃圾回收（StartInterval 86400） |
| `com.l4.mail.daemon` | scheduled | — | L4 邮件守护（StartInterval 1800） |
| `com.l4.resident.decision` | scheduled | — | L4 resident decision（StartInterval 120） |
| `com.l4.resident.event-ingest` | scheduled | — | L4 resident event ingest（StartInterval 300） |
| `com.l4.resident.execute` | scheduled | — | L4 resident execute（StartInterval 120） |
| `com.l4.resident.inbox` | scheduled | — | L4 resident inbox（StartInterval 300） |
| `com.l4.resident.promote` | scheduled | — | L4 resident promote（StartInterval 600） |
| `com.l4.resident.signals` | scheduled | — | L4 resident signals（StartInterval 300） |
| `com.local.lms-resident` | scheduled | — | LM Studio 常驻模型轮询（StartInterval 120） |
| `com.omostation.agent-brief-materialize` | scheduled | — | Panorama agent brief 物化（StartInterval 1800） |
| `com.omostation.morning-brief` | scheduled | — | 每日 07:00 晨报生成 |
| `com.omostation.omo-health-refresh` | scheduled | — | 每小时 :17 OMO 健康刷新（24 条 StartCalendarInterval） |
| `com.omostation.spine-daily-ingress` | scheduled | — | 每日 08:00 spine 日度 ingress |
| `com.omostation.zhixing-projection-republisher` | scheduled | — | Zhixing 投影重发布（StartInterval 300） |
| `com.work-agent.maintenance-receipt-sync` | scheduled | — | 每小时 :47 维护回执同步 |

模板口径补充：

- 全部模板统一 `UserName=__USER__`、`EnvironmentVariables.HOME=__HOME__`、不带 `LimitLoadToSessionType`、不写死 `Disabled`；路径占位符 `__USER__` / `__HOME__`；保留原有 `KeepAlive` / `StartInterval` / `StartCalendarInterval` / `WatchPaths` / 环境变量（如 `OMOSTATION_STATE_ROOT`）。
- `com.omostation.agent-tick-daemon` 与 `com.omostation.sunset-redirector` 原 plist 无 `KeepAlive`，模板按常驻服务口径补 `KeepAlive=true` 与 `ThrottleInterval=10`（原为运行中常驻进程）。
- `com.l4.governance.watch` 是 WatchPaths 事件触发作业（原 `KeepAlive={Crashed:true}`），首轮干净退出后停住属正常，清单标 `clean_exit_ok: true`；验收/监控允许 `not running` + 上次退出码 0。
- `com.omostation.embed-node` 日志路径为 `/tmp/embed-node.log`（原 plist 即如此，文件属主 xiamingxing）：预检对「目录非用户属主」仅在世界可写且目标日志文件属主匹配时放行（`/tmp` 1777 场景）。
- `com.fleetops.lmstudio-ensure-loop` 迁移为系统域 keepalive 后，crontab 中每分钟的 `ensure-observation-jobs.sh com.fleetops.lmstudio-ensure-loop` 仍保留：该脚本按 `pgrep -f lmstudio-ensure-loop.sh` 判断，运行中会 skip，不会重复拉起。
- 调研发现（非本迁移范围，建议另立处理）：`ai.hermes.gateway` 的 `~/.hermes/logs/gateway.error.log` 已约 168MB；`com.work-agent.respire-db-offhost` 因 FileVault Off 持续 `BACKUP_FAILED / FILEVAULT_UNVERIFIED`（见留用户域说明）。

### 退役清理 6 个（无替代 LaunchDaemon）

| label | 理由 |
|---|---|
| `com.fleetops.lan-sampler` | 程序体 /tmp/lan_sampler.py 已不存在（launchd 上次退出码 2）；hosts/unit-mac-03/bin/ensure-observation-jobs.sh 的 EXCLUDED 明确标为临时调试探针、不进生产；无替代服务，退役清理。 |
| `com.fleetops.lan-sampler2` | 程序体 /tmp/lan_sampler2.py 已不存在（launchd 上次退出码 2）；同上，临时调试探针，退役清理。 |
| `com.fleetops.lm-drift-pair` | ensure-observation-jobs.sh 的 JOBS 表明该作业已由 cron 每 5 分钟直接驱动（2026-12-09 从 LaunchAgent 改 cron 驱动），用户域同名 LaunchAgent 仍以 StartInterval 300 加载会重复执行；退役用户域 plist，cron 为唯一驱动。 |
| `com.fleetops.lmstudio-resident-guard` | ensure-observation-jobs.sh 的 JOBS 表明该作业已由 cron 每 5 分钟直接驱动；用户域同名 LaunchAgent 以 StartInterval 300 加载属遗留重复项，退役清理。 |
| `com.fleetops.m4-controlplane-parent-observe` | ensure-observation-jobs.sh 的 JOBS 表明该作业已由 cron 每 5 分钟直接驱动；用户域同名 LaunchAgent（12 条分钟 calendar）属遗留重复项，退役清理。 |
| `com.fleetops.m4-model-archive-integrity` | ensure-observation-jobs.sh 的 JOBS 表明该作业已由 cron 每 4 小时 :23 直接驱动；用户域同名 LaunchAgent 属遗留重复项，退役清理。 |

说明：前 4 个的 crontab 驱动行（`ensure-observation-jobs.sh <label>`）保留不动，退役的是遗留的重复 LaunchAgent；`lan-sampler*` 无 cron 驱动、程序体已不存在。

### 应缺席 1 个（de-mac 轨已迁出本机，2026-12-18）

| label | 原角色 | 去向 | 本机证据 |
|---|---|---|---|
| `ai.modelfleet.d` | Model Fleet 控制面 HTTP API（18690） | `fleet-svc-b` 100.120.125.119 | `~/Library/LaunchAgents/ai.modelfleet.d.plist` 已改名 `.plist.retired-de-mac-20261218`；未加载；无系统域 plist；18690 无监听 |

清单 `expect_absent` 段的三处联动：安装器预检遇到它的 plist 即报错（防 apply 装回来）、回滚跳过恢复、监控器确认它确实不在线。模板 `ai.modelfleet.d.plist.tmpl` 保留在同目录只作可回溯记录，**不再安装**。

### 跳过 disabled 2 个

| label | 理由 |
|---|---|
| `com.aetherforge.gateway` | launchctl print-disabled user/501 明确为 disabled，且 launchctl list 无加载；本次不迁移、不启用。 |
| `com.fleetops.lmstudio-service` | launchctl print-disabled user/501 明确为 disabled；cron 的 ensure-observation-jobs.sh com.fleetops.lmstudio-service 会按代理/存活检查用 nohup 拉起，不迁移该 LaunchAgent。 |

### 留用户域 2 个（不迁移、不动）

| label | 理由 |
|---|---|
| `ai.risense.respire.runtime.a663954f73a2dac3e98715ce` | RsRs/Respire 应用托管运行时，调研时未运行（runs=4/exit=0），是否依赖用户会话/钥匙串未核实；暂留用户域，不迁移。 |
| `com.work-agent.respire-db-offhost` | 调研时 runs=6/上次退出码 1：脚本 check_filevault 要求 FileVault On，而本机 fdesetup status = FileVault is Off（BACKUP_FAILED / FILEVAULT_UNVERIFIED）。迁移不改变失败；先保持用户域并把「FileVault 未开导致 offhost 备份失败」作为独立待修问题，避免迁移验收/监控持续 FAIL。 |

## 文件

- `config/unit-mac03-launchd-migration.json`：迁移清单（**26 迁移 + 6 退役废弃 + 2 跳过 + 2 留用户域 + 1 应缺席**）
- `hosts/unit-mac-03/launchd-daemon/<label>.plist.tmpl`：27 个系统域模板（其中 `ai.modelfleet.d` 对应 `expect_absent` 项，只作可回溯记录，不再安装）
- 通用安装器 `scripts/install_launchd_daemons.py`（本机清单通过 `--manifest` 指定）
- 通用监控器 `tools/launchd_daemon_monitor.py`（只读）
- `tests/test_unit_mac03_launchd_daemons.py`：契约测试 + opt-in live 测试

## 安装（尚未执行；需要用户终端输入 sudo 密码）

同步到 unit-mac-03 的 `~/Project/fleet-ops`（只新增/覆盖本迁移相关文件）：

- `config/unit-mac03-launchd-migration.json`
- `hosts/unit-mac-03/launchd-daemon/*.plist.tmpl` 与 `README.md`
- `scripts/install_launchd_daemons.py`
- `tools/launchd_daemon_monitor.py`
- `tests/test_unit_mac03_launchd_daemons.py`

### 1. 只读 dry-run（不需要 root）

```bash
ssh unit-mac-03 'cd ~/Project/fleet-ops && /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac03-launchd-migration.json --dry-run'
```

预检内容：主机名（`unit-mac-03`）、模板渲染与 plist 校验、程序/脚本/工作目录/日志目录属主（世界可写目录例外规则）、既有系统域 daemon 冲突、退役废弃项系统域同名冲突。

### 2. 应用（需要 root；用户终端执行）

```bash
ssh -t unit-mac-03 'cd ~/Project/fleet-ops && sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac03-launchd-migration.json --apply'
```

安装器行为（通用）：创建备份目录 `~/.local/state/fleet-ops/launchd-migration/<UTC时间戳>/`（`backup.json` + `LATEST`，备份涉及的用户域 plist）；退役废弃项 bootout `gui/<uid>`/`user/<uid>` 并重命名为 `<label>.plist.retired-launchd-daemon-<时间戳>`；每个迁移项 bootout 旧用户域/gui/user 与 system，重命名用户域 plist，原子写入 `root:wheel 0644` 的 `/Library/LaunchDaemons/<label>.plist`，`launchctl enable system/<label>` + `bootstrap`；轮询验收至 `--verify-wait`（默认 20s）上限（注册、plist 路径、running/pid、端口归属、HTTP、scheduled 上次退出码、`clean_exit_ok` 干净退出）。

> 提示：本次迁移涉及 26 个 system LaunchDaemon，apply 后首次验收若个别服务仍在预热，可重复运行监控器观察；如某项真实失败，备份目录保留，可用 `--rollback` 整批恢复。回滚时 `expect_absent` 的 `ai.modelfleet.d` 会被跳过（de-mac 已退役它，回滚不得复活），并在 `rollback-*.json` 的 `skipped_decommissioned` 留痕。

### 3. 重启后验证（无人登录）

重启后不登录，直接运行监控器（或从 MBP 远程只读调用）；全部 OK 表示系统域自启成立。

## 回滚

```bash
sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac03-launchd-migration.json --rollback
sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac03-launchd-migration.json --rollback /path/to/backup
```

回滚动作：bootout 系统域 daemon，删除本次新装 plist（若备份里有旧 daemon plist 则恢复并重新 bootstrap）；把备份的用户域 plist 恢复到 `~/Library/LaunchAgents/`；尽力 `launchctl bootstrap gui/<uid> <agent>`；写 `rollback-<时间戳>.json`。不修改 `leave_user_domain` 项与 `skip_disabled` 项。

## 监控

```bash
ssh unit-mac-03 'cd ~/Project/fleet-ops && /usr/bin/python3 tools/launchd_daemon_monitor.py --manifest config/unit-mac03-launchd-migration.json'
ssh unit-mac-03 'cd ~/Project/fleet-ops && /usr/bin/python3 tools/launchd_daemon_monitor.py --manifest config/unit-mac03-launchd-migration.json --json'
```

检查项：system 域已注册与 plist 路径、keepalive 运行态与 pid（`clean_exit_ok` 允许干净退出 0 停住）、声明端口监听 pid 归属、HTTP 健康码、scheduled 上次退出码、用户域残留 plist、退役废弃项用户域 plist 已清理且未加载。退出码 0 全部健康 / 1 有失败 / 2 用法或清单错误。

## 契约测试

```bash
pytest -q tests/test_unit_mac03_launchd_daemons.py
```

可选 live 探测（默认 skip，只读）：`FLEETOPS_LIVE_UNIT_MAC03_DAEMONS=1 pytest -q tests/test_unit_mac03_launchd_daemons.py`。
