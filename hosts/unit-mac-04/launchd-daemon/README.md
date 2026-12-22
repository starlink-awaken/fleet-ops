# unit-mac-04 系统域 LaunchDaemon 迁移（用户域 LaunchAgent → 系统域）

## 背景

2026-12-18 重启复核：unit-mac-04 重启后 0 个 console 用户登录时，17 个用户域 LaunchAgent 不会加载；系统域 LaunchDaemon（如先前迁移的 `com.fleetops.doc-backup-tunnel`）照常自启。因此把其余不依赖登录会话的用户域 LaunchAgent 迁到 `/Library/LaunchDaemons`。

**当前状态（2026-12-18）**：已在 unit-mac-04 实际安装（用户终端 `sudo ... --apply`，备份目录 `/Users/xiamingxing/.local/state/fleet-ops/launchd-migration/20261218T024457Z`，`installed` 14 / `retired` 2 / `errors` [] / `warnings` []）。首次验收 4 项失败的原因与处置：`flash-next` 是 5s 验收窗口内模型预热未完成（轮询等待后正常）；`t01-watchdog` 为观察窗结束干净退出 0（清单 `clean_exit_ok`）；`com.kos.cycle` 为短周期 KeepAlive 作业的运行间隙（原用户 plist 同语义）；`com.kos.web` 为旧用户域孤儿进程 pid 2021 占用 8766 导致系统域 `EADDRINUSE`（已 `kill 2021`，系统域自动拉起并监听 8766）。验收/监控口径已按上述语义更新并同步到 mac-04。

**2026-12-18 de-mac 轨对齐**：并行的 de-mac 轨把本机 5 个服务迁往新主机 `fleet-svc-a`/`fleet-svc-b`，本机 `/Library/LaunchDaemons/` 下对应的 5 个 plist 被改名为 `*.plist.retired-de-mac-20261218`（`system/<label>` 未注册、18637/18634/18636 无监听）。这 5 项已从清单的 `daemons` 改列为 `expect_absent`（**必须不在本机**：不安装、不复活、监控确认不在线），迁移项由 14 变 9。最新只读监控：`9/9 healthy, retired 2/2, absent 5/5` ⇒ `RESULT: OK`（对齐前这 5 项报 `not-registered` 使整轮 FAILED，属误报）。

## 排查与去重结论（17 → 9 迁移 + 2 退役 + 1 跳过 + 5 应缺席）

原 17 个用户域 LaunchAgent 的去向：

- 1 个 `com.fleetops.doc-backup-tunnel` 已先前单独迁为系统域 LaunchDaemon（模板同目录，但**不在本迁移清单内**，本安装器不会触碰）；
- **9 个**迁为系统域 LaunchDaemon（清单 `daemons`）；
- 2 个与既有系统域服务重复，**退役**（清单 `retire_duplicates`，迁移时只移走用户域 plist，不创建 daemon）；
- 1 个被 launchd 标记为 disabled，**不迁移**（清单 `skip_disabled`）；
- **5 个**已被 de-mac 轨迁出本机，**应缺席**（清单 `expect_absent`：不安装、不复活、监控确认不在线）。

> 原 14 项迁移表里有 5 项在 2026-12-18 被 de-mac 轨退役（见"应缺席"节）；模板保留在同目录作为可回溯记录，但清单不再把它们列为 `daemons`。

### 迁移的 9 个

| label | 角色 | 生命周期 | 端口 / 健康检查 |
|---|---|---|---|
| `ai.modelfleet.d` | Model Fleet 服务 | keepalive | 18690 / `http://127.0.0.1:18690/health` |
| `com.fleetops.logrotate` | 每日 03:40 日志轮转 | scheduled | — |
| `com.genesis.bark-bridge` | Genesis 告警 Bark 桥 | keepalive | 9098 / `http://127.0.0.1:9098/health` |
| `com.genesis.restore-drill` | 每月 1 日 04:30 恢复演练 | scheduled | — |
| `com.kos.cycle` | KOS 周期维护 | keepalive（StartInterval 1800） | — |
| `com.kos.web` | KOS Web | keepalive | 8766 / `http://127.0.0.1:8766/api/v1/health` |
| `com.local.tailnet-forward` | tailnet 9000 透明转发 | keepalive | 9000（无 HTTP） |
| `com.local.work-agent.flash-next` | flash-next 推理服务 | keepalive | 18186（无 HTTP） |
| `com.worldgenesis.t01-watchdog` | T01 观测 watchdog | keepalive | — |

### 退役 2 个（去重）

