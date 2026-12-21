# unit-mac-02 系统域 LaunchDaemon 迁移（用户域 LaunchAgent → 系统域）

## 背景

2026-12-18 按 unit-mac-04 / studio-01 / unit-mac-03 / control-01 同一模式（清单 + 模板 + 带备份/回滚的通用安装器 + 只读监控器）准备 unit-mac-02 的迁移材料。目标：让不依赖登录会话的服务在重启后无人登录时也能由系统域 LaunchDaemon 拉起。

**当前状态（2026-12-19 07:4x 实测订正）**：**已实际安装完成** —— 首次 apply 于 **2026-12-18 16:18** 执行完毕，回执在 `~/.local/state/fleet-ops/launchd-migration/20261218T081814Z/backup.json`（`installed` 4 项全装、`killed_port_holders` = 16252/84606/84610/86453、4 个用户域 plist 已退役为 `*.retired-launchd-daemon-20261218T081814Z`）。**实测终态：`4/4 healthy, retired 0/0, absent 0/0, leave 3/3 ⇒ RESULT: OK`**（4 个系统域作业 `runs = 1 / last exit code = (never exited)`，四个 HTTP 健康口全 200）。⚠ 本节下方「安装（尚未执行）」是 **2026-12-18 写完 apply 之前的旧文案**，命令本身仍然有效（用于强制重装 / 回滚演练），但请以本段与下方的「执行记录」为准。

### 执行记录（2026-12-19 07:4x 复核，只读 + 零风险同步）

- **主机可达性**：⚠ **tailnet 路径不通** —— `tailscale status` 显示 unit-mac-02 `active; relay "tok"` 有真实流量，但 `tailscale ping 100.124.50.75` 三次全部 `timed out / no reply`，SSH 5 次全部 `Operation timed out`。⇒ **只有站点 LAN 路径可用**：`192.168.77.200`（MAC `bc:89:c1:d8:b6:83`，与台账登记的 unit-mac-02 一致；banner `SSH-2.0-OpenSSH_10.5`）。⇒ 远程操作须经跳板：`ssh -J exec-host-01 xiamingxing@192.168.77.200 ...`（`ssh unit-mac-02` 直连会超时）。
- **文件一致性（仓内 vs 远端 sha256）**：`config/unit-mac02-launchd-migration.json`、`tools/launchd_daemon_monitor.py`、4 个模板 **全部逐字节一致**；**唯一不一致的是 `scripts/install_launchd_daemons.py`**（远端 `bbec32785e32…` = 12-18 旧版；仓内 `d6ccad511906…` = 硬化版）⇒ **已同步，sha256 复核一致**（`SYNC_SHA256_OK`）。
- **回滚预演（只读、零写入、不需 root，新安装器跑通）**：`--rollback --dry-run` ⇒ `gui_domain_available: true`、`system_plists_present` 4 项、`retired_agents_present` 4 项、`gui_bootstrap_targets` 4 项、`reinstall_on_next_apply` 4 项、`fresh_on_next_apply` 空 ⇒ **回滚路径完好**，真回滚可一次把 4 项自举回 gui/501。
- **屏幕状态**：`IOConsoleLocked => false`（**未锁屏**）⇒ 授权框可见、可直接应答。

主机口径：hostname `unit-mac-02`（SSH 走 LAN `192.168.77.200`，Tailscale `100.124.50.75`），macOS 27.2，uid 501 / xiamingxing。

## 只读筛查结论（2026-12-18）

`~/Library/LaunchAgents` 共 7 个 plist（无 `.retired-*` 归档），全部 7 个均在清单中给出归属：

- **迁移 4 个**为系统域 LaunchDaemon；
- **留用户域 3 个**（应用/工具自管，或属策略变更）；
- 无退役去重、无退役废弃、无 disabled 跳过（`launchctl print-disabled user/501` 显示这 7 个均为 enabled）。

`/Library/LaunchAgents`（全局）为空；`/Library/LaunchDaemons` 已有 10 个系统域服务（code-server 3000、splash 8001/8002、omlx 8000、work-agent 系列定时作业、caffeinate、tailscaled），不在本批范围。

