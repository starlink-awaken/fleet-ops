# 路线图与状态

> [!NOTE]
> **2026-12-01 V6.2 收敛快照**：下文主体为 2026-10 阶段化建设历史记录。随着 V6.2 All-Tailscale 统一落地，**38 台在册设备（⚠ 2026-12-02 订正：+`unit-nas-01` 单位 NAS、+`mbp-5-rex` 移动 MacBook、−`muse` 退役移除；含单位 19 台 Tailnet 节点、`unit-mac-03` M4 Pro、`unit-nas-01` 绿联 NAS）已完成命名与管理面收敛**；现行架构与实测入口请以 [DOCS INDEX](INDEX.md)、[ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md](ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md) 和 [`generated/INVENTORY.md`](../generated/INVENTORY.md) 为准。
>
> **当前仅剩 2 项实际待办**：
> 1. `unit-bot-05`（`bot-05` / `.25`）：单位唯一仍离线物理机，通电/接网线后补入 Tailnet 与采集序列号。
> 2. ~~`tencent-light-01`（`2026-12-15` 到期）：按 [`config/expiry.toml`](../config/expiry.toml) 清单有序撤收 DERP/ACL/看门狗~~ —— ✅ **2026-12-03 已执行**：先迁移后撤收（901 由 `bd-bj`/`derp-bj2` 承接，24h 观察期内客户端实测迁移、netcheck bjc 14ms、STUN 与 TLS 拨测全绿）→ 段 B 撤收完成：light/bj-aly derper 停用、cron 清、凭据与证书 shred、mini 看门狗切 `tencent-sv,bd-bj`、ACL 903 移除、仓内退场（`211277a`）⇒ 本条销账。✅ 2026-12-04 CF 侧两件补齐：删 DNS `derp-light`（1.1.1.1 已 NXDOMAIN）、`dns_cf` 令牌轮换（新令牌 `dns_cf-acme-fleet-20261204`·zone 级·仅 DNS Edit，分发 tencent-sh/bd-bj；旧令牌与孤儿 `work-agent-acme-fshwjw` 均已撤销，bj-aly 旧副本回收）。⏳ **2026-12-09 订正：用户口报实例「已续费一年」⇒ 到期日顺延至 `2027-12-15`，退租同步顺延**（同日实测 `82.156.154.76:22` TCP 仍 OPEN，实例在线）⇒ ⇒ DERP 职责撤收已完成项不变，但空实例在到期前仍在线计费 ⚠ **待裁决：作冷备（DERP 倒备候选／看门狗第四宿主／跳板）还是提前退租**。
> 3. ~~`unit-mac-02`（`unit-studio-01`）：Splash `:8001/:8002` 待迁为系统 LaunchDaemon 无头自启~~ —— ✅ **2026-12-01 SSH 实测已完成**：`/Library/LaunchDaemons/com.local.splash-moe-8001.plist` 与 `com.local.splash-dense-8002.plist` 均在 system 域 `running`（pid 即监听进程 · `KeepAlive` · 经 `~/.local/bin/serve-splash-*.sh` 拉起）⇒ 无头自启达成，本条销账。
> 4. `unit-mac-03`（M4 Pro）：确认单位新定位后，清理原家庭中枢遗留用户级 `crontab` 与旧 `LaunchAgents`。⚠ 2026-12-01 盘点：用户 `crontab` 已空；`~/Library/LaunchAgents/` 共 **31 个**（l4.* 全家桶 ×9 · omostation ×10 · magpie/omlxc/hermes/aetherforge/agora/kems 等），其中 `com.aetherforge.gateway`（:9290/:4000）、`com.kems.cockpit-mcp`、`ai.hermes.gateway` **仍在跑**（`com.agora.daemon` exit 1）⇒ **不是死遗留，清理须逐项裁决**。⚠ **2026-12-03 已处置**：逐项建议清单出清并获批 → kill 6 个死条目（`com.yetone.magpie` / `com.local.magpie-webdav` 死卷 / `com.omostation.test-archive-purge-7d` 死引用 / `com.learningevolution.concept-weave.monthly` 空桩 / `com.macpaw.CleanMyMac5.Updater` / `com.omostation.zhixing-tailnet-proxy` 迁移残留）⇒ 余 25 个；`l4.*` ×9 判定保留（L4 主场在本机：2026-12-03 06:20 仍在写日志，mini 上同名条目是 10-28 后的死副本）。🟡 2026-12-04 两项裁决完毕：`ai.risense.respire.runtime` = `~/.rsrs/`（MBP 同款多机 respire/magpie 个人生态，11-05 装，含凭据与数据）→ **保留**；`zhixing-projection-fullrefresh` = 家庭中枢残留（fullrefresh 是 mini 职责，mac-03 缺 canonical/publisher 检出、10-11 起两个月从未成功）→ **已 kill**（republisher exit 0 保留），配套 `dotfiles 5418270` 修 `zhixing-refresh.sh` 路径。CleanMyMac 残留余 root 双 Agent 待 sudo（见 👤 项）。

