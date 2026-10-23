# 路线图与状态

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
- ⬜ 选定看门狗 VPS(候选 hk-vm / tencent-sv,两者 v6 出站已实测)并部署
- ⬜ `sync-drift.py` 接入:清单一致性、心跳新鲜度

## 阶段 2 — 实验网收敛 + Linux 基线

- ✅ 实验网登录事实:bot-01..05 与 um870 是 root 密钥登录、无 sudo(已写入清单)
- ✅ Ansible `base` 对 bot-02 的 ping 与 `--check --diff` 演练通过(并据此去掉了 recommends:32 包 → 2 包)
- ⛔ **实验网当前没有外网出口**(2026-10-23 实测):bot-02 能 ping 通本网网关 192.168.77.2,但 223.5.5.5 全丢包、DNS 解析失败、阿里云镜像不通。上游随身 WiFi 疑似掉线/无流量。bot-02 金丝雀因此**未应用**(apt 会挂住;已终止并确认 dpkg 干净、机器无任何改动)
- ✅ 由此加的防线:role 装包前连通性预检(`--check` 下也真执行,~22 秒明确失败);采集探针新增 `egress`,仅对 lab-gw 告警(实验网共享同一上游)
- ⬜ 上游恢复后:bot-02 应用 → 幂等复查零变更 → bot-03/04;**bot-05(PBS)与 um870(PVE)是 T0 关键设备,等你确认再动**
- 👤 lab-gw(bot-01)上线 Tailscale + ACL(见 `docs/NETWORK.md`)
- ⬜ 撤销 MBP 桥接;监控 lab-gw 外联(`egress` 探针已就绪,lab-gw 上线后生效)

## 阶段 3 — 指标 / 日志 / 备份

- ⬜ 统一 macOS `newsyslog`,取代 4 套轮转脚本
- ⬜ 每个任务输出结构化 `events.jsonl`
- ⬜ 备份回执刷新:Studio 的 `second-host-backup.json` 停在 10-19,mini 每天拉取但不回写
- ⬜ 季度恢复演练;VPS 异地加密副本(restic);Time Machine 目标修复或放弃
- ⬜ 视痛点再决定是否上 VictoriaMetrics + Grafana

## IPv6

- ✅ 评估与入站暴露实测(`docs/IPV6.md`)
- ✅ `v6_exposure.py` 已写,并用手工探测验证了同样的方法
- ⬜ 在 mini 上定时运行(已纳入 cycle.sh,每小时);mini 能 ssh 到 Studio,其 v6 地址会进 state.json

## 开放问题

1. lab-gw 用 bot-01 是否合适?
2. 外部看门狗用哪台 VPS?
3. muse 是什么设备?
4. magpie 等服务是否可以改为只绑 127.0.0.1 / tailnet?哪些依赖局域网访问?