### 关键发现：4 个服务处于崩溃循环，端口被孤儿进程占着

| label | launchd 状态 | 实测 | 端口 | 占用者 |
|---|---|---|---|---|
| `ai.modelfleet.d` | `spawn scheduled` | runs=17627 / last exit code=1 | 18690 | pid 16252（Dec 16 14:28 起，ppid=1） |
| `com.worldgenesis.memory-hub` | `spawn scheduled` | runs=17629 / exit 1 | 8090 | pid 84606（Dec 10 16:08 起，ppid=1） |
| `com.worldgenesis.memory-hub-public` | `spawn scheduled` | runs=17629 / exit 1 | 8091 | pid 84610（Dec 10 16:08 起，ppid=1） |
| `com.worldgenesis.node-exporter` | `spawn scheduled` | runs=17733 / exit 1 | 9100 | pid 86453（Dec 12 09:58 起，ppid=1） |

根因：用户域 LaunchAgent 退出登录后**遗留了 ppid=1 的孤儿进程**继续占着端口；下次登录时 launchd 拉起自己的实例绑不上端口（EADDRINUSE）→ 退出码 1 → 高频重试（10 天累计 1.7 万次）。真正在服务的其实是那批孤儿进程（HTTP 200 / metrics 200 都是它们应答的），launchd 自己的作业一直在失败。

这正是"迁到系统域"要根治的病：系统域 LaunchDaemon 不依赖登录会话，也不会在退出登录后留下孤儿。

### 迁移的 4 个

| label | 角色 | 生命周期 | 端口 / 健康检查 |
|---|---|---|---|
| `ai.modelfleet.d` | Model Fleet 控制面 HTTP API | keepalive | 18690 / `http://127.0.0.1:18690/health` |
| `com.worldgenesis.memory-hub` | Memory Hub 私有实例 | keepalive | 8090 / `http://127.0.0.1:8090/api/types` |
| `com.worldgenesis.memory-hub-public` | Memory Hub 公开实例 | keepalive | 8091 / `http://127.0.0.1:8091/api/types` |
| `com.worldgenesis.node-exporter` | node_exporter 指标端点 | keepalive | 9100 / `http://127.0.0.1:9100/metrics` |

### 留用户域 3 个

| label | 理由 |
|---|---|
| `ai.multica.daemon` | Multica.app 自管（程序在 `/Applications/Multica.app` 内，plist 随应用安装/升级改写）→ 迁移会产生漂移 |
| `com.t3tools.t3code.service` | t3 工具自管（程序在 `~/.t3/runtime/versions/0.1.7/t3`，plist 由 `T3_BOOT_SERVICE_UNIT` 指向，升级即改写）→ 迁移会产生漂移 |
| `com.user.mihomo` | 本机代理兼 Tailscale 出口跳板（mixed-port 7890 / external-controller 9090，`tun.enable=false`）→ 迁到系统域会让代理在开机即生效（无人登录也接管出网），属**策略变更**而非技术必需 ⇒ 先保持用户域，**待属主裁定** |

## 新增清单语义：kill_port_holders

这 4 个迁移项在清单里都声明了 `kill_port_holders: true`，含义是：

- **预检**：发现声明端口被"不属于本 label 任何 launchd 作业"的进程占着（孤儿进程）⇒ 记 warning 并列出 pid，**不阻断**；
- **apply**：在 bootstrap 系统域 daemon **之前**先清掉这些占位进程（SIGTERM → 宽限 3s → 仍存活则 SIGKILL → 等端口释放），清掉的 pid 记进 `backup.json` 的 `killed_port_holders` 与 apply 结果留证；
- **只清"外来占位者"**：属于本 label 自己的 system/gui/user 作业 pid 一律不动。

未声明该开关的条目不会被安装器动任何进程。

## 模板口径