> **2026-12-22 当前状态订正**：上面的“当前仅剩 2 项实际待办”是 2026-12-01 快照，不能覆盖本轮现场。当前 DERP 控制面已纳管 900、901、903、904、905、906、907、908 八个 Region，906 不再是空实例。全 Region 外部观察器已完成仓内合同测试与 8/8 HTTPS+STUN dry-run，但尚未部署到任何 VPS，仍需单独的运行窗口、观察器副本、DERP SSOT 路径和专用推送地址。故障域审计结论为 `REVIEW_REQUIRED`，900/901 共用 `tencent-sh`，Tencent Cloud 与 Alibaba Cloud 内仍分别存在供应商和 ASN 集中度。其余待办以各阶段的当前回执和 `config/expiry.toml` 为准，不再使用本段旧快照推断完成度。

图例:✅ 已完成并验证 · 🟡 已写好未部署 · ⬜ 未开始 · 👤 需要你操作(我无法代办)

## 阶段 0 — 止血

- ✅ 重新加载 Studio 的 `studio-health`(根因:手改进去的 `LimitLoadToSessionType=Background`,图形会话登录后永不加载;见 `docs/runbooks/rb-001`)
- ✅ 发现并记录:macOS 必须看数据卷磁盘(`df /` 会误导;见 rb-002)。mini 数据卷 **86%**、MBP **82%** 已越过 80% 警戒线
- ⬜ mini 瘦身:`.cache/uv` 15G(可重建)、`.bun` 10G、`mac-local-ai-mini-2026-10-13` 6.9G 等,**逐项确认后**再清
- ✅ Studio 日志轮转:`tools/rotate_logs.py` + launchd 每天 03:40;已实测 launchd 日志为 O_APPEND、copytruncate 安全;日志目前都 <1MB,是提前布好的护栏
- ✅ 网关密钥迁入钥匙串:`~/.zshrc`、`studio-keepwarm.py`、`~/.local/bin/studio` 三处已改为运行时取值,keepwarm 与 `studio` 在图形会话里端到端验证通过(见 rb-003)
- 👤 **建议轮换该网关密钥**:迁移前它以明文出现在会话中;Claude Code 自己的会话记录和 shell 快照里仍有旧值,我不改写这类产物(见 rb-003)
- ✅ MBP 的 `test-all` 已加回 crontab(07:23,crontab 已备份到 ~/Backups)
- ⬜ MBP 上 `test-all` 仍有 5 个新红,全是 magpie refresh/scene-state 测试;MBP 的 local-ops 与 mini 不在同一提交且有未提交改动。属 magpie 域,未动
- ⬜ mini 的 dotfiles 有他人未提交的在途改动(已暂存的删除),**不替别人提交**,需要确认归属
- 👤 Studio `gh auth login`(现在靠 MBP 中转推送,登录后可直接推)

## 阶段 1 — 单一事实源 + 告警骨架

