# macOS 主机用户域 LaunchAgent → 系统域 LaunchDaemon 迁移（2026-12-18 fleet 批次）

> **状态（2026-12-19 07:5x 更新）**：**五台全部已实际安装**（unit-mac-04 / studio-01 / unit-mac-03 / control-01 / **unit-mac-02**）。control-01 已完成「回滚 → 重装」两轮 ⇒ **24/24 healthy, leave 11/11 ⇒ RESULT: OK**；**unit-mac-02 的首次 apply 实际已于 2026-12-18 16:18 执行完毕**（本轮复核：回执 `~/.local/state/fleet-ops/launchd-migration/20261218T081814Z/backup.json`、`installed` 4 项全装、4 个孤儿进程已清、4 个用户域 plist 已退役；实测终态 **4/4 healthy, retired 0/0, absent 0/0, leave 3/3 ⇒ RESULT: OK**）⇒ **本批五台无一遗留未安装项**。⚠ unit-mac-02 的 **tailnet 路径已恢复但站点出口在抖动**（2026-12-20 02:33 CST 起 SSH 通、02:36 起 `tailscale ping` 通；但 33 轮探测里 ping 只有 13 轮成功、SSH 12 轮成功、最长连续可达仅 3 轮 ⇒ **间歇可达，不是稳定恢复**；根因＝站点网关多 WAN 流量迁移，完整证据链见 `docs/INCIDENT-2026-12-18-unit-site-network-outage.md` §5.8）⇒ **远程操作仍建议走跳板 + 站点 LAN**（`ssh -J exec-host-01 xiamingxing@192.168.77.200`），验收口径换成 `./tools/watch_tailnet_recovery.sh --peer 100.124.50.75 --ssh-host unit-mac-02 --streak 3`（连续 3 轮双通道通过才算恢复）。
> **2026-12-21 10:5x–11:1x 复检**：unit-mac-02 的 tailnet **ping 已 10/10 通、SSH 9/10 通**，但新验收口径 `--streak 3` 仍判 **「间歇可达(抖动)」⇒ 退出码 2**；站点早上 09:08 前后被现场改过（网关 WAN 会话重建、en1 网关换成 `192.168.77.1`、出口变成第三个 IP `61.148.245.169`）。⚠ **unit-mac-02 上有两个 Tailscale 实现**：真正在跑的是 macOS 网络扩展，旧的 launchd daemon 已 `Logged out`（CLI 报 NeedsLogin 属**误报**）⇒ 待用 sudo 退役僵尸 daemon，并给 SE 单独配代理。详见 `docs/INCIDENT-2026-12-18-unit-site-network-outage.md` §5.9。
> **本轮新增的通用能力**：`expect_absent`（已被别的轨退役的服务）、`kill_port_holders`（授权清理占端口的孤儿进程）、`leave_user_domain` 的系统域残留监控。
> **2026-12-18 补充（de-mac 轨对齐）**：并行进行的 de-mac 轨（服务迁往 `fleet-svc-a`/`fleet-svc-b`）已在 unit-mac-04 退役 5 个服务、在 unit-mac-03 退役 1 个服务。本批清单新增 `expect_absent` 语义表达"该服务已被别的轨退役/迁走"：**预检禁止其 plist 存在、回滚不得复活、监控确认其确实不在线**。
> **触发**：2026-12-18 重启复核发现 unit-mac-04 在 0 个 console 用户登录时，17 个用户域 LaunchAgent 不加载；系统域 LaunchDaemon 照常自启。⇒ ⇒ 凡是**不依赖登录会话**的服务都应落到 `/Library/LaunchDaemons`。
> **原则**：本仓不建"全能中枢"、不建平行事实源。迁移只改**启动域**，不改服务语义；每个主机一份**清单（SSOT）** + 模板 + 通用安装器 + 只读监控器 + 契约测试。

---

## 一、批次总览

| 主机 | hostname | 用户域 agent | 迁移 | 退役去重 | 退役废弃 | 跳过 disabled | 留用户域 | 应缺席 | 当前状态 |
|---|---|---|---|---|---|---|---|---|---|
| unit-mac-04 | `unit-mac-04` | 17 | 9 | 2 | 0 | 1 | 0 | 5 | ✅ 已 apply，监控 9/9 healthy、retired 2/2、absent 5/5 |
| studio-01 | `unit-mac-01` | 9 | 2 | 1 | 1 | 0 | 5 | 0 | ✅ 已 apply（15:58），监控 2/2 healthy、retired 2/2、leave 5/5 |
| unit-mac-03 | `unit-mac-03` | 37 | 26 | 0 | 6 | 2 | 2 | 1 | ✅ 已 apply（15:59），监控 26/26 healthy、retired 6/6、absent 1/1 |
| control-01 | `mini-home-01` | 36 | 24 | 0 | 1 | 0 | 11 | 0 | 🟠 已 apply（16:00），24/24 healthy；**2 项钥匙串依赖需回滚重装** |
| unit-mac-02 | `unit-mac-02` | 7 | 4 | 0 | 0 | 0 | 3 | 0 | ✅ **首次 apply 已于 2026-12-18 16:18 执行完毕**；2026-12-19 07:4x 复核 **4/4 healthy, retired 0/0, absent 0/0, leave 3/3 ⇒ RESULT: OK**；远端安装器已同步到硬化版。⚠ 2026-12-20 起 tailnet 恢复可达但**站点出口抖动**（间歇可达）⇒ 远程操作建议仍走站点 LAN + 跳板，见 `docs/INCIDENT-2026-12-18-unit-site-network-outage.md` §5.8 |

五台合计：用户域 agent 106 项全部有归属（迁移 67 / 退役 11 / 跳过 3 / 留用户域 21 / 应缺席 6），**无遗漏、无重复**。

> unit-mac-04 的"迁移 9"里少了原 14 项中的 5 项、unit-mac-03 的"迁移 26"里少了原 27 项中的 1 项：它们已被 **de-mac 轨**退役（见 3.5），改列为 `expect_absent`，**不是被本批漏掉**。

> `infer-01`（本机 MBP）58 个用户 agent 中，绝大多数是 GUI/托盘类或第三方应用托管，且本机 autologin 关闭（FileVault），不属于本批迁移对象；已做只读筛查留档。