- 落点 `/Library/LaunchDaemons/<label>.plist`；`UserName=xiamingxing`；不带 `LimitLoadToSessionType`；不写死 `Disabled`；
- 显式 `EnvironmentVariables.HOME=/Users/xiamingxing` + 标准 PATH（LaunchDaemon 无登录会话环境）；
- 全部路径用占位符 `__USER__` / `__HOME__`；
- KeepAlive 类统一补 `ThrottleInterval=10`；`node-exporter` 保留原 `KeepAlive={SuccessfulExit: false}`；
- 两个 memory-hub 实例共用同一脚本，只有 `MEMORY_HUB_PORT`（8090/8091）与 `MEMORY_HUB_PUBLIC`（0/1）不同，其余环境变量一致；
- 日志：modelfleet → `~/Library/Logs/modelfleet.{out,err}.log`；memory-hub → `~/memory-hub/runtime/launchd.{out,err}.log`；node-exporter → `~/.local/state/work-agent/node-exporter/{stdout,stderr}.log`（三个目录均为用户属主，通过日志目录属主预检）。

## 文件

- `config/unit-mac02-launchd-migration.json`：迁移清单（4 迁移 + 3 留用户域，含端口/HTTP 健康元数据与 `kill_port_holders`）
- `hosts/unit-mac-02/launchd-daemon/<label>.plist.tmpl`：4 个系统域模板
- `scripts/install_launchd_daemons.py`：通用清单驱动安装器（`--manifest` 指定清单，默认只读 dry-run，`--apply` / `--rollback` 需 root）
- `tools/launchd_daemon_monitor.py`：通用只读监控器（`--manifest` 指定清单）
- `tests/test_unit_mac02_launchd_daemons.py`：契约测试 + opt-in live 测试

## ⚠ 站点脱网事件（2026-12-19 09:47）与恢复后待办

**本机 tailnet 超时不是本机故障**：2026-12-19 09:45:45–09:47:52 CST，**整个单位站机队 28 个节点在 42 秒内集体离线**（unit-mac-01/02/04、exec-host-01、unit-hv-01/03/04、unit-vm-01/02、unit-bot-03/04/05/07、unit-ops-01、unit-net-01、unit-node-03、genesis-obs-01 等），家侧与 cloud-vps-* 全部正常。独立佐证：自建 DERP 宿主 `tencent-sh` 的 derper 日志里，**两个站点出口 IP**（`223.71.21.102` / `1.202.145.2`）的客户端连接在 09:47:11–09:47:52 先后超时，此后 3 小时无重连；而同一 derper 上别的客户端一直在线 ⇒ **坏的只是单位站出口（5G CPE 未驻网 / 两台网关同时不转发），DERP 与控制面都健康**。完整归案见 `docs/INCIDENT-2026-12-18-unit-site-network-outage.md` §5.7。

⇒ **家侧没有任何路径能进入站点**（tailnet 全离线 + 公网口是 NAT 后的 5G CPE）⇒ **本端修不了，必须现场处置**（查两台网关转发状态与 5G CPE 驻网/拨号、换卡重拨）。

### ✅ 站点恢复后三件事的实测闭环（2026-12-20 02:33–02:45）

1. **复核 tailscaled 的代理环境变量 ⇒ 无需补注入**：本机走的是 **12-01 的旧 CLI 布局**（`/Library/LaunchDaemons/sh.brew.tailscale.plist`，无 `--state/--socket`）⇒ 与 01/04 的 `com.tailscale.tailscaled.plist` 不是同一份；12-14 那次 plist 重写曾把 `EnvironmentVariables` 洗掉。**实测：该 plist 的 8 条 proxy 变量仍完好**（`HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` + 小写 + `NO_PROXY`/`no_proxy`，`NO_PROXY` 含 `192.168.77.0/24`）⇒ 补注入脚本本轮**未执行**（无必要，避免无谓重启 tailscaled）。
2. **验收（已过，但只算「可达」）**：`tailscale status --json` = `BackendState=Running` / `Health=[]`；`ssh unit-mac-02`（MagicDNS 名 `unit-mac-02.starling-lungfish.ts.net` → `100.124.50.75`）与 **tailnet IP 直连**均通；`tailscale ping 100.124.50.75` = `pong from unit-mac-02 via DERP(bjc) 57~67ms`（`direct connection not established` ⇒ 走自建中继）；4 个迁移服务 HTTP 全 200。
3. ⚠⚠⚥ **但这不是稳定恢复**：家侧 33 轮连续探测里 `tailscale ping` 只成功 **13** 轮、`ssh` 只成功 **12** 轮（两项同时成功 8 轮），**最长连续可达 3 轮** ⇒ **间歇可达**。根因＝**站点网关在两条上行之间做流量迁移**（出口 IP 在 `223.71.21.102` ↔ `1.202.145.2` 间漂、derper 侧 40 分钟 107 次 `connection reset by peer`、WG 回程握手响应发出后站点收不到）⇒ 完整证据链见 `docs/INCIDENT-2026-12-18-unit-site-network-outage.md` §5.8。⇒ **远程操作建议仍走跳板 + 站点 LAN**：`ssh -J exec-host-01 xiamingxing@192.168.77.200`。