- ✅ `inventory/hosts.toml`(22 台)+ 校验器 + 生成器(ssh 片段 / 节点 JSON / Ansible 清单)
- ✅ `notify`:路由、冷却去重、tier 降级、静音、恢复
- ✅ `heartbeat`:声明项核对("从未出现"也算失败)
- ✅ `collect`:Linux/macOS 统一探针;真实机器验证通过
- ✅ SwiftBar 插件:Python 3.12 与 macOS 自带 3.9 均验证
- ✅ 测试 36+ 项;含"仓库无密钥"守卫
- 🟡 `watchdog.sh`(VPS 外部看门狗):已在 macOS 与 Linux 验证;hub 侧推送已接好(`~/.config/fleet-ops/watchdog` 写 VPS 别名即启用),**VPS 上未部署**——需要你提供该 VPS 专用的推送地址(我不会把 mini 上的 webhook 复制过去)
- ✅ 在 hub(mini)上用 launchd 调度(`com.fleetops.cycle`,5 分钟):采集+告警+心跳+每小时 IPv6 暴露检查;Studio 跑轻量周期(心跳经 hub 告警);Studio/MBP 的 SwiftBar 经 `sync` 任务读 hub 状态
- ✅ 推送通道:mini 上 `channels.toml` 指向现有 `clash-notify.sh`(企业微信),用 `ok_match` 判成败(该脚本总返回 0)。**未发测试消息**(那是个群,可能有别人)
- 🟡 看门狗 **tencent-sv 已部署但尚未"上膛"**(用户 2026-10-24 确认采用):脚本与 `watchdog.conf`(`fleet-collect=600`)已就位于 `~/.fleet-ops/`;mini 的 `~/.config/fleet-ops/watchdog=tencent-sv`,每个采集周期把 `fleet-collect` 心跳推过去(实测落盘 `hb/fleet-collect.json`);失联检测在 VPS 上用演练数据验证过(新鲜不报、过期报、缺推送地址 rc=3)。**未装 cron**——缺专用推送地址时装上只会每 5 分钟报错,等于静默失败。
  - 👤 用户在 VPS 上自己写推送地址(密钥不进聊天):`ssh tencent-sv 'umask 077; echo "<推送URL,用 {msg} 占位消息>" > ~/.fleet-ops/push-url'`(Bark 例:`https://api.day.app/<key>/{msg}`;企业微信机器人、Telegram 也可,需 `{msg}` 形式的 GET)
  - 之后我装 cron:`*/5 * * * * $HOME/.fleet-ops/watchdog.sh >>$HOME/.fleet-ops/watchdog.log 2>&1`(保留原有腾讯云 stargate 那一行;原 crontab 已备份到 `~/.fleet-ops/crontab.backup`)并做一次真实失联演练(须先征得用户同意发一条测试消息)
- 🟡 `sync-drift.py` 接入:补丁已备好(`docs/patches/sync-drift-fleet.patch`,验证可应用),**未应用**——dotfiles 仓有分叉与别人未提交的改动,待负责人审阅

## 阶段 2 — 实验网收敛 + Linux 基线

- ✅ 实验网登录事实:bot-01..05 与 um870 是 root 密钥登录、无 sudo(已写入清单)
- ✅ Ansible `base` 对 bot-02 的 ping 与 `--check --diff` 演练通过(并据此去掉了 recommends:32 包 → 2 包)
- ⛔ **实验网当前没有外网出口**(2026-10-23 起)。**根因已查明(2026-10-24 更正)**:实验网的默认网关 192.168.77.2 **就是 MBP 自己**(USB 网卡 en8),出口靠 MBP 上的 pf NAT 规则 `/etc/pf.anchors/mbp-nat`(`nat on en10 from 192.168.77.0/24 …`,10-19 手工建立)。MBP 在 10-23 10:49 重启后:① `net.inet.ip.forwarding` 回到 0;② pf 规则是手工加载的、没写进 `pf.conf`,重启即丢;③ 单位侧 USB 网卡从 en10 变成了 en11,规则里的接口名已不存在。三个原因任一个都足以断网。此前"上游随身 WiFi 掉线"的判断是错的——当时 ping 通的"网关"是 MBP 自己。修复需要 MBP 上的 root(sudo 要密码,我无法代办)。
- ✅ 由此加的防线:role 装包前连通性预检(`--check` 下也真执行,~22 秒明确失败);采集探针新增 `egress`,仅对 lab-gw 告警(实验网共享同一上游)
- ⬜ 上游恢复后:bot-02 应用 → 幂等复查零变更 → bot-03/04
- ✅ 2026-10-24 用户同意对 bot-05(PBS)与 um870(PVE)应用基线。已按 T0 最小集合准备 `ansible/playbooks/group_vars/role_{hypervisor,backup}.yml`:不装 unattended-upgrades、PVE 不 update_cache(企业源无订阅 401)、只补 node_exporter(仅 127.0.0.1)等缺失包;两台时区本就是 Asia/Shanghai,不会移动备份/定时任务时刻。仍需外网恢复,且**先 `--check --diff` 给你看再正式应用**
- 👤 lab-gw 改为 um870 上专用 LXC `lab-gw-01`(ADR-0005);上线需外网恢复 + 你在 Tailscale 管理台建 ACL / auth key(见 `docs/NETWORK.md`)
- ⬜ 撤销 MBP 桥接;监控 lab-gw 外联(`egress` 探针已就绪,lab-gw 上线后生效)

## 阶段 3 — 指标 / 日志 / 备份

