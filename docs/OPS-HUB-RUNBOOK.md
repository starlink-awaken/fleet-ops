# 运维中枢 恢复 Runbook 与责任矩阵

- **版本**：2026-12-10（对应 `DEC-20261210-04`）
- **评估性质**：`PROXY_ASSESSMENT`（创造者授权代理，非独立复核）
- **适用对象**：`unit-mac-03` 上运行的运维中枢（HawkUI :3000 / 世界观察台 :18633 / 采集周期 / SLO 采样）
- **上位约束**：不改变 `baseline/01–04`、`harness/AGENTS.md`、`decisions/007`；本文件是运行手册，不是权威。

---

## 一、责任矩阵

| 角色 | 承担者 | 职责 | 边界 |
|---|---|---|---|
| 最终责任 | 创造者 | SLO 目标、是否继续运行的最终裁决 | — |
| 日常值守 | **cron 自动**（watchdog 每分钟 + SLO 每 5 分钟） | 检测并自愈；违约时告警 | 只做恢复，不做架构变更 |
| 人工介入 | 创造者 / 受委托执行者 | 自愈失败、跨机接班、授权相关操作 | 需明确授权范围 |
| 独立复核 | **（空位）** | 本链路的独立评价 | 当前无独立复核者；本文件全部结论为代理评估 |

> **诚实标注**：L4 要求"权威 Owner 签收"。本链路当前是**创造者授权代理签收**，独立复核位置为空。这一点在 L4 评估中作为**残留缺陷**记录，不掩盖。

---

## 二、故障分类与处置

### F1 · 单服务进程死亡

| 项 | 内容 |
|---|---|
| 检测 | watchdog 每分钟按端口探测：`:3000` / `:18633` 无监听 |
| 自动恢复 | watchdog 拉起，实测 **≤24 秒** 恢复 |
| 人工介入条件 | 连续 3 个周期仍起不来 → watchdog 发 `crit` 告警 |
| 人工步骤 | `ssh unit-mac-03 'tail -40 ~/.local/state/fleet-ops/watchdog/<name>.out'` 查原因；确认 venv 与 genesis-ops 存在后手工拉起 |

### F2 · Serve 配置丢失（tailscaled 重启/升级）

| 项 | 内容 |
|---|---|
| 检测 | `cycle.sh` 内 `serve_guard.py` 每 300s 校验 |
| 自动恢复 | 幂等重建 `serve --bg --http=<port>`，实测恢复后 200 |
| 人工介入条件 | 重建失败 → `serve_guard` 非零退出，`cycle` 日志留痕 |
| 人工步骤 | `tailscale --socket=/var/run/tailscale.brew.sock serve status` 确认；必要时 `serve reset` 后重下 |

> ⚠ **2026-12-10 补充（血泪教训，务必先读）**
>
> 1. **serve 的 handler 只在 tailscaled 启动时从 state 加载**。运行时 `serve --bg ...` 只写配置，
>    **不注册 handler** ⇒ 改完配置不重启 tailscaled，请求仍返回 404。
>    验证"是否真的生效"必须**重启后立即实测**，不能只看 `serve status`。
> 2. **反向代理 target 必须写 `127.0.0.1`，不能写 `localhost`**：macOS 把 `localhost` 解析到
>    `::1`，而多数本地模型服务只监听 IPv4 ⇒ 稳定 **502**。
> 3. **serve_guard 评 L3 而非 L4**：它保证"配置存在且正确"，**不保证 handler 生效**；
>    且其原 L4 结论的 93/93 样本仅来自 `unit-mac-03`，不可外推到全舰队。
> 4. **serve_guard 需要 3.11+ 解释器**（读 TOML 注册表）。本机 `/opt/homebrew/bin/python3` 是
>    3.9 会以 `rc=2` 明确报 `UNUSABLE`（不静默假 PASS）。`cycle.sh` 已改用 `python3.13`。
> 5. 设计层面见 `ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md` §七（三层暴露模型 + 何时改用 forwarder）。


### F3 · 采集停滞

| 项 | 内容 |
|---|---|
| 检测 | watchdog 读 `state.json` 的 `ts`，age > 900s 判定停滞 |
| 自动恢复 | 触发 `cycle.sh` 重新采集 |
| 人工介入条件 | 触发后 age 仍不下降 → 说明采集器本身故障 |
| 人工步骤 | 查 `~/Library/Logs/fleet-ops/cycle.log`；核对 `collect` 作业在 `jobs.jsonl` 的最近状态 |

### F4 · 中枢宿主整体不可用（单点故障）

| 项 | 内容 |
|---|---|
| 检测 | 外部探测（MBP 侧 `verify-ops-hub-reach.sh`）连续失败 |
| 自动恢复 | **无**（cron 跑在宿主自己身上，宿主死了 cron 也停） |
| 当前状态 | **PARTIAL — 已知 L3 缺口** |
| 人工步骤 | ① 确认宿主电源/网络（可参考 `DEC-20261210-03` 的只读排查方法）；② 若需长期接管，在备用节点（`unit-mac-04` / `home-mac-01`）部署同一套 cron 作业 + `sync-genesis-data.sh`，并把 Tailscale Serve 指向备用节点 |
| 接班前置条件 | 备用节点需具备：fleet-ops 检出、`.venv-obs`、genesis-ops 数据副本、`tag:hub` 标签 |

> ⚠ **这是当前链路离 L3「可控制与恢复」的唯一实质缺口**：中枢宿主是单点，接班方案已有文档化路径但**尚未实际演练**。

---

## 三、验证命令速查

```bash
# 服务可达性（必须绕过本机代理，否则 Clash 对 *.ts.net 返回 502 假阳性）
curl --noproxy '*' -s -o /dev/null -w '%{http_code}\n' \
  "http://unit-mac-03.starling-lungfish.ts.net:3000/api/overview"
curl --noproxy '*' -s -o /dev/null -w '%{http_code}\n' \
  "http://unit-mac-03.starling-lungfish.ts.net:18633/world.html"

# SLO 矩阵
ssh unit-mac-03 '~/Project/fleet-ops/.venv-obs/bin/python ~/Project/fleet-ops/tools/slo_monitor.py --no-write'

# 跨机可达性
~/Project/fleet-ops/tools/verify-ops-hub-reach.sh unit-mac-01 unit-mac-04

# cron 作业一览
ssh unit-mac-03 'crontab -l | grep -v "^#" | grep -v "^$"'

# 看门狗恢复记录
ssh unit-mac-03 'tail -20 ~/.local/state/fleet-ops/watchdog/watchdog.log'
```

---

## 四、演练记录

| 日期 | 演练项 | 结果 | 证据 |
|---|---|---|---|
| 2026-12-09 | 单服务 kill → 自愈 | PASS（launchd 时代） | 早于 cron 改造 |
| 2026-12-09 | 双服务同时 kill → cron 自愈 | PASS，24 秒 | `watchdog/watchdog.log` 01:40:00–01:40:04Z |
| 2026-12-09 | Serve 配置清空 → 自愈 | PASS，MBP 侧 000 → 200 | `serve_guard.py` 输出 |
| 2026-12-10 | 三项联合演练（见下） | 见评估报告 | `genesis-collaboration/evidence/ops-hub-l4-drill-20261210.json` |

> 演练只做**可逆**操作（kill 进程、清 Serve 配置），不做宿主断电、不改 ACL、不删数据。