### ⚠⚠⚠ 2026-12-21 复检新增：本机有**两个 Tailscale 实现**，CLI 读的是那个死的

- **活的（真正在服务 tailnet）**：`io.tailscale.ipn.macsys.network-extension`（macOS 网络扩展 1.104.5，`systemextensionsctl` = `[activated enabled]`，进程 pid 36975，**Dec 20 08:08 起**），**持有 UDP 41641**；家侧看到的 nodekey 与旧节点一致 ⇒ 同一身份、未重注册。
- **死的（僵尸）**：旧 launchd daemon `/Library/LaunchDaemons/sh.brew.tailscale.plist`（brew tailscaled 1.104.5，pid 19702，Dec 18 10:55 起）⇒ `tailscale status` 报 **`Logged out` / `BackendState=NeedsLogin`**（状态目录 `/Library/Application Support/Tailscale`、`/var/db/tailscale` 都不存在 ⇒ 无 node key），只占一个陈旧的 `/var/run/tailscaled.socket`。
- ⚠⚠⚥ **订正（2026-12-21 12:42 CST 实测，必须读）**：上面这两条「谁活谁死」的判断**建立在站点 CLI 读数上，而该读数不可信** ⇒ 结论已被推翻：
  - **状态目录找错了**：节点身份在 **`/Library/Tailscale/tailscaled.state`**（root:wheel，2803B，mtime Dec 17 21:18，**一直存在**）。旧 plist 的 `ProgramArguments` 只有 `/opt/homebrew/opt/tailscale/bin/tailscaled`（**没有 `--state`**）⇒ 用的正是 macOS tailscaled 的**默认状态路径**，**不是** `/var/db/tailscale`、也不是 `/Library/Application Support/Tailscale`。
  - **两个实现共用同一份状态文件** ⇒ **谁先拿到锁，谁才是真正在服务 tailnet 的那个**：11:47–12:35 是 SE 持锁（daemon 报 `Logged out`），12:37 起是 daemon 持锁（**daemon 日志实证**：`utun7:[100.124.50.75/32]` + `magicsock: 2 active derp conns`），SE 反而空转。
  - **`Logged out` 的真因是「状态文件被锁住读不到」，不是「没有身份」**；站点 CLI 另有版本不匹配告警（`client 1.106.6 != server 1.104.5`）⇒ **站点 CLI 的读数一律不可作为判据**（家侧 + ping/SSH 才是判据）。
  - **残留风险**：SE 与 daemon 抢同一把锁 ⇒ 任一方重启都可能把节点掀成 `Logged out`（本次 11:47–12:35 的机理）。根治需让 SE 退场（`scutil --nc stop/disable`）或卸载该网络扩展（站点本就**没有 Tailscale.app**，SE 无法被正确配置）。