- ✅ 日志治理(2026-10-24):`rotate_logs.py` 新增 `prune_after_days`(按天数清理应用自建日志,只删 $HOME 下的普通文件、不跟随符号链接,有演练模式);`config/logs.toml` 覆盖 mini/MBP/Studio;`com.fleetops.logrotate` 已装到三台机器。首轮实测释放:mini 901MB(豆包 10 天前的 `saman_*.log`)、MBP 154MB(过期 Codex 日志)+ 轮转 3 个从未轮转的大日志(kilo/opencode 188MB 等)
- ⬜ 不做 `/etc/newsyslog.d`:需要 root,而用户态 `rotate_logs.py` 已覆盖;已有的各套轮转(Workspace 的 `bin/ssot/log-rotate.py` cron、MBP 的 `zvec-log-rotate.sh`、`/etc/newsyslog.d/ai-stack-newsyslog.conf`、Studio 的 `rotate-magpie-logs.py`)**没有被替换或停用**,避免双写;只补它们没覆盖的缺口。以后要合并再逐个迁
- ✅ 任务事件日志 `tools/events.py`:每个 cycle 步骤与 logrotate 写一行 `jobs.jsonl`(ok/fail、耗时、退出码);hub 每小时增量拉取 studio-01/infer-01 并入 `jobs-all.jsonl`;SwiftBar 新增"任务失败"段。注意 `events.jsonl` 是 notify 的告警历史,别混用
- ✅ 清单漂移检查 `tools/drift_check.py`(hub 每小时):tailnet 在线但清单没有 → warn;离线 >30 天的遗留节点 → info;清单 active 的 tailnet 机器找不到节点 → info;`generated/` 过期 → warn。首次实测"清单与现实一致"
- ✅ 更正:Studio 配置备份**一直在跑**——mini 每天 03:30 拉取 allowlist 配置归档(13 个归档,最新 10-24 03:15,372KB)。Studio 侧 `second-host-backup.json` 只是 10-19 一次性回执,不代表停了。已加心跳 `studio-pull-backup`(盯 mini 上 `last-sync.json`),以后真停了会告警
- ⬜ 备份仍缺:Time Machine 未配置目标;无异地副本;`retention_cleanup` 为 DISABLED(目前每天仅 25KB,不急)
- ⬜ 季度恢复演练;VPS 异地加密副本(restic);Time Machine 目标修复或放弃
- ⬜ 视痛点再决定是否上 VictoriaMetrics + Grafana

## IPv6

- ✅ 评估与入站暴露实测(`docs/IPV6.md`)
- ✅ `v6_exposure.py` 已写,并用手工探测验证了同样的方法
- ⬜ 在 mini 上定时运行(已纳入 cycle.sh,每小时);mini 能 ssh 到 Studio,其 v6 地址会进 state.json

## 开放问题

已决(2026-10-24):lab-gw 不用 bot;baseline 可应用到 bot-05/um870;mini 清理已做;muse 已登记。

1. 外部看门狗:是否采用 tencent-sv?需要一个**专用**推送地址(不复用 mini 的 webhook)。
2. lab-gw-01 的 LXC 形态是否认可?(上线前提:实验网恢复外网)
3. ~~muse:无法登录,需在该机上开 ssh 才能纳管。~~ ✅ 已关闭(2026-12-02 退役移出在册清单, 在册 38 台)。
4. magpie 绑定:用户已同意改,但改 plist 被权限分类器拦下(见下)。

## 用户待办(按时间)

- 🔑 **轮换 magpie 网关密钥**(迁移前以明文出现过;Claude Code 会话记录与 shell 快照里仍有旧值)。轮换后需同步:Studio 钥匙串 `fleet-ops/magpie-gateway`、mini/MBP 的 magpie providers 配置。属 magpie 域,由用户执行或明确授权。
- 实验网上游(随身 WiFi)恢复。
- Tailscale 管理台:`tag:lab-gw` + ACL + auth key(密钥不要发给我)。
- Studio 启动 SwiftBar 应用(可选)。

## magpie 绑定的结论(待授权)

- `:3430` Web 界面:`com.yetone.magpie.serve.plist` 里 `--web=0.0.0.0:3430` → 改 `--web=127.0.0.1:3430`。mini/MBP 的 providers 只引用 `100.74.244.58:3425`,没人用 3430,可安全收紧。
- `:3425` 网关:**必须保持对 tailnet 可达**(mini、MBP 都经 `http://100.74.244.58:3425` 使用)。magpie 没有网关绑定参数,不能改成只绑 tailnet;靠 Bearer 密钥 + 路由器不开放入站 + 每小时 IPv6 暴露检查兜底。
- 改动前备份 plist 到 `~/.config/studio-setup-backup-20261023/`,重载有数秒网关中断。

## Studio 加固(2026-10-24)

