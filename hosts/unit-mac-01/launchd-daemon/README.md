# studio-01（hostname `unit-mac-01`）系统域 LaunchDaemon 迁移（用户域 LaunchAgent → 系统域）

## 背景

2026-12-18 按 unit-mac-04 已验证的同一模式（清单 + 模板 + 带备份/回滚的安装器 + 只读监控器）准备 studio-01 的迁移材料。目标：让不依赖登录会话的常驻服务在重启后无人登录时也能由系统域 LaunchDaemon 拉起。

**当前状态**：本轮只在 fleet-ops 仓库内准备清单、模板、README 与契约测试；**尚未在 studio-01 实际安装**（远端 `sudo` 需要用户终端输入密码）。

## 只读筛查结论（2026-12-18）

`~/Library/LaunchAgents` 共 9 个 plist（`launchctl print-disabled user/501` 无第三方 disabled）：

- 2 个迁为系统域 LaunchDaemon（清单 `daemons`）；
- 1 个与既有系统域服务同 label 重复，**退役用户域项**（清单 `retire_duplicates`）；
- 1 个已废弃空壳，**退役清理**（清单 `retire_obsolete`）；
- 5 个有意留用户域（清单 `leave_user_domain`，本安装器不触碰）。

### 迁移的 2 个

| label | 角色 | 生命周期 | 端口 / 健康检查 |
|---|---|---|---|
| `ai.modelfleet.d` | Model Fleet 控制面 HTTP API | keepalive | 18690 / `http://127.0.0.1:18690/health` |
| `com.worldgenesis.node-exporter` | node_exporter 指标端点 | keepalive | 9100 / `http://127.0.0.1:9100/metrics` |

注意事项：

- `ai.modelfleet.d` 的 plist 存在于用户域目录，但调研时 `launchctl list` 未加载、18690 无监听、日志停在 12-16；迁移到系统域并 `bootstrap` 会按声明的 `RunAtLoad + KeepAlive` 把它恢复为常驻服务。预检会校验程序/脚本/日志目录存在；apply 后验收要求 18690 由 launchd pid 监听且 `/health` 返回 200。
- **观察项（de-mac 轨，2026-12-18）**：并行的 de-mac 轨把 model-fleet 迁往 `fleet-svc-b`，且已在 unit-mac-03 退役同名服务（`ai.modelfleet.d` 清单项改为 `expect_absent`）。**本机的 plist 未被 de-mac 触碰**（仍在用户域、18690 无监听），因此本机仍列为迁移项而非 `expect_absent`——若 de-mac 后续在本机也做退役，需同步把本清单项改为 `expect_absent`（否则 apply 会把已退役服务重新装成系统域 daemon）。
- `com.worldgenesis.node-exporter` 调研时正在用户域运行（监听 `:9100`，`/metrics` 200）；迁移时会先 bootout 用户域再 bootstrap 系统域，避免双跑。
- 两个服务都不依赖 GUI 会话、不读钥匙串/内联密钥。

### 退役 1 个（去重，同 label）

| 退役 label | 替代系统域服务 | 理由 |
|---|---|---|
| `com.fleetops.logrotate` | `system/com.fleetops.logrotate`（同 label） | 系统域 `/Library/LaunchDaemons/com.fleetops.logrotate.plist` 已配置每日 03:40 跑 `uv --script tools/rotate_logs.py`（调研时 `runs=8`、上次退出码 0）；用户域同 label 同为 03:40 但跑旧 `tools/run-rotate-logs.sh`，且调研时 `launchctl list` 显示上次退出码 1。保留系统域，退役用户域重复项。清单标记 `allow_idle_replacement: true`：替代服务是 scheduled 类型，允许处于 `not running` 空闲态（但必须已注册、跑过且上次退出码干净）。 |

### 退役清理 1 个（废弃）

| 退役 label | 理由 |
|---|---|
| `com.user.mount-shared-disks` | `~/.local/bin/mount-shared-disks.sh` 已 decommissioned（`UUIDS=()` 空循环，注释注明外置盘已迁 MBP master storage），launchd 每 60s 空跑且调研时上次退出码 1。无替代服务，直接退役清理。 |

### 留用户域 5 个（不迁移、不动）