- ⇒ **「NeedsLogin / Tailscale is stopped」是误报**（CLI 连的是僵尸 socket）；**节点本身健康**：2026-12-21 11:0x 实测 `tailscale ping` 10/10 通、SSH 9/10 通。⚠ 但 ping 仍显示 `direct connection not established`（走 DERP）⇒ 长连依赖中继。
- ⇒ **仓内代理注入脚本在本机已失效**：`tools/enable-macos-tailscale-proxy.sh` 注入的是那个 plist ⇒ **只保护僵尸 daemon，不保护真正在跑的 SE**；SE 的代理要在 macOS 客户端里单独配（`http://192.168.77.10:17890`）。
- ⇒ 退役：**一条命令**（仓内 `tools/retire-zombie-tailscaled.sh`，带前置条件闸与自动回滚）：
  ```bash
  # ① 同步脚本到站点（只新增 /tmp 一个文件，不动站点仓内 checkout）
  scp ~/Project/fleet-ops/tools/retire-zombie-tailscaled.sh unit-mac-02:/tmp/
  # ② 先看它要做什么（只读；已在真机 dry-run 通过）
  ssh unit-mac-02 'bash /tmp/retire-zombie-tailscaled.sh --dry-run'
  # ③ 实际退役（sudo 要交互输密码 ⇒ 必须 -t）
  ssh -t unit-mac-02 'sudo /tmp/retire-zombie-tailscaled.sh --apply'
  ```
  ⚠⚠⚥ **执行现状（2026-12-21 12:42 CST）—— 上面第 ③ 条已经执行过，**不要**再跑**：
  11:51 执行 ⇒ 节点失联（SE 无 app ⇒ 新实例过不了 NE 代码签名要求）⇒ 12:35 用 `tools/restore-unit-mac02-tailscaled-daemon.sh --apply` 恢复 ⇒ **节点身份 / `100.124.50.75` / MagicDNS 全部保持，三轮验收 3/3 exit 0**。
  ⚠ **终态与预期相反**：12:37 起**真正在服务 tailnet 的是 daemon**（日志实证 `utun7:[100.124.50.75/32]` + `2 active derp conns`），**SE 反而空转** ⇒ 「退役僵尸 daemon」这个目标**当前未达成**。**下一步不是继续退役，而是让 SE 退场**（需 root）：
  ```bash
  # ① 停掉 SE（已执行 2026-12-21 12:45 ✓）：解除与 daemon 对 /Library/Tailscale/ 状态锁的争抢
  scutil --nc stop CCD7F4E6-ED1E-41D7-8040-545437DBA03D
  # ⚠⚠ 该机 scutil 没有 disable/enable 子命令（scutil --nc help 只有 list/status/show/statistics/
  #    select/start/stop/suspend/resume）—— 不要再写 scutil --nc disable
  # ② 彻底移除该网络扩展：**命令行路径已被系统封死**（2026-12-21 实测）——
  #    · systemextensionsctl gc            ⇒ Code=13（NE 配置仍在引用它 ⇒ 不算孤立）
  #    · systemextensionsctl uninstall      ⇒ 「SIP 开启时该工具不可用」
  #    ⇒ 结论：就停在当前惰性态（SE 已停用、无进程、可用性无风险），可选洁癖项是 GUI 关闭：
  #      系统设置 → 通用 → 登录项与扩展 → 网络扩展 → 关掉 Tailscale（需有人在机器前或屏幕共享）
  # ⚠⚠ 明确不做：为此关闭 SIP（要把无人值守的生产站点机重启进 Recovery，代价远大于收益）、
  #    手工编辑 /private/var/db/com.apple.networkextension.plist（SIP 保护的系统配置库）
  ```
  ⇒ 脚本做五件事：① **前置闸** —— 网络扩展必须 `[activated enabled]`，否则**拒绝执行**（退 2），避免把真节点打死；② 备份 plist 到 `/var/backups/fleet-ops/`；③ `launchctl bootout` + `disable`（防 `brew services` 复活）；④ plist 改名 `*.retired-<UTC 时间戳>`；⑤ **校验 tailnet 地址仍挂在 utun 上，掉了就自动回滚**（复位 plist + bootstrap）。
  ⇒ 回滚：`sudo /tmp/retire-zombie-tailscaled.sh --rollback /var/backups/fleet-ops/sh.brew.tailscale.plist.bak-<ts>`。
  ⚠ **授权现实（2026-12-21 11:43 实测）：不要试图从 SSH 会话里弹授权框** —— `osascript -e 'do shell script "…" with administrator privileges'` 在站点**同秒返回 `-60007`（管理员用户名或密码不正确）**，`tell application "System Events" …` 挂死 60s，`launchctl asuser 501 …` 因需 root 被拒 ⇒ **SSH 会话拿不到站点的 GUI/Aqua 会话**；且 `sudo -n -l` 只有 `/usr/bin/powermetrics` 免密 ⇒ **唯一可行路径就是属主在自己终端跑上面第 ③ 条命令**（`-t` 不可省）。本次尝试**副作用为零**（daemon 仍 pid 19702、plist 原样），看门狗 150s 到点清理，无悬挂 osascript/SecurityAgent。
  ⇒ 契约测试：`pytest tests/test_retire_zombie_tailscaled.py`（6 条：dry-run 不动现场 / 非 root 拒绝 / 扩展缺失拒绝 / 退役成功 / bootout 失败中止 / 回滚复位）。
  ⇒ 退役后站点侧**没有可用的本地 CLI**（`/Applications` 下没有 Tailscale.app）⇒ 站点健康改由**家侧 + ping/SSH** 判读。