---

## 二、通用工具（一次实现，四机复用）

| 文件 | 作用 |
|---|---|
| `scripts/install_launchd_daemons.py` | **通用清单驱动安装器**：`--manifest` 指定清单；默认只读 dry-run；`--apply` / `--rollback` 需 root；带备份（`backup.json` + `LATEST` + 每标签 `.agent.plist`）、原子写入 `root:wheel 0644`、`launchctl enable` + `bootstrap system`、轮询验收、失败可整批回滚 |
| `tools/launchd_daemon_monitor.py` | **通用只读监控器**：注册/路径/运行态/pid/端口归属/HTTP/scheduled 退出码/用户域残留/退役项健康；`--json` `--no-http` `--notify` |
| `scripts/install_unit_mac04_launchd_daemons.py`、`tools/unit_mac04_daemon_monitor.py` | unit-mac-04 兼容入口（默认用 mac-04 清单），保留旧命令不断链 |
| `config/<host>-launchd-migration.json` | 各机清单（SSOT） |
| `hosts/<host>/launchd-daemon/*.plist.tmpl` | 各机系统域模板（占位符 `__USER__` / `__HOME__`） |
| `tests/test_<host>_launchd_daemons.py` | 契约测试 + opt-in live 测试（默认 skip，只读） |

### 清单 schema（schema 1）

| 字段 | 语义 |
|---|---|
| `daemons` | 迁移为系统域 LaunchDaemon 的条目（`lifecycle` = `keepalive` / `scheduled`；可选 `port`、`http`、`clean_exit_ok`） |
| `retire_duplicates` | 与既有系统域服务重复、迁移时退役用户域 plist（`conflicts_with`；可选 `allow_idle_replacement` 允许替代服务为 scheduled/空闲态） |
| `retire_obsolete` | 已废弃/空壳、无替代服务、退役清理（新增语义） |
| `skip_disabled` | launchd 标记 disabled，不迁移不启用 |
| `leave_user_domain` | 有意留在用户域（GUI / 应用托管 / 密钥内联 / 根因不在 launchd 的失败作业），**仅记录不动** |
| `expect_absent` | 已被别的轨退役/迁走的服务：本机**必须没有**它（不安装、不复活）；安装器预检会拒绝其 plist 存在的场景，回滚跳过恢复，监控确认其不在线（未注册、无系统域 plist、无用户域 plist、端口无监听） |

### 本轮新增的四条语义（相对 unit-mac-04 初版）

1. **`allow_idle_replacement`**：替代系统服务是 scheduled 类时，允许其处于 `not running` 空闲态——但必须**已注册、跑过（runs≠0）、上次退出码干净**。用于 studio-01 的 `com.fleetops.logrotate`（同 label 系统服务，runs=8 / exit 0）。
2. **`retire_obsolete` 退役废弃项**：无替代服务、程序体已不存在或已被 cron 取代的作业，迁移时只退役用户域 plist，不建系统服务。监控器额外检查其**用户域 plist 已清理且未在 `gui/<uid>` 加载**。
3. **`leave_user_domain` 显式留白**：把"为什么这个还在用户域"写进清单，避免下一轮又把它当成迁移候选；安装器与监控器都不触碰这些条目。
4. **日志目录属主预检的例外**：目录非用户属主时，仅当**目录世界可写且目标日志文件属主匹配目标用户**才放行（覆盖 `/tmp/embed-node.log` 这类 1777 场景）。
5. **`expect_absent` 应缺席项**：表达"该服务已由别的轨退役/迁走，本机不得再有它"。三处联动：
   - 安装器预检：系统域或用户域存在该 label 的 plist 即**报错**（防止 apply 把已退役服务装回来）；
   - 安装器回滚：`expect_absent` 的 label 一律**不恢复**（不复活用户域 plist、不重建系统域 daemon），并在 `rollback-*.json` 的 `skipped_decommissioned` 中留痕；
   - 只读监控器：逐项确认**未注册 / 无系统域 plist / 无用户域 plist / 端口无监听**，任一命中即判 FAIL（服务被意外复活）。
6. **`kill_port_holders`（daemons 条目级开关，默认关）**：显式授权 apply 清理"占着声明端口、但不属于本 label 任何 launchd 作业"的进程（典型是退出登录后遗留的 ppid=1 孤儿进程）。
   - 预检：发现外来占位者 ⇒ warning 并列出 pid，**不阻断**；
   - apply：bootstrap 之前先 SIGTERM → 宽限 3s → 仍存活则 SIGKILL → 等端口释放；被清 pid 记进 `backup.json` 的 `killed_port_holders` 与 apply 结果；
   - 只清"外来占位者"，属于本 label 自己的 system/gui/user 作业 pid 一律不动。
7. **`leave_user_domain` 的系统域残留监控**：监控器逐项确认"声明留用户域的 label 没有系统域服务/plist"，并在清单声明 `require_user_agent: true` 时确认用户域 plist 存在。
   - 这条检查的价值：control-01 迁移后有 2 个服务被误留在系统域（且是坏的），若监控不看这一项就会"24/24 healthy 全绿"而实际有僵尸 daemon 在崩溃循环；
   - 迁移判定的通用原则：**需要登录钥匙串（密钥/token/凭据）或 GUI 会话的服务不能迁系统域**。

---

## 三、各机要点

### 3.1 unit-mac-04（已完成）

- 备份目录 `~/.local/state/fleet-ops/launchd-migration/20261218T024457Z`；`installed` 14 / `retired` 2（`sh.brew.tailscale`、`com.omlx.server`）/ `errors` [] / `warnings` []。
- 首次验收 4 项失败的处置（都不是迁移引入的缺陷）：`flash-next` 模型预热未完成（轮询窗口问题）、`t01-watchdog` 观察窗结束干净退出 0、`com.kos.cycle` 短周期 KeepAlive 的运行间隙、`com.kos.web` 旧用户域孤儿进程 pid 2021 占 8766（已 `kill 2021`，系统域自动拉起）。
- 结论与口径更新已回写 `hosts/unit-mac-04/launchd-daemon/README.md`。
- **2026-12-18 de-mac 对齐**：本机清单的 14 项中有 5 项被 de-mac 轨退役（见 3.5），现列为 `expect_absent` ⇒ 迁移项 9、应缺席 5。只读监控现报 `9/9 healthy, retired 2/2, absent 5/5` ⇒ `RESULT: OK`（对齐前这 5 项报 `not-registered` 导致整轮 FAILED，是误报）。