| label | 理由 |
|---|---|
| `com.yetone.magpie.serve` | plist 内联 `MAGPIE_WEB_KEY` 密钥（**不复制其值到仓库/模板**）及代理环境变量；迁系统域前需先做密钥注入解耦，本轮暂留用户域。 |
| `ai.multica.daemon` | `ManagedBy Multica.app`（GUI 应用托管），不属于独立常驻服务迁移范围。 |
| `com.google.GoogleUpdater.wake` | Google Updater 用户会话组件。 |
| `com.google.keystone.agent` | Google Keystone 用户会话组件。 |
| `com.google.keystone.xpcservice` | Google Keystone XPC 组件。 |

### 模板统一口径

- 落点 `/Library/LaunchDaemons/<label>.plist`；`UserName=xiamingxing`；不带 `LimitLoadToSessionType`；
- 显式 `EnvironmentVariables.HOME=__HOME__` 并补标准 PATH；所有路径绝对化（占位符 `__USER__` / `__HOME__`）；
- 保留原 `KeepAlive` 语义，补 `ThrottleInterval=10`；不写死 `Disabled` 键。

## 文件

- `config/unit-mac01-launchd-migration.json`：迁移清单（2 迁移 + 1 退役去重 + 1 退役废弃 + 5 留用户域）
- `hosts/unit-mac-01/launchd-daemon/<label>.plist.tmpl`：2 个系统域模板
- 通用安装器 `scripts/install_launchd_daemons.py`（本机清单通过 `--manifest` 指定）
- 通用监控器 `tools/launchd_daemon_monitor.py`（只读）
- `tests/test_unit_mac01_launchd_daemons.py`：契约测试 + opt-in live 测试

## 安装（尚未执行；需要用户终端输入 sudo 密码）

studio-01 的 `~/Project/fleet-ops` 是独立 git checkout 且存在其他轨的 staged 修改；同步时只新增/覆盖本迁移相关文件，不要 reset/checkout 该工作区。需要同步到 studio-01：

- `config/unit-mac01-launchd-migration.json`
- `hosts/unit-mac-01/launchd-daemon/*.plist.tmpl` 与 `README.md`
- `scripts/install_launchd_daemons.py`
- `tools/launchd_daemon_monitor.py`

### 1. 只读 dry-run（不需要 root）

```bash
ssh studio-01 'cd ~/Project/fleet-ops && /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac01-launchd-migration.json --dry-run'
```

预检内容：主机名（`unit-mac-01`）、模板渲染与 plist 校验、程序/脚本/日志目录属主、既有系统域 daemon 冲突、退役替代服务状态（`allow_idle_replacement` 允许 scheduled 空闲态）、退役废弃项系统域同名冲突。

### 2. 应用（需要 root；用户终端执行）

```bash
ssh -t studio-01 'cd ~/Project/fleet-ops && sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac01-launchd-migration.json --apply'
```

安装器行为：

1. 创建备份目录 `~/.local/state/fleet-ops/launchd-migration/<UTC时间戳>/`，写 `backup.json` 与 `LATEST` 指针，备份涉及的用户域 plist（`<label>.agent.plist`）；对同 label 替代服务不备份、不重写既有系统域 plist；
2. 退役去重/废弃项：bootout `gui/<uid>` 与 `user/<uid>` 域并重命名用户域 plist 为 `<label>.plist.retired-launchd-daemon-<时间戳>`；
3. 每个迁移项：bootout 旧用户域/gui/user 与 system；重命名用户域 plist；原子写入 `root:wheel 0644` 的 `/Library/LaunchDaemons/<label>.plist`；`launchctl enable system/<label>` + `launchctl bootstrap system <path>`；
4. 轮询验收至 `--verify-wait`（默认 20s）上限（注册、plist 路径、running/pid、端口归属、HTTP 200；scheduled 类检查上次退出码；`clean_exit_ok` 允许干净退出 0）；仍有失败退出码 1，备份保留。

### 3. 重启后验证（无人登录）

重启后不登录，直接运行监控器（或从 MBP 远程只读调用）；全部 OK 表示系统域自启成立。

## 回滚

```bash
sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac01-launchd-migration.json --rollback
sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac01-launchd-migration.json --rollback /path/to/backup
```

