# 路线图与状态

图例:✅ 已完成并验证 · 🟡 已写好未部署 · ⬜ 未开始 · 👤 需要你操作(我无法代办)

## 阶段 0 — 止血

- ✅ 重新加载 Studio 的 `studio-health`(根因:手改进去的 `LimitLoadToSessionType=Background`,图形会话登录后永不加载;见 `docs/runbooks/rb-001`)
- ✅ 发现并记录:macOS 必须看数据卷磁盘(`df /` 会误导;见 rb-002)。mini 数据卷 **86%**、MBP **82%** 已越过 80% 警戒线
- ⬜ mini 瘦身:`.cache/uv` 15G(可重建)、`.bun` 10G、`mac-local-ai-mini-2026-10-13` 6.9G 等,**逐项确认后**再清
- ⬜ Studio 日志轮转(`mlx.error.log`、`keepwarm.log`)
- ⬜ Studio 两处明文 magpie key 迁钥匙串(`~/.zshrc`、`studio-keepwarm.py`)
- ⬜ MBP 的 `test-all` 加回 crontab 并处理 5 个新红
- ⬜ mini 的 dotfiles 有他人未提交的在途改动(已暂存的删除),**不替别人提交**,需要确认归属
- 👤 Studio 开 Remote Login(`sudo systemsetup -setremotelogin on`),否则 hub 无法采集它
- 👤 Studio `gh auth login`(之后才能直接推这个仓库)

## 阶段 1 — 单一事实源 + 告警骨架

- ✅ `inventory/hosts.toml`(22 台)+ 校验器 + 生成器(ssh 片段 / 节点 JSON / Ansible 清单)
- ✅ `notify`:路由、冷却去重、tier 降级、静音、恢复
- ✅ `heartbeat`:声明项核对("从未出现"也算失败)
- ✅ `collect`:Linux/macOS 统一探针;真实机器验证通过
- ✅ SwiftBar 插件:Python 3.12 与 macOS 自带 3.9 均验证
- ✅ 测试 36+ 项;含"仓库无密钥"守卫
- 🟡 `watchdog.sh`(VPS 外部看门狗):已在 macOS 与 Linux 验证编码与流程,**未部署**
- ⬜ 在 hub(mini)上用 launchd 调度 `collect.py --notify`(5 分钟)与 `heartbeat.py check --notify`
- 👤 配置推送通道:`~/.config/fleet-ops/channels.toml`(复用现有 Bark/WeCom 脚本,不入仓)
- ⬜ 选定看门狗 VPS(候选 hk-vm / tencent-sv,两者 v6 出站已实测)并部署
- ⬜ `sync-drift.py` 接入:清单一致性、心跳新鲜度

## 阶段 2 — 实验网收敛 + Linux 基线

- 🟡 Ansible `base` role + playbook 已写,**未对任何机器运行**
- ⬜ 实验网机器可达性:确认 ssh 用户(root 还是 sudo)——bot/um870 上未找到 `sudo`
- ⬜ 对 bot-02 `--check --diff` → 单台应用 → 逐台推开
- 👤 lab-gw(bot-01)上线 Tailscale + ACL(见 `docs/NETWORK.md`)
- ⬜ 撤销 MBP 桥接;监控 lab-gw 外联

## 阶段 3 — 指标 / 日志 / 备份

- ⬜ 统一 macOS `newsyslog`,取代 4 套轮转脚本
- ⬜ 每个任务输出结构化 `events.jsonl`
- ⬜ 备份回执刷新:Studio 的 `second-host-backup.json` 停在 10-19,mini 每天拉取但不回写
- ⬜ 季度恢复演练;VPS 异地加密副本(restic);Time Machine 目标修复或放弃
- ⬜ 视痛点再决定是否上 VictoriaMetrics + Grafana

## IPv6

- ✅ 评估与入站暴露实测(`docs/IPV6.md`)
- ✅ `v6_exposure.py` 已写,并用手工探测验证了同样的方法
- ⬜ 在 mini/MBP 上定时运行(需要 VPS 别名);Studio 开 Remote Login 后其 v6 地址才会进 state.json

## 开放问题

1. lab-gw 用 bot-01 是否合适?
2. 外部看门狗用哪台 VPS?
3. muse 是什么设备?
4. magpie 等服务是否可以改为只绑 127.0.0.1 / tailnet?哪些依赖局域网访问?