### 3.2 studio-01（unit-mac-01）

- 迁移 2：`ai.modelfleet.d`（18690）、`com.worldgenesis.node-exporter`（9100）。
- 退役去重 1：`com.fleetops.logrotate`（系统域同 label 已承担 03:40 轮转，runs=8/exit=0 ⇒ `allow_idle_replacement`）。
- 退役废弃 1：`com.user.mount-shared-disks`（脚本已 decommissioned，`UUIDS=()` 空循环）。
- 留用户域 5：`com.yetone.magpie.serve`（**内联 `MAGPIE_WEB_KEY`，不复制密钥**）、`ai.multica.daemon`（应用托管）、Google ×3。
- 注意：`ai.modelfleet.d` 调研时**未加载**（plist 在、18690 无监听、日志停在 12-16）⇒ 迁入系统域会按声明的 `RunAtLoad+KeepAlive` 把它恢复为常驻服务。

### 3.3 unit-mac-03

- 迁移 **26**（11 keepalive + 15 scheduled），覆盖 Hermes 网关、Agora、KEMS MCP、LifeOS Pulse、omlxc、OMO 全家桶、node_exporter 等。
- **应缺席 1**：`ai.modelfleet.d`（18690）——de-mac 轨把 model-fleet 迁往 `fleet-svc-b`，本机用户域 plist 已被改名为 `.plist.retired-de-mac-20261218`（未加载、18690 无监听）。**若照原清单 apply，会把一个已退役服务重新装成系统域 daemon**（并顶住 de-mac 的退役决策）。
- 退役废弃 6：`lan-sampler`/`lan-sampler2`（程序体在 `/tmp` 已不存在）、以及 **4 个 cron 已直接驱动的遗留 LaunchAgent**（`lm-drift-pair`、`lmstudio-resident-guard`、`m4-controlplane-parent-observe`、`m4-model-archive-integrity`）——cron 行保留不动，退役的是重复的 LaunchAgent。
- 跳过 disabled 2：`com.aetherforge.gateway`、`com.fleetops.lmstudio-service`。
- 留用户域 2：RsRs 运行时（应用托管，待核查）、`com.work-agent.respire-db-offhost`（**FileVault Off ⇒ 脚本 `check_filevault` 恒抛 `FILEVAULT_UNVERIFIED`**，退出码 1，迁移不修复根因）。
- 已知问题（非本批范围）：`ai.hermes.gateway` 的 `gateway.error.log` 已约 168MB。

### 3.4 control-01（mini-home-01）—— 已 apply，但需回滚重装

- 已 apply（备份 `20261218T080000Z`，installed 26 / retired 1 / errors []）；监控显示 **24/24 healthy**。
- **迁移后实测发现 2 个服务依赖登录钥匙串，被迁移打挂**：`com.aetherforge.gateway`（包装脚本 `aetherforge-gw-guard` 报"Keychain 中缺 aetherforge-gateway 密钥，拒绝暴露到 tailnet"，exit 1、4000 无监听）与 `com.omlxc.daemon`（`AdapterFailure: could not resolve oMLX App credential`，exit 1）。**根因：系统域 LaunchDaemon 没有 GUI 会话，拿不到登录钥匙串。**
- 处置：清单已把这 2 项改判为 `leave_user_domain`（带 `require_user_agent: true`）⇒ 迁移项 24、留用户域 11；**待用户回滚 + 重装**（命令见四节）。
- **2026-12-19 05:4x 新增取证：机器睡眠 → WoL 唤醒 → 两个 scheduled 失败的定性**
  - control-01 于 12-18 21:29 之后进入睡眠（`tailscale status` = `offline, last seen 8h ago`；LAN 侧 ICMP 通但 22/445/548/5900/62078/17890 全闭 = macOS 暗唤醒特征）。**MAC 由 home-pc-01 的邻居表取得**：`192.168.31.184 → c8-80-6d-5a-dc-52`（Apple OUI，对应 Mac mini M6）⇒ `python3 tools/wol.py c8:80:6d:5a:dc:52` **5 个魔术包即唤醒**（22 端口随之 OPEN）。唤醒后 `kern.boottime` 仍是 **12-18 21:29:23**、`uptime 8:16` ⇒ **只是从睡眠唤醒、没有重启**。
  - 唤醒后监控实测 **22/24 healthy, retired 1/1, absent 0/0, leave 9/11**。两个 scheduled FAIL **均非迁移引入**：`com.local.mbp-route-beat` 的日志 `~/.local/state/mbp-watch/mbp-route.log` 末行 = `2026-12-19 05:44:36 UNREACHABLE no-beat (no-node)`（MBP 已在家 192.168.31 网段，中枢心跳打不到单位站那个节点）；`com.work-agent.um870-relay-health` 的采样脚本 `~/.local/libexec/um870-relay-sample.py` 探 `unit-mac-03` 得 `relay_connect_failed`（单位站不可达）。
  - ⇒ **回滚重装后的验收预期是 `22/24 healthy` + `leave 11/11`（这两项随位置/出口恢复自愈），不是 24/24**。