### ⚠ 现场处置清单（agent 不能代做；需站点网关账号）

1. `http://192.168.77.1`（VOLANS OpenWrt 21.02）：查 WAN 口数量与**多 WAN 负载均衡/分流策略**，把站点出网**收敛为单一出口**（现状两个出口在轮换，迁移时对内网主机发 RST / 丢 NAT 映射 ⇒ 全站 DERP 长连被反复掐断 ⇒ 入向 tailnet 间歇不可达）。
2. **5G CPE：两张 ICCID 欠费 2026-12-23 到期**（`docs/OPERATIONS-CALENDAR.md`）⇒ 到期前决定是否停用该 WAN，避免到期当天再来一次。
3. 收敛后复验（两条命令）：exec-host-01 上连续采样出口 IP 应**恒定**；hk-vm 上 `wg show wg-tsproxy latest-handshakes` 应出握手时间（`17893` 隧道随之起来 ⇒ 代理改走 `via=socks5://127.0.0.1:17893`，这条路径在设计里就叫 "RST-immune primary"，正是为本次这类 RST 场景准备的）。
4. 再跑 `./tools/watch_tailnet_recovery.sh --peer 100.124.50.75 --ssh-host unit-mac-02 --streak 3`，**退出码 0 才算真的恢复**（单轮 ping/SSH 成功不算）。

## 安装（**已于 2026-12-18 16:18 执行完毕**；以下命令用于强制重装 / 演练，需要 root）

本机 `~/Project/fleet-ops` 不是 git 仓库（只有 `config/`、`launchd/`、`tools/` 的部分检出），需要先把以下文件同步到 `~/Project/fleet-ops` 对应路径：

- `config/unit-mac02-launchd-migration.json`
- `hosts/unit-mac-02/launchd-daemon/*.plist.tmpl` + `README.md`
- `scripts/install_launchd_daemons.py`
- `tools/launchd_daemon_monitor.py`

### 1. 只读 dry-run（不需要 root）

```bash
# ⚠ tailnet 直连当前不通（relay "tok" 超时）⇒ 必须走跳板 + LAN 地址
ssh -J exec-host-01 xiamingxing@192.168.77.200 'cd ~/Project/fleet-ops && /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac02-launchd-migration.json --dry-run'
```

预检内容：主机名、模板渲染与 plist 校验、程序/工作目录/日志目录属主、既有系统域 daemon 冲突（内容不同需 `--force`）、`kill_port_holders` 端口占位者告警。

### 2. 应用（需要 root）

```bash
# ⚠ 同上：走跳板 + LAN 地址；sudo 密码需交互输入
ssh -t -J exec-host-01 xiamingxing@192.168.77.200 'cd ~/Project/fleet-ops && sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac02-launchd-migration.json --apply'
```