| 退役 label | 替代系统域服务 | 理由 |
|---|---|---|
| `sh.brew.tailscale` | `com.tailscale.tailscaled` | 系统域 tailscaled 已以 root 运行同一二进制；用户域再起一份会争抢 state/socket |
| `com.omlx.server` | `com.local.work-agent.studio-omlx-headless` | 两者都绑定 `127.0.0.1:8000`（实测系统域进程监听 8000）；用户域 `run-server.sh` 也绑 8000，迁成第二个 daemon 会端口冲突 |

### 跳过 1 个

- `com.kos.indexer`：`launchctl print-disabled user/501` 显示为 `disabled`；不迁移、不启用。

### 应缺席 5 个（de-mac 轨已迁出本机，2026-12-18）

清单 `expect_absent` 段声明：**本机必须没有这些服务**。安装器预检遇到它们的 plist 会直接报错（防止 apply 装回来），回滚不会复活它们，监控器逐项确认未注册 / 无系统域 plist / 无用户域 plist / 端口无监听。

| label | 原角色 | 去向 | 本机证据 |
|---|---|---|---|
| `com.fleetops.fleet-hub` | fleet 只读门户 / 告警面（18637） | `fleet-svc-b` 100.120.125.119 | plist 改名 `.plist.retired-de-mac-20261218`；system 未注册；18637 无监听 |
| `com.fleetops.ops-console` | 运维控制台（18634） | `fleet-svc-a` 100.124.26.48 | 同上；18634 无监听 |
| `com.fleetops.services-api` | 服务发现 / 告警 API（18636） | `fleet-svc-b` 100.120.125.119 | 同上；18636 无监听 |
| `com.omostation.agora-sse` | Agora MCP SSE | de-mac 轨本机退役 | plist 改名；system 未注册；无用户域 plist |
| `com.omostation.cockpit-dashboard` | Cockpit dashboard | de-mac 轨本机退役 | plist 改名；system 未注册；无用户域 plist |

> 注册表仍把 `cockpit`（unit-mac-04:8090）与 `agora-sse`（unit-mac-04:7431）记为本机服务，与上述退役状态不一致 ⇒ 已登记给 de-mac 轨补更新（本迁移不修改他轨文件）。

### 模板统一口径

- 落点 `/Library/LaunchDaemons/<label>.plist`；`UserName=xiamingxing`；不带 `LimitLoadToSessionType`；
- 显式 `EnvironmentVariables.HOME=/Users/xiamingxing`（保留原有 PATH，缺失时补标准 PATH）；所有路径绝对化（模板占位符 `__USER__` / `__HOME__`）；
- KeepAlive 类补 `ThrottleInterval`；原 `Disabled` 字段不写入模板；
- 模板目录 `hosts/unit-mac-04/launchd-daemon/` 内同时有 `com.fleetops.doc-backup-tunnel.plist.tmpl`，不在本迁移清单内。

## 文件

- `config/unit-mac04-launchd-migration.json`：迁移清单（**9 迁移 + 2 退役 + 1 跳过 + 5 应缺席**，含端口/HTTP 健康元数据）
- `hosts/unit-mac-04/launchd-daemon/<label>.plist.tmpl`：14 个系统域模板（其中 5 个对应 `expect_absent` 项，只作可回溯记录，不再安装）
- `scripts/install_launchd_daemons.py`：通用清单驱动安装器（`--manifest` 指定清单，默认只读 dry-run，`--apply` / `--rollback` 需 root）
- `scripts/install_unit_mac04_launchd_daemons.py`：unit-mac-04 兼容入口（默认使用本机清单，等价于通用安装器 `--manifest config/unit-mac04-launchd-migration.json`）
- `tools/launchd_daemon_monitor.py`：通用只读监控器（`--manifest` 指定清单）
- `tools/unit_mac04_daemon_monitor.py`：unit-mac-04 兼容入口（默认使用本机清单）
- `tests/test_unit_mac04_launchd_daemons.py`：契约测试 + opt-in live 测试

## 安装（unit-mac-04 已执行；其余命令供重放/复核，需要用户终端输入 sudo 密码）

unit-mac-04 的 `~/Project/fleet-ops` 不是 git 仓库，需要先把以下文件同步到 mac-04 对应路径（2026-12-18 已同步并逐文件 `shasum -a 256` 比对通过）：

- `config/unit-mac04-launchd-migration.json`
- `hosts/unit-mac-04/launchd-daemon/*.plist.tmpl`（含 doc-backup 既有模板）
- `scripts/install_launchd_daemons.py` + `scripts/install_unit_mac04_launchd_daemons.py`
- `tools/launchd_daemon_monitor.py` + `tools/unit_mac04_daemon_monitor.py`