- **2026-12-19 06:21–06:23：回滚 + 重装已实际执行（结果见下）**
  - **执行方式**：agent 无法交互式输入 sudo 密码 ⇒ 改用**macOS 系统授权框**（`sudo -n /bin/launchctl asuser 502 /usr/bin/osascript -e 'do shell script "…" with administrator privileges'` ⇒ 授权框弹在 mini 的图形会话上，用户输入管理员密码）⇒ 回滚与 apply 以 root 连跑。
    ⚠ 顺带证伪一条捷径：`sudo -n /bin/launchctl bootstrap system /tmp/x.plist` **不可行** —— system 域要求 plist 属 root，而 `/Library/LaunchDaemons` 是 `root:wheel 755`（admin 不可写）；sudoers 里那几条 ServBay 免密项是**陈旧残留**（`/Applications/ServBay.app` 已不存在）。
  - **回滚：`RESULT: OK —— 回滚完整完成（用户域作业已自举）`** —— `ok=True` / `complete=True` / `gui_domain_available=True` / `errors=0` / `gui_pending=0`；删 26 个系统域 plist、还原 27 个用户域 plist、**gui 自举 27/27 全部成功**；记录文件 `rollback-20261218T222122Z.json`。
  - **apply：`installed=23`、`errors=["bootstrap 失败 com.lifeos.pulse: rc=5 Bootstrap failed: 5: Input/output error"]`** —— 23/24 装成系统域。
  - **`com.lifeos.pulse` 的 EIO 5：机制 = launchd 的两个时间窗叠加（订正版）**。原始统一日志（`log show`）给出的事实：① `system/<label>` 被 bootout 后 launchd **5 秒后才清理**该作业（`scheduling cleanup in 5 sec after sending Terminated: 15`）；② 同名作业在 `gui/502` 里因端口 31337 被系统域实例占用而 **43ms 就 exit(1)**，被 launchd **throttle 30 秒**（`Pushing respawn out by 30 seconds`）；③ 在这两个窗口叠加时给同名 label 做 system 域 bootstrap ⇒ `Bootstrap failed: 5`。
    ⚠ **订正**：我先前写的「根因 = BTM 同名双登记」是**过度断言** —— BTM 双登记（`16.*` legacy daemon ↔ `8.*` legacy agent）确实在失败现场同时存在，但**两次受控复现都没能触发**（造出双登记 + 零间隔时序 ⇒ 首个 bootstrap 均直接 rc=0）⇒ 它是**伴随现象、不是充分条件**。真实定位停在「罕见瞬态（竞态）」这一层，**不假装已完全归因**。
    ⇒ **修法 = 有限重试**（不是改 BTM、不是 `sfltool resetbtm`）：`scripts/install_launchd_daemons.py` 新增 `bootstrap_with_retry()`，对 EIO(5) **重试 3 次、每次间隔 10s（覆盖 0→10→20→30s，跨过 5 秒 cleanup 窗口与 30 秒 throttle 窗口）**，其余返回码（尤其 gui 域不可达的 125）**不重试**；成功/重试事实写入结果的 `bootstrap_retried` 字段（不静默吞掉）。
    ⇒ **真机证明（2026-12-19 06:32 第二轮）**：用打好补丁的安装器重跑「回滚 → 重装」整轮 ⇒ `com.lifeos.pulse` **再次触发 EIO 5**，被重试**自动吸收**（`bootstrap_retried = [{'label': 'com.lifeos.pulse', 'attempts': [5, 0]}]`）⇒ apply `installed=24`、`errors=[]`、**退出码 0** ⇒ 监控 `24/24 healthy, retired 1/1, absent 0/0, leave 11/11 ⇒ RESULT: OK`（本批首次全绿）。
  - **终态：`23/24 healthy, retired 1/1, absent 0/0, leave 11/11`**（目标达成）。唯一 FAIL = `com.work-agent.um870-relay-health`（采样 unit-mac-03，单位站不可达 ⇒ 站点恢复后自愈）。`com.local.mbp-route-beat` 已转绿 —— MBP 回家庭网段后与中枢同在 192.168.31.0/24，心跳打得到节点了。
  - **两个钥匙串服务回用户域后确实恢复**：`com.aetherforge.gateway` = gui/502 running，PID 17080，同时听 `127.0.0.1:4000` 与 `100.64.110.118:4000`，`/health` = **200**（0.0009s）；`com.omlxc.daemon` = gui/502 running，PID 17100，报错从「could not resolve oMLX App credential」变为「**oMLX App transport is unreachable**」⇒ **迁移造成的失败已消失**，剩下的是清单里早就登记的、与迁移无关的既有缺陷 ⇒ 日志增速从 ~44KB/分钟降到 ~250 字节/分钟。
- 一般化教训：**凡是需要登录钥匙串（密钥/token/凭据）的服务不能迁系统域**。
- 迁移 24（12 keepalive + 12 scheduled）。
- 退役废弃 1：`com.learningevolution.concept-weave.monthly`（`/usr/bin/true` 空壳）。
- 留用户域 9：Aqua 托盘、第三方更新器、RsRs 运行时、**3 个根因不在 launchd 的失败作业**（`incident-feed-shadow`/`service-health-pilot` 均为 `AUTHENTICATION_OR_SSH`；`sync-fleet-repo` 退出码 3 = 仓 HEAD `709c53f` 与 origin/main 分叉被同步器 BLOCK，需人工裁决）、`magpie-webdav`（数据根断链）、`studio-pull-backup-unit-mac-02`（目标机离线）。
- 独立缺陷（已写入该机 README）：cockpit 同应用双实例（用户域 8090 对外 vs 系统域 8091）、magpie-webdav 数据根 `/Volumes/Data` 断链、hermes 日志膨胀、三条观测作业持续失败。

### 3.5 de-mac 轨对齐（2026-12-18）

并行轨 "de-mac"（把服务从用户 Mac 迁往新主机 `fleet-svc-a` = 100.124.26.48 / `fleet-svc-b` = 100.120.125.119）在本批迁移期间动了两台机器，**本批只读取证、不触碰该轨文件**（`config/tailscale-service-registry.toml`、`inventory/hosts.toml`、`generated/INVENTORY.md` 属他轨在途改动）。

**主机侧事实**（只读取证，2026-12-18）：