⚠ **重跑 apply 的代价（2026-12-19 实测前置判断）**：既有系统域 plist 与模板渲染**逐字节一致** ⇒ 安装器只记 warning「已存在且内容一致，apply 将重新 bootstrap」，**不会拒绝**；但它会 **bootout + bootstrap 这 4 个作业**（4 个在役端点 18690 / 8090 / 8091 / 9100 各自短暂中断，KeepAlive 会自愈）⇒ 重跑的唯一价值是「用当前硬化版安装器再验一遍 apply 全链路」，写入结果不变。
⚠ `kill_port_holders` 只清「不属于本 label 任何 launchd 作业」的占位进程；本机 4 个端口的占用者 PID 78997/79011/79028/79045 **正是这 4 个作业自己的 pid** ⇒ 重跑时**不会被误杀**，只会随作业重启而换代。

安装器行为：

1. 备份目录 `~/.local/state/fleet-ops/launchd-migration/<UTC时间戳>/`，写 `backup.json` 与 `LATEST` 指针，备份旧用户域 plist；
2. 退役用户域：bootout `gui/<uid>` 与 `user/<uid>`，重命名用户域 plist 为 `<label>.plist.retired-launchd-daemon-<时间戳>`；
3. 按 `kill_port_holders` 清理占端口的孤儿进程（记录 pid）；
4. 原子写入 `root:wheel 0644` 的 `/Library/LaunchDaemons/<label>.plist`，`launchctl enable` + `bootstrap system`；
5. 轮询验收（注册、plist 路径、running/pid、端口归属、HTTP 200），失败退出码 1，备份保留。

### 3. 重启后验证（无人登录）

```bash
ssh unit-mac-02 'cd ~/Project/fleet-ops && /usr/bin/python3 tools/launchd_daemon_monitor.py --manifest config/unit-mac02-launchd-migration.json'
```

## 回滚

```bash
sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac02-launchd-migration.json --rollback
```

回滚会删除本次新装的系统域 plist、把备份的用户域 plist 恢复到 `~/Library/LaunchAgents/`（chown 回用户）、尽力 bootstrap 回 gui 域。**注意**：回滚后孤儿进程不会自动回来，端口需要重新绑定（重启最省事）。

## 监控

```bash
/usr/bin/python3 tools/launchd_daemon_monitor.py --manifest config/unit-mac02-launchd-migration.json
/usr/bin/python3 tools/launchd_daemon_monitor.py --manifest config/unit-mac02-launchd-migration.json --json
```

检查项：system 域已注册与 plist 路径、keepalive 运行态与 pid、声明端口监听 pid 归属、HTTP 健康码、用户域残留 plist。退出码 0 全部健康 / 1 有失败 / 2 用法或清单错误。

## 契约测试

```bash
pytest tests/test_unit_mac02_launchd_daemons.py
```

可选 live 探测（默认 skip，只读）：`FLEETOPS_LIVE_UNIT_MAC02_DAEMONS=1 pytest tests/test_unit_mac02_launchd_daemons.py`。

## 遗留与注意（迁移后仍需人工处理）

1. **`~/memory-hub/bin/install_hub.sh` 会重写用户域 plist**（它把两个 memory-hub agent 写回 `~/Library/LaunchAgents` 并 bootout gui 域）。迁移后不要再直接跑这个脚本；要改配置请改系统域 plist，或同步改造 `install_hub.sh`。
2. **cron 双驱动仍在**：`*/5 * * * * ~/memory-hub/bin/maintain.sh` 会在端口未监听时用 `nohup` 再拉一个 gateway。迁移后系统域 daemon 常驻端口，maintain.sh 会因"端口已在听"而跳过启动，不会双跑；但它的"每小时合并一轮"职责与 gateway 进程本身是两回事，仍由 cron 负责。
3. **`com.user.mihomo` 是否迁系统域待属主裁定**（见"留用户域 3 个"）。
4. **`com.fleetops.logrotate` 已是 cron 驱动**（`40 3 * * * ~/Project/fleet-ops/tools/run-rotate-logs.sh`），系统域已有 `com.work-agent.fleet-logrotate`（runs=2 / exit 0）⇒ 不属本批迁移对象。