### 1. 只读 dry-run（不需要 root）

```bash
ssh unit-mac-04 'cd ~/Project/fleet-ops && /usr/bin/python3 scripts/install_unit_mac04_launchd_daemons.py --dry-run'
```

预检内容：主机名、模板渲染与 plist 校验、程序/工作目录/日志目录属主、既有系统域 daemon 冲突（内容不同需 `--force`）、退役替代服务运行状态与 8000 端口归属。

### 2. 应用（需要 root）

```bash
ssh -t unit-mac-04 'cd ~/Project/fleet-ops && sudo /usr/bin/python3 scripts/install_unit_mac04_launchd_daemons.py --apply'
```

安装器行为：

1. 创建备份目录 `~/.local/state/fleet-ops/launchd-migration/<UTC时间戳>/`，写 `backup.json` 与 `LATEST` 指针，备份旧用户域 plist（`<label>.agent.plist`）与既有系统域 plist（`<label>.daemon.plist`）；
2. 退役重复项：bootout 用户域/gui 域并重命名用户域 plist 为 `<label>.plist.retired-launchd-daemon-<时间戳>`；
3. 每个迁移项：bootout 旧用户域/gui/user 与 system；重命名用户域 plist；原子写入 `root:wheel 0644` 的 `/Library/LaunchDaemons/<label>.plist`；`launchctl enable system/<label>` + `launchctl bootstrap system <path>`；
4. 轮询验收至 `--verify-wait`（默认 20s）上限（注册、plist 路径、running/pid、端口归属、HTTP 200；短周期 KeepAlive 作业允许 `spawn scheduled` + 上次退出码 0；清单标记 `clean_exit_ok` 的作业允许干净退出 0 后停住）；仍有失败退出码 1，备份保留。

### 3. 重启后验证（无人登录）

重启后不登录，直接运行监控器；全部 OK 表示系统域自启成立。

## 回滚

```bash
sudo /usr/bin/python3 scripts/install_unit_mac04_launchd_daemons.py --rollback
sudo /usr/bin/python3 scripts/install_unit_mac04_launchd_daemons.py --rollback /path/to/backup
```

回滚动作：bootout 系统域 daemon，删除本次新装 plist（若备份里有旧 daemon plist 则恢复并重新 bootstrap）；把备份的用户域 plist 恢复到 `~/Library/LaunchAgents/`（chown 回用户）；尽力 `launchctl bootstrap gui/<uid> <agent>`（无 console 会话失败属正常，登录后自动加载）；写 `rollback-<时间戳>.json`。不触碰 `com.kos.indexer`，也不修改 `.retired-launchd-daemon-*` 归档文件。

**`expect_absent` 的 5 项在回滚时被跳过**（不复活用户域 plist、不重建系统域 daemon），并在 `rollback-<时间戳>.json` 的 `skipped_decommissioned` 中留痕——它们已被 de-mac 轨退役，回滚本批不得把它们请回来。

## 监控

本机（mac-04）：

```bash
/usr/bin/python3 tools/unit_mac04_daemon_monitor.py
/usr/bin/python3 tools/unit_mac04_daemon_monitor.py --json
/usr/bin/python3 tools/unit_mac04_daemon_monitor.py --no-http
/usr/bin/python3 tools/unit_mac04_daemon_monitor.py --notify
```

从 MBP 远程只读调用：

```bash
ssh unit-mac-04 'cd ~/Project/fleet-ops && /usr/bin/python3 tools/unit_mac04_daemon_monitor.py --json'
```

检查项：system 域已注册与 plist 路径、keepalive 运行态与 pid（允许短周期作业的 `spawn scheduled` 且上次退出码 0；`clean_exit_ok` 作业允许干净退出 0 后停住）、声明端口监听 pid 归属、HTTP 健康码、scheduled 上次退出码、用户域残留 plist、退役项替代服务运行与端口归属、**`expect_absent` 项确认确实不在线**（未注册 / 无系统域 plist / 无用户域 plist / 端口无监听）。退出码 0 全部健康 / 1 有失败 / 2 用法或清单错误。

`--notify` 为可选：调用 `tools/notify.py send --host unit-mac-04 --check launchd-daemons ...`（异常）或 `resolve`（恢复）；`FLEETOPS_NOTIFY_PYTHON` 可指定解释器（默认优先 `~/.local/bin/python3.13`）。

## 契约测试

```bash
.venv/bin/pytest tests/test_unit_mac04_launchd_daemons.py
```