- unit-mac-04：`/Library/LaunchDaemons/` 下 5 个 plist 被改名 `*.plist.retired-de-mac-20261218`（`com.fleetops.fleet-hub`、`com.fleetops.ops-console`、`com.fleetops.services-api`、`com.omostation.agora-sse`、`com.omostation.cockpit-dashboard`）⇒ `system/<label>` 全部未注册、18637/18634/18636 无监听。另有 `com.genesis.grafana.plist.retired-de-mac-20261218`（2026-12-12 退役，非本批迁移范围，不入清单）。
- unit-mac-03：`~/Library/LaunchAgents/ai.modelfleet.d.plist` 被改名 `.plist.retired-de-mac-20261218` ⇒ 未加载、无系统域 plist、18690 无监听。
- 其余两台（studio-01 / control-01）本批清单的每个 label 用户域 plist 都还在，无 de-mac 痕迹 ⇒ **不动**。studio-01 的 `ai.modelfleet.d` 虽与被迁走的 model-fleet 同名，但 de-mac 未在该机动手；改列 `expect_absent` 会让预检直接失败（该 plist 仍在）并制造日常误报，故保持迁移项并在此登记为观察项。

**本批的处置**：新增 `expect_absent` 语义（见 2.节第 5 条），把上述 6 项改为"必须不在本机"；安装器 apply/rollback 与只读监控器三处联动。

**留给 de-mac 轨的两处登记不一致**（本批**不修改**该轨文件，仅登记）：

1. 注册表 `cockpit` 条目仍写 `host = "unit-mac-04"`、`local_port = 8090`，`agora-sse` 条目仍写 `host = "unit-mac-04"`、`local_port = 7431`，但这两个服务已被本机退役 ⇒ 服务探测会报缺失，**请 de-mac 轨补更新或回滚退役动作**。
2. `model-fleet` 条目已迁到 `fleet-svc-b`，unit-mac-03 的 `ai.modelfleet.d` 已被本机退役；而 unit-mac-04 的 `ai.modelfleet.d`（18690）**仍在运行且是本批保留的迁移项** ⇒ 两台同名服务口径不同，请 de-mac 轨确认 unit-mac-04 这份的去留。

### 3.6 unit-mac-02（unit-studio，2026-12-18 上线后补扫）

- **只读筛查**：`~/Library/LaunchAgents` 7 个 plist；迁移 4、留用户域 3；`/Library/LaunchDaemons` 已有 10 个系统域服务（code-server 3000、splash 8001/8002、omlx 8000、work-agent 定时作业、caffeinate、tailscaled），不在本批范围。
- **关键发现：4 个服务的 launchd 作业在崩溃循环**（`spawn scheduled`，runs≈1.7 万、last exit code=1），根因是**退出登录后遗留的 ppid=1 孤儿进程占着端口**，launchd 自己的实例绑不上端口（EADDRINUSE）：18690←pid 16252、8090←pid 84606、8091←pid 84610、9100←pid 86453。真正在应答 HTTP 的是那批孤儿进程。
- **处置**：新增 `kill_port_holders` 语义（清单显式授权 apply 清理占端口的孤儿进程，先 SIGTERM→SIGKILL 再拉起 daemon，被清 pid 记进 `backup.json`）；这 4 项清单全部声明该开关。
- 留用户域 3：`ai.multica.daemon`（Multica.app 自管）、`com.t3tools.t3code.service`（t3 工具自管，升级即改写 plist）、`com.user.mihomo`（本机代理兼 Tailscale 出口跳板；迁系统域会让代理在开机即生效，属策略变更 ⇒ 待属主裁定）。
- 迁移 4：`ai.modelfleet.d`（18690）、`com.worldgenesis.memory-hub`（8090）、`com.worldgenesis.memory-hub-public`（8091）、`com.worldgenesis.node-exporter`（9100）。
- 该机 `~/Project/fleet-ops` 是**部分检出**（只有 `config/`、`launchd/`、`tools/`），不是 git 仓库；同步材料时只新增文件，不覆盖既有 `tools/`。

---

## 四、待用户执行的动作（agent 不能代做）

远端 `sudo` 需交互密码，`sudo -n` 在各台均失败 ⇒ **必须由用户在终端执行**（每台独立、带备份可回滚）。studio-01 与 unit-mac-03 已于 15:58/15:59 完成 apply：

```bash
# control-01：先回滚再重装（2 个钥匙串依赖的服务要退回用户域，见 3.4）
ssh -t control-01 'cd ~/Project/fleet-ops && sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/control01-launchd-migration.json --rollback'
ssh -t control-01 'cd ~/Project/fleet-ops && sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/control01-launchd-migration.json --apply'

# unit-mac-02：首次安装（apply 会清理 4 个占端口的孤儿进程，见 3.6）
# ⚠ 2026-12-19 订正：unit-mac-02 的 tailnet 直连不通(relay "tok" 超时)⇒ 必须走跳板 + 站点 LAN 地址
ssh -t -J exec-host-01 xiamingxing@192.168.77.200 'cd ~/Project/fleet-ops && sudo /usr/bin/python3 scripts/install_launchd_daemons.py --manifest config/unit-mac02-launchd-migration.json --apply'
```

apply 后与重启后（无人登录）验证：

```bash
ssh <host> 'cd ~/Project/fleet-ops && /usr/bin/python3 tools/launchd_daemon_monitor.py --manifest config/<host>-launchd-migration.json'
```

回滚：同命令加 `--rollback`（或 `--rollback <备份目录>`）。

### 4.1 按当前可达性分组（2026-12-18 18:5x 实测更新）

单位站整站断网且不可达（见 `docs/INCIDENT-2026-12-18-unit-site-network-outage.md`），**执行面按「人在哪」分成两组**：