回滚动作：bootout 系统域 daemon，删除本次新装 plist（若备份里有旧 daemon plist 则恢复并重新 bootstrap）；把备份的用户域 plist 恢复到 `~/Library/LaunchAgents/`；尽力 `launchctl bootstrap gui/<uid> <agent>`（无 console 会话失败属正常）；写 `rollback-<时间戳>.json`。不修改 `leave_user_domain` 项，不修改既有同 label 系统域 `com.fleetops.logrotate.plist`。

## 监控

```bash
ssh studio-01 'cd ~/Project/fleet-ops && /usr/bin/python3 tools/launchd_daemon_monitor.py --manifest config/unit-mac01-launchd-migration.json'
ssh studio-01 'cd ~/Project/fleet-ops && /usr/bin/python3 tools/launchd_daemon_monitor.py --manifest config/unit-mac01-launchd-migration.json --json'
```

检查项：system 域已注册与 plist 路径、keepalive 运行态与 pid、声明端口监听 pid 归属、HTTP 健康码、scheduled 上次退出码、用户域残留 plist；退役去重项替代服务状态（`allow_idle_replacement` 允许 scheduled 空闲态但要求跑过且上次退出干净）；退役废弃项用户域 plist 已清理且未在 `gui/<uid>` 加载。退出码 0 全部健康 / 1 有失败 / 2 用法或清单错误。

## 契约测试

```bash
pytest -q tests/test_unit_mac01_launchd_daemons.py
```

可选 live 探测（默认 skip，只读）：`FLEETOPS_LIVE_UNIT_MAC01_DAEMONS=1 pytest -q tests/test_unit_mac01_launchd_daemons.py`。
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

✅ **已注入（2026-12-19 07:19）**：用户在本地终端跑 `ssh -t unit-mac-01 'sudo -v && sudo bash -c "nohup bash ~/Project/fleet-ops/tools/enable-macos-tailscale-proxy.sh > /tmp/inject-mac01.log 2>&1 < /dev/null &"'` ⇒ 预检 `HTTP=302` → 备份 `/var/backups/fleet-ops/com.tailscale.tailscaled.plist.bak-20261219-071951` → plist 注入 **8 条 proxy 变量**（`plutil -lint` = OK）→ `bootstrap OK (attempt 1)`（**未触发 EIO 5**）→ 终态 **`Online=True` / `Health=[]`**（Relay=`shanghai`，tailnet IP `100.85.78.34` 未变）。
⇒ **代理确已被使用**（tailscaled 日志实证）：`tshttpproxy: using proxy "http://192.168.77.10:17890" for URL: "https://controlplane.tailscale.com/"`；`CONNECT response … "controlplane.tailscale.com:443" : 200 Connection Established`；`derphttp: CONNECT dial to derp.fshwjw.top:8443: 200`；`magicsock: home is now derp-900 (shanghai)`；`2 active derp conns: derp-900=cr3s,wr42ms derp-901=cr0s,wr0s`
⇒ **第三方交叉验证**（exec-host-01 的 `ts-controlplane-proxy` 日志）：`peer=192.168.77.202 target=controlplane.tailscale.com:443 via=socks5://127.0.0.1:17892` ⇒ 自建 DERP 也走了代理，符合 §0.61 的 NO_PROXY 口径。
⚠ 附带观察：tailscaled 偶发 `proxyconnect tcp: failed to resolve "192.168.77.10" … doesn't match expected "controlplane.tailscale.com"`，出现在 `falling back to DNS` 的**降级路径**上（该路径依赖 DNS，而单位站 DNS 仍坏 ⇒ 降级必败属预期）；主代理路径同一时刻拿到 200 ⇒ 不影响在线状态。


⚠ **执行顺序有硬依赖**：预检是硬闸——2026-12-18 16:5x 实测该预检为 `http=000 / 8s`（单位出口未恢复、代理上游全断）⇒ 脚本此刻会主动中止且**不写盘** ⇒ 先恢复单位出口，预检通过后再跑本命令。

验证：

```bash
plutil -p /Library/LaunchDaemons/com.tailscale.tailscaled.plist | grep -i proxy
/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock status | head -3
```

⚠ 本清单的 launchd 迁移**不会**影响它：安装器的 `retire_duplicates` 只把用户域 plist 改名退役并 bootout 用户域作业，**不写替代服务 plist**。

事件完整取证：`docs/INCIDENT-2026-12-18-unit-site-network-outage.md`。