可选 live 探测（默认 skip，只读）：`FLEETOPS_LIVE_UNIT_MAC04_DAEMONS=1 .venv/bin/pytest tests/test_unit_mac04_launchd_daemons.py`。
## ⚠ Tailscale 控制面代理依赖（2026-12-18 断网事件暴露）

本机的 Tailscale 节点要连控制面 `controlplane.tailscale.com` 与 DERP 中继。单位站出口（192.168.77.1 的 VOLANS OpenWrt WAN）一旦不转发，直连必败 ⇒ 本机就会**掉出 tailnet**。

- 现状：**本机 `/Library/LaunchDaemons/com.tailscale.tailscaled.plist` 没有 `EnvironmentVariables`（`HTTP_PROXY` 等）** ⇒ 只能直连 ⇒ 出口一断即离线（2026-12-18 约 16:14 后实测 `offline`，`tailscale ping` 超时）。
- 对照：unit-mac-02 / unit-mac-03 的 tailscaled plist **带** `HTTP_PROXY=http://192.168.77.10:17890`（exec-host-01 上的控制面专用代理）⇒ 出口断时仍能借代理上线。
- 隐患：**任何工具重写该 plist 都会再丢一次**（unit-mac-04 那份在 2026-12-14 15:20 被重写后就丢了，同目录留 `.bak-controlplane-20261211-095306`）。

修复（需要 root；远端 `sudo` 需交互密码 ⇒ 由用户在终端执行）：

```bash
sudo bash ~/Project/fleet-ops/tools/enable-macos-tailscale-proxy.sh
```

脚本动作：预检 `192.168.77.10:17890 → controlplane.tailscale.com`（不通即中止、不写盘）→ 备份 plist 到 `/var/backups/fleet-ops/` → 注入 8 条 proxy 变量（`no_proxy` 只放行本地/局域网/tailnet，**不放行自建 DERP**）→ `bootout`/`bootstrap` 重载 → 轮询到 `Online=True 且 Health=[]` 才退出。

✅ **已注入（2026-12-19 07:19）**：用户在本地终端跑 `ssh -t unit-mac-04 'sudo -v && sudo bash -c "nohup bash ~/Project/fleet-ops/tools/enable-macos-tailscale-proxy.sh > /tmp/inject-mac04.log 2>&1 < /dev/null &"'` ⇒ 预检 `HTTP=302` → 备份 `/var/backups/fleet-ops/com.tailscale.tailscaled.plist.bak-20261219-071907` → plist 注入 **8 条 proxy 变量**（`plutil -lint` = OK）→ `bootstrap OK (attempt 1)`（**未触发 EIO 5**）→ 终态 **`Online=True` / `Health=[]`**（Relay=`bjc`，tailnet IP `100.106.3.109` 未变）。
⇒ **代理确已被使用**（tailscaled 日志实证）：`tshttpproxy: CONNECT response from http://192.168.77.10:17890 for target "controlplane.tailscale.com:443" : 200 Connection Established`；`derphttp: CONNECT dial to derp.fshwjw.top:8443: 200`
⇒ **第三方交叉验证**（exec-host-01 的 `ts-controlplane-proxy` 日志）：`peer=192.168.77.204 target=derp.fshwjw.top:8443 via=direct` ⇒ 自建 DERP 也走了代理，符合 §0.61 的 NO_PROXY 口径。
⚠ 附带观察：tailscaled 偶发 `proxyconnect tcp: failed to resolve "192.168.77.10" … doesn't match expected "controlplane.tailscale.com"`，出现在 `falling back to DNS` 的**降级路径**上（该路径依赖 DNS，而单位站 DNS 仍坏 ⇒ 降级必败属预期）；主代理路径同一时刻拿到 200 ⇒ 不影响在线状态。


⚠ **执行顺序有硬依赖**：预检是硬闸——2026-12-18 16:5x 实测该预检为 `http=000 / 8s`（单位出口未恢复、代理上游全断）⇒ 脚本此刻会主动中止且**不写盘** ⇒ 先恢复单位出口，预检通过后再跑本命令。

验证：

```bash
plutil -p /Library/LaunchDaemons/com.tailscale.tailscaled.plist | grep -i proxy
/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock status | head -3
```

⚠ 本清单的 launchd 迁移**不会**影响它：安装器的 `retire_duplicates` 只把用户域 plist 改名退役并 bootout 用户域作业，**不写替代服务 plist**。

事件完整取证：`docs/INCIDENT-2026-12-18-unit-site-network-outage.md`。