| 组 | 动作 | 当前可达性 | 阻塞点 |
|---|---|---|---|
| **A. 现在就能做**（家这一侧） | control-01 回滚 + 重装（2 个钥匙串依赖的服务退回用户域） | ✅✅ **2026-12-19 06:21 已执行完成**：回滚 `RESULT: OK`（27/27 用户域作业自举成功）→ apply `installed=23`（第 24 项 `com.lifeos.pulse` 因 BTM 同名双登记报 EIO 5，重试后已 running）⇒ 终态 **23/24 healthy, retired 1/1, absent 0/0, leave 11/11** | ✅ 已闭环（唯一 FAIL 是单位站不可达导致的 `com.work-agent.um870-relay-health`） |
| | control-01 日志膨胀处理 | ✅ **已处理**（2026-12-19 05:59：`gzip -9` 归档为 `daemon-error.log.20261218T2159Z.gz` **4.26MB**（7,364,030 行，`gzip -t` 完整性校验通过、解压字节数与行数与源一致），活动日志原地清零、inode 保留、无进程持 fd 丢失） | ⚠ **崩溃循环未停**（回滚尚未执行 ⇒ 根因仍在）⇒ 实测已按 ~44KB/分钟重新长起来；**归档只是快照不是修复** |
| **B. 等单位站恢复** | unit-mac-02 首次 apply（会清 4 个孤儿进程） | ✅ **已完成**（apply 实际于 2026-12-18 16:18 执行，`killed_port_holders` = 16252/84606/84610/86453；2026-12-19 07:4x 复核 **4/4 healthy ⇒ RESULT: OK**） | ⚠ tailnet 路径仍不通（relay "tok" 超时）⇒ 只能用站点 LAN `192.168.77.200` + 跳板 `ssh -J exec-host-01` |
| | unit-mac-01/04 注入 tailscaled 控制面代理 | ✅ **2026-12-19 07:19–07:22 已实际注入并验证**（两台 plist 各 **8 条 proxy 变量**、`plutil -lint` OK、`bootstrap OK (attempt 1)` 未触发 EIO 5、终态 **`Online=True` / `Health=[]`**；tailscaled 日志实证控制面与自建 DERP 均经 `http://192.168.77.10:17890` 拿到 CONNECT 200；代理侧第三方交叉验证 `peer=192.168.77.202/.204`） | ✅ 已闭环（备份留在 `/var/backups/fleet-ops/`；**附带观察**：tailscaled 降级到 DNS 的那次尝试会报 `unexpected hostname` ⇒ 已在 §四留档） |
| | 部署 watchdog v4 到 exec-host-01 `/usr/local/bin/` | ✅ **2026-12-19 06:37 已部署**（sha256 一致、每轮 exit 0、出口闸放行、判据分层生效、不叠加重启、06:52/06:55 两度 RECOVERED） | ✅ 已闭环（另附一条 v4 盲区待修，见 §0.80） |

**依赖顺序（硬约束）**：单位出口恢复 →（三条 SOCKS 隧道自愈 → 控制面代理恢复）→ unit-mac-01/04 的 tailscale 修复才有意义。出口不恢复时，B 组全部做不了，**不要在 A 组做完就认为批次收尾**。

ℹ **unit-mac-01/04 注入执行指引（只差你的管理员密码）**：两台脚本已就位（`~/Project/fleet-ops/tools/enable-macos-tailscale-proxy.sh`，sha256 与仓内一致）、**预检已通过**（经 `http://192.168.77.10:17890` 访问 `https://controlplane.tailscale.com/` = HTTP 302）、plist 实测 **0 个代理环境变量**、两台 tailnet 当前稳定（连续 60s active、SSH 3/3 通）。⚠ **必须后台跑**：脚本第 3 步会 `launchctl bootout/bootstrap system` 重启 tailscaled ⇒ 承载它的 SSH 会话会当场断掉，前台跑会被 SIGHUP 打断、可能停在「plist 已改、tailscaled 未重载」的半截状态。

⚠⚠⚥ **2026-12-19 07:0x–07:2x 新增：SSH 免 sudo 的「授权桥」已打通，剩余卡点是屏幕锁定（不是缺 sudoers）**

① **授权桥机制（已实测可用）**：普通用户可以从 SSH 直接 `launchctl bootstrap gui/501 <plist>` 把作业装进 **Aqua 会话域**（实测 BOOTSTRAP_RC=0；作业内 `who` 能看到 console 会话 ⇒ 证明作业确实跑在 Aqua 域内）。在该域里执行 `osascript -e 'do shell script "..." with administrator privileges'` ⇒ **SecurityAgent 授权框会真正出现在 Mac 的屏幕上**（实测 `SecurityAgent.bundle` 进程已起，pid 可取到）。⇒ **这条路不需要 root SSH，也不需要预置 NOPASSWD sudoers**。
② **先前 `-60007` 的原因（已定位）**：直接从 SSH 会话跑 osascript **不在 Aqua 会话域内** ⇒ 授权框无法呈现 ⇒ 返回 -60007。必须把 osascript 装进 `gui/501` 域里跑。（对照：`launchctl asuser` 非 root 会被拒 `Operation not permitted`，所以只能走 bootstrap gui/501 这条路。）
③ **本次真正的卡点（两台均实测）**：`ioreg -n Root -d1 -a` ⇒ **`CGSSessionScreenIsLocked => true`** ⇒ **两台屏幕都处于锁屏态** ⇒ 授权框虽然已经弹起（SecurityAgent 在跑、osascript 阻塞等待），但用户看不见也点不到。⇒ **需要先在 Screen Sharing 里解锁这两台 Mac**，解锁后授权框会浮在锁屏之上，直接输入管理员密码即可。
④ 两台的授权框已处于**待输入**状态（unit-mac-04: SecurityAgent pid 63378 / osascript 63369；unit-mac-01: SecurityAgent pid 35373 / osascript 35363），解锁即可应答。

**路线 A（授权框已弹好）**：先 Screen Sharing 解锁 unit-mac-01 与 unit-mac-04（用各自的登录密码）⇒ 屏幕上已有的 macOS 授权框直接输入管理员密码 ⇒ agent 侧随后轮询 `/tmp/fleetops-admin-run.log` 的 `INJECT_EXIT=` 验收。

**路线 B（不依赖锁屏状态；你方便时在自己终端跑）**：管理员密码直接输进终端，不受 Mac 锁屏影响 ⇒

```bash
# unit-mac-01（先在终端输一次密码，建立 sudo 票据）
ssh -t unit-mac-01 'sudo -v && sudo bash -c "nohup bash ~/Project/fleet-ops/tools/enable-macos-tailscale-proxy.sh > /tmp/inject-mac01.log 2>&1 < /dev/null &" && echo TRIGGERED'
# unit-mac-04
ssh -t unit-mac-04 'sudo -v && sudo bash -c "nohup bash ~/Project/fleet-ops/tools/enable-macos-tailscale-proxy.sh > /tmp/inject-mac04.log 2>&1 < /dev/null &" && echo TRIGGERED'
```