- ✅ SwiftBar 已启动,并装了 `com.fleetops.swiftbar` LaunchAgent(登录后自动拉起)
- ✅ 体检基线:磁盘 12%、内存空闲 91%、无失败的 LaunchAgent、FileVault/防火墙(隐身)/SIP 均开
- 👤 **AirPlay 接收器仍在监听 `*:5000/7000`**:`defaults` 的旧键在 macOS 27 上无效(已写入验证后还原,无残留)。需在 系统设置 → 通用 → 隔空投送与接力 → AirPlay 接收器 手动关闭
- 👤 **`lmlink-connector`(`*:34378`)** 属于 LM Studio(`~/.lmstudio/extensions/frameworks/lmlink-connector-*`),已运行 10 小时、无连接。不用 LM Link 就在 LM Studio 设置里关;我没有退出或卸载 LM Studio
- 👤 FileVault:用户选择**关闭**(见 `docs/runbooks/rb-004-studio-reboot-filevault.md`)。需用户在 Studio 上执行 `! sudo fdesetup disable`,解密完成后再开自动登录并重启验证
- 👤 Tailscale ACL 收紧 Studio:草案见 `docs/NETWORK.md`「Studio 访问收紧」

## tencent-sv 加固(2026-10-24,用户授权)

- ✅ SSH:`/etc/ssh/sshd_config.d/10-fleet-ops.conf` → 禁用密码与键盘交互登录,`MaxAuthTries 3`,`LoginGraceTime 30`。依据:近 30 天所有成功登录均为公钥,密码失败记录为 0;`authorized_keys` 仅 2 把(腾讯云控制台密钥对 + mini)。验证:新公钥连接正常、仅密码登录被拒。回滚:删该文件并 `systemctl reload sshd`
- ✅ 主机防火墙:`firewalld` 启用并开机自启,放行 `ssh` + `8443/tcp`(xray),移除未用的 `cockpit`。验证:SSH 正常、从 hk-vm 与 mini 访问 8443 通
- ⚠️ **坑**:该机 `PATH` 里 `/usr/local/sbin/sshd` 排在系统 `/usr/sbin/sshd` 之前,是另一个二进制,读不了 crypto-policies;用它做 `sshd -t/-T` 会得到**错误的"生效值"**。校验必须用 `/usr/sbin/sshd -t` / `-T`(本次先踩了这个坑,已用正确二进制复核)
- 未做(有意):fail2ban——关闭密码登录且无失败记录后收益很低;自动安全更新——待评估 dnf-automatic

## 用户待办(新增)

- 🔔 **看门狗专用推送地址**(todo,2026-10-24 用户要求记录):`ssh tencent-sv 'umask 077; echo "<URL,含 {msg}>" > ~/.fleet-ops/push-url'`,写好告诉我,我装 cron 并做真实失联演练(发测试消息前会先问)
- 🔑 轮换 magpie 网关密钥
- 💻 Studio:`! sudo fdesetup disable` → 自动登录 → 重启验证
- 💻 Studio:关闭 AirPlay 接收器;LM Studio 里关 LM Link
- 🌐 Tailscale 管理台:`tag:lab-gw` / ACL / Studio 访问收紧
- 🔌 单位:检查随身 WiFi(灯、网口、7 口)

## 新发现(2026-10-24,日志盘点时)

- 🔒 **MBP `~/.local/state/secret-sanitize-backup-20261021-210650/`**:含 Codex/Claude 会话记录的**脱敏前原件**(单文件最大 1.1GB,合计 2GB+)。脱敏要去掉的明文密钥,在这份备份里仍然存在,同时占着 MBP 磁盘(84%)。建议:确认脱敏后的会话可用后,安全删除该备份。属用户自己的工具产物,我没动,也没读内容。
- 🧹 mini `~/.local/share/kilo.bak-20260819/`(146MB,235 天前的备份目录)、`gac-watchdog-*.log.1`(59MB):不是日志轮转范畴,留给你决定。

## macOS 软件基线(2026-10-25)

- ✅ `macos/` 基线(Brewfile.common/studio、tmux.conf)与 `make brew-check`;三台通用 CLI 已对齐,详见 `docs/MACOS-BASELINE.md`
- ✅ mini/MBP 补装缺失工具(含两台都缺的 git-lfs);Studio SSH 复用 + 引入 fleet 别名
- 👤 `! sudo scutil --set HostName studio-01`(Studio 主机名仍显示 bogon)
- ✅ Studio skills 精选子集(`make skills-sync`)+ MCP deepwiki/exa + 语言服务器;docker 已升级
- ⬜ 可选:把 `brew-check` 接入 `drift_check`,按周报告各机基线漂移