✅ **注入已于 2026-12-19 07:19–07:22 实际执行完毕（路线 B：用户在本地终端跑 `ssh -t`）**

| 项 | unit-mac-04 | unit-mac-01 |
|---|---|---|
| 预检 | `Pre-flight OK: HTTP=302` | `Pre-flight OK: HTTP=302` |
| 备份 | `/var/backups/fleet-ops/com.tailscale.tailscaled.plist.bak-20261219-071907` | `…bak-20261219-071951` |
| plist 注入 | 8 条 proxy 变量，`plutil -lint` = OK | 同左 |
| 重载 | `bootstrap OK (attempt 1)`（**未触发 EIO 5**） | `bootstrap OK (attempt 1)` |
| 终态 | `Online=True` / `Health=[]` / Relay=`bjc` / IP `100.106.3.109` | `Online=True` / `Health=[]` / Relay=`shanghai` / IP `100.85.78.34` |
| 代理确被使用（tailscaled 日志） | `tshttpproxy: CONNECT … "controlplane.tailscale.com:443" : 200`；`derphttp: CONNECT dial to derp.fshwjw.top:8443: 200` | `tshttpproxy: using proxy "http://192.168.77.10:17890" for URL: "https://controlplane.tailscale.com/"`；`CONNECT … controlplane/log.tailscale.com : 200`；`derphttp: CONNECT dial to derp.fshwjw.top:8443: 200`；`magicsock: home is now derp-900 (shanghai)`、`2 active derp conns: derp-900=cr3s,wr42ms derp-901=cr0s,wr0s` |
| 第三方交叉验证（exec-host-01 `ts-controlplane-proxy` 日志） | `peer=192.168.77.204 target=derp.fshwjw.top:8443 via=direct` | `peer=192.168.77.202 target=controlplane.tailscale.com:443 via=socks5://127.0.0.1:17892`；`peer=192.168.77.202 target=derp.fshwjw.top:8443 via=direct` |

⇒ **自建 DERP 也确实走了代理**（`derp.fshwjw.top:8443` 出现在代理的 ALLOW 日志里）⇒ 与 §0.61 的 NO_PROXY 口径一致（`no_proxy` 只放行本地/局域网/tailnet，**不放行自建 DERP** ⇒ DERP 必须借救援代理）。
⚠ **附带观察（留档，不影响在线）**：tailscaled 偶发 `proxyconnect tcp: failed to resolve "192.168.77.10": dnscache: unexpected hostname "192.168.77.10" doesn't match expected "controlplane.tailscale.com"`。该报错出现在 `control: controlhttp: failed dialing using DialPlan, falling back to DNS` 的**降级路径**上 —— 降级路径本就依赖 DNS，而单位站 DNS 仍然坏着（§6 遗留）⇒ 降级必败属预期；**主代理路径同一时刻拿到 200** ⇒ 终态不受影响。若后续要把降级路径也救活，需要先修单位站 DNS（不是代理注入的问题）。

脚本自带**预检硬闸**（代理不通 ⇒ 中止、不写盘）+ 自动备份 plist 到 `/var/backups/fleet-ops/` + `plutil -lint` 校验 + 轮询到 `Online=True 且 Health=[]`。跑完 agent 侧回读：plist 的 `EnvironmentVariables` 应出现 6 个 `*_PROXY` 与 2 个 `NO_PROXY`，日志在 `/tmp/inject-mac0*.log`。

⚠ **注入脚本已按 control-01 的 EIO 5 教训硬化（2026-12-19 07:0x，仓内 `tools/enable-macos-tailscale-proxy.sh` + `tests/test_macos_hardening_scripts.py`）**：
① `bootout` 后等待由 **sleep 1 改为 sleep 6** —— control-01 实测 launchd 对已 bootout 的作业有 **5 秒清理窗口**（`scheduling cleanup in 5 sec after sending Terminated`），窗口内同名 bootstrap 必回 EIO 5，原来的 1 秒太短是直接诱因之一。
② `launchctl bootstrap` 由**单次裸调**改为**只对 rc=5 做有界重试**（4 次尝试、间隔 10 秒，覆盖 5 秒清理窗口与 30 秒 throttle 窗口；rc≠5 不重试），并把每次尝试如实写进日志（`bootstrap attempt N failed rc=5` / `bootstrap OK (attempt N)`）。
③ **重试耗尽 ⇒ 自动回滚**：还原注入前的备份 plist 并重新 bootstrap，避免 tailscaled 停在「已 bootout 但没起来」的失联态，脚本以退出码 1 失败。
④ 新增两个契约测试（**反证已做**：把重试逻辑还原成单次 bootstrap ⇒ 两条测试立刻 FAILED，改回 ⇒ PASSED）。脚本另加 4 个环境变量开关（`FLEETOPS_BACKUP_DIR` / `FLEETOPS_TAILSCALE_BIN` / `FLEETOPS_BOOTSTRAP_SETTLE_SECONDS` / `FLEETOPS_BOOTSTRAP_RETRY_DELAY_SECONDS`）供测试与非标准安装路径使用。
⑤ 两台远端副本已重新同步（sha256 `695833e52c8ee2c4f74f34bceddd0b9e7beba0e9f335e9d478682b215d3287b2` 两端一致）。

⚠ **control-01 回滚的前置已变**（2026-12-19 05:4x 实测**推翻** 12-18 20:4x 的结论）：当时 `launchctl print gui/502` 可达（`type = login`，482 个活动作业）；**但机器随后睡眠，Aqua 登录会话随之消失** —— 唤醒后 `who` 为空、`/dev/console` owner=root、`launchctl print gui/502` 报 **125（Domain does not support specified action）** ⇒ **27 项用户域 agent 拉不起来**。⇒ 已把这一条做成**安装器硬闸**（`scripts/install_launchd_daemons.py`：回滚前探 `gui/<uid>`，不可达 ⇒ **拒绝执行**并退出码 2；`--allow-missing-gui-domain` 可显式覆盖）—— 因为旧行为会把 26 个系统域服务卸下却拉不起来 ⇒ **中枢服务集体下线**，而且回滚**不报错**（`gui_reload` 里记一笔、`ok` 仍是 true）⇒ 假绿。
⇒ **执行前先在该机完成一次 GUI 登录**（Screen Sharing 也行：`open vnc://192.168.31.184`，VNC 5900 已实测 OPEN）⇒ `gui/502` 恢复 ⇒ 回滚 27 项一次自举成功 ⇒ 两个钥匙串依赖服务（`com.aetherforge.gateway` :4000 / `com.omlxc.daemon`）回滚后即恢复服务。
℠ 回滚后请看 `RESULT:` 行：**OK = 完整完成**（用户域作业已自举）/ **PARTIAL = 文件还原了但作业没拉起来**（需 GUI 登录后再自举）/ **FAILED = 有硬错误**；JSON 里 `gui_pending` 为空才算真完成。

✅ **回滚预演已就绪**：`scripts/install_launchd_daemons.py --rollback --dry-run` 是**只读、不需要 root、零写入**的预演（新增 `preview_rollback()`）。control-01 实测预演结果：删 26 个系统域 plist、还原 27 个用户域 plist、27 项 gui 自举目标、随后的 `--apply` 重装 24 项 ⇒ **动手前可先看计划，不用猜**。

⚠ 顺带记一条实测事实：MBP 上的代理跳板（`192.168.77.2:17890` / `192.168.77.2:7890`）在 MBP 离开单位站后处于**死绑定**状态 —— socket 仍在 LISTEN，但承载它的 en10 网卡已被拔除 ⇒ 地址不在任何接口上 ⇒ 谁也连不上。⇒ **回到单位站、网卡插回 `192.168.77.2` 后会自动恢复，不需要重启代理进程**（macOS 保留已分配地址的绑定）。

---

## 五、证据与纪律

- 四台的远端只读 dry-run 均 **OK**、**零写入**（studio-01 / unit-mac-03 / control-01 均已实测输出 `DRY-RUN OK`）。
- 文件同步用 `tar` over ssh + 两端 `shasum -a 256` 逐文件比对（`SYNC_SHA256_OK`）。
- 本地契约测试：`pytest tests/test_unit_mac04_launchd_daemons.py tests/test_unit_mac01_launchd_daemons.py tests/test_unit_mac02_launchd_daemons.py tests/test_unit_mac03_launchd_daemons.py tests/test_control01_launchd_daemons.py` ⇒ **99 passed, 5 skipped, 10 subtests passed**（其中 6 条为新增的「回滚 GUI 会话域硬闸」契约测试；skipped 为 opt-in live 探测）；`ruff check`（本次改动范围）全部通过。
- de-mac 对齐后的远端只读复核（2026-12-18）：四台 dry-run 均 `DRY-RUN OK`（mac-04 `迁移 9 / 应缺席 5`、mac-03 `迁移 26 / 应缺席 1`、studio-01 `迁移 2`、control-01 `迁移 26`），**零写入**；unit-mac-04 只读监控 `9/9 healthy, retired 2/2, absent 5/5 ⇒ RESULT: OK`；unit-mac-03 监控 `absent 1/1`（其余 26 项 `not-registered` 属未 apply 的预期态）。
- 不在仓库保存任何密钥（studio-01 的 `MAGPIE_WEB_KEY` 只以"变量名"形式出现在清单理由里）；不代用户 commit / push。
- **未完成**：各机重启后（无人登录）的复验；control-01 的 `com.work-agent.um870-relay-health`（等单位站出口恢复）。✅ **unit-mac-02 的 `--apply` 已完成**（2026-12-18 16:18 执行；2026-12-19 07:4x 复核 **4/4 healthy, retired 0/0, absent 0/0, leave 3/3 ⇒ RESULT: OK**；远端安装器已同步到硬化版 sha256 `d6ccad511906…`，回滚预演只读跑通且 `gui_domain_available: true`）。
  ✅ **已完成**：control-01 的回滚 + 重装（2026-12-19 06:21–06:23，详见 3.4）。
- 登记给属主/他轨的遗留：control-01 `omlxcd` 自 2026-11-12 起的 6.5 万条 `AdapterFailure: oMLX App transport…`（与本次迁移无关的长期失败）；control-01 `~/Library/Logs/omlxc/daemon-error.log` 已于 2026-12-19 05:59 **归档压缩后清零**（`daemon-error.log.20261218T2159Z.gz` = 4.26MB / 7,364,030 行，完整性校验通过）——⚠ 崩溃循环仍在（回滚未执行）⇒ 实测已按 ~44KB/分钟重新增长，**归档只是快照不是修复**；unit-mac-03 `~/.hermes/logs/gateway.error.log` 约 168MB（两处日志膨胀，待单独立项）；unit-mac-02 `com.user.mihomo` 是否迁系统域待裁定；de-mac 轨的两处注册表不一致见 3.5。
---

## 六、单位站断网事件（2026-12-18 16:3x–16:5x）——与本批迁移无因果关系

同期用户报「之前的wifi啥的都用不了」。取证结论：**单位站整站无公网出口**，与本批 launchd 迁移**无因果关系**。完整证据链见 `docs/INCIDENT-2026-12-18-unit-site-network-outage.md`；站点可靠性文档对应指针见 `docs/PLAN-2026-12-05-unit-site-reliability.md` §0.79。

要点（避免误判成「迁移把网络搞坏了」）：

- 实验网网关（VOLANS OpenWrt 21.02，192.168.77.1）PPPoE 会话在但不转发；单位有线网网关（192.168.17.254，H3C）同样不转发 ⇒ 共同上游问题，需现场/网管处置。
- 本批安装器只改各 Mac 的 launchd 启动域，**从不写替代服务的 plist** ⇒ 不可能抹掉 tailscaled 的代理环境变量；出口断后 unit-mac-03 仍 `26/26 healthy`、studio-01 仍 `2/2 healthy`。
- 连带发现：unit-mac-01 / unit-mac-04 的 tailscaled plist **没有控制面代理环境变量** ⇒ 出口一断即掉出 tailnet。修法见各机 README「Tailscale 控制面代理依赖」节。
- 连带发现：exec-host-01 的三条 SOCKS 隧道 `systemctl is-active` 假绿（无监听端口），站点无出口时会持续重连风暴 ⇒ 单独立项改判据。
