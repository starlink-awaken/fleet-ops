# 架构

> 本文管**采集监控面**(数据流/组件/告警/调度)。网络面全景(传输三通道/DERP/DNS/证书/故障推演矩阵)见 [NETWORK-ARCHITECTURE.md](NETWORK-ARCHITECTURE.md)(2026-11-09); 实验网专题见 [NETWORK.md](NETWORK.md); v6 策略见 [IPV6.md](IPV6.md)。

## 为什么有这个仓库

事故复盘(`local-ops/maintenance/`)里反复出现同一类根因:**漂移、双写、静默失败**。机器增多后这些问题只会变多。症结不是缺工具,而是:

- 同一台机器在 4 份清单里有 2–4 种叫法,互不引用;
- 周期任务挂了没人知道(studio-health 掉线 2 天、fleet 巡检因误注释 ssh-fail 3 天);
- 告警分散在 5 条通道,没有路由、去重、升级;
- 调度(launchd/cron)没有 registry,各机手工维护;
- 实验网靠一台会休眠的笔记本做桥。

## 数据流

```
 inventory/hosts.toml ──inventory_gen──▶ generated/{ssh_config.fleet, nodes.json, ansible_inventory.ini, INVENTORY.md}
          │
          ▼
   collect.py (hub 上每 5 分钟)
     ├─ 经 ssh 对每台机器跑同一段只读探针
     ├─ 写 state.json ───────────────┐
     ├─ 阈值判断 → notify.py ─┐       │
     └─ heartbeat beat ───────┼──▶ alerts.json / events.jsonl
                              │       │
    双 VPS 看门狗 ◀─ push ┘    │       ├─▶ HawkUI(:3000, WS<1s 广播, launchd 守护)
  (sv+light 互备,            │       │      └─ 自写 health.json → 心跳反监控
   失联则推送)                │       └─▶ SwiftBar(只读展示 + ssh直达/动作/阈值告警)
                              │       │
   schedule.toml(调度真源) ── schedule_check 对账(每小时, 漂移告警)
   restic 备份: studio-ts 主 repo + unit-studio 异地副本(Phase 2)
```

## 组件职责

| 组件 | 职责 | 刻意不做 |
|---|---|---|
| `inventory/hosts.toml` | 机器事实与角色、tier、zone、可达方式 | 不放密钥、不放 IPv6 地址 |
| `tools/collect.py` | 统一只读探针;写 `state.json`;按阈值调 `notify` | 不修改任何被采集机器 |
| `tools/notify.py` | 路由、冷却去重、tier 降级、静音、恢复、日报 | 不内置任何 webhook;通道命令在本机配置 |
| `tools/heartbeat.py` | 声明项核对:从未出现 / 超时 | 不改被托管任务的代码(用产物 mtime 当心跳) |
| `tools/watchdog.sh` | VPS 上盯 hub 心跳 | 不依赖 hub 本身 |
| `tools/v6_exposure.py` | 从外部探测家里 v6 入站 | 不把地址外发给第三方服务 |
| `tools/schedule_check.py` | 调度声明(schedule.toml) vs 实机 plist 对账 | 不生成/不落 plist(生成归 inventory_gen 域) |
| `tools/drift_check.py` | tailnet 对账 + 未纳管节点 + KiwiVM 重置哨兵 + 到期真源↔日历投影 + 中枢采集启动路径契约 + swap 占用高位但当前无内存压力(历史换出残留, 只报警不抑制) | 不自动改清单 |
| `tools/open_ssh.py` | 菜单栏 ssh 直达(iTerm 开窗, 必须本机执行) | 不经 hub 转发 |
| `hawkui/`(server.py) | web 面板: WS 广播/拓扑/exec 三层授权/自定义阈值 | 对 fleet 产物只读;自身状态只写本目录 |
| `swiftbar/fleet.1m.py` | 展示 + 触发动作 + HawkUI 阈值告警透出 | 不采集、不直接连机器 |

## 告警策略

- 严重度 `info → 日报`,`warn → 日报 + 菜单栏`,`crit → 日报 + 菜单栏 + 手机推送`。
- **tier 门控**:只有 T0/T1 的 crit 会推送;T2 的 crit 自动降为 warn(实验网 worker 掉线不应半夜叫醒你)。
- 去重键 `host/check`;冷却 crit 10 分钟、warn 1 小时;**严重度升级立即发送**。
- 恢复显式记录;静音有到期时间。
- 外部通道未配置时事件里记 `push-unconfigured`,而不是静默丢弃。

## 调度(已落地, 2026-11-07)

`config/schedule.toml` 是 fleet 域调度的唯一事实源;`tools/schedule_check.py`(每小时挂 cycle.sh)对账
声明 vs 实机 launchd plist,漂移即告警 —— 手改 plist 会被逮住。设计取舍:只对账不生成(生成器是
inventory_gen 域,一个工具不做两张皮);只收编 fleet 域,Workspace/clash-speed 外域不碰。
kind 语法:`interval:秒 | daily:H:M | minutes:m1,m2`。加新调度三步:schedule.toml 声明 → 部署 plist →
下个整点对账绿。

## 与现有体系的关系

- `dotfiles`(shell 四件套、Brewfile、bootstrap)继续负责 macOS 个人环境;本仓库不重复。
- `local-ops`(aictl、secretctl、magpie 工具)继续负责 AI 栈与密钥;本仓库只提供清单与监控骨架,逐步让 aictl 的 `nodes` 由 `generated/nodes.json` 生成。
- `work-agent`(WorkAgent、ops_engine)的 `machine-anchors.json` 保存物理身份(machine-id);本仓库 id 命名与之对齐。
- 密钥红线沿用:凭据只在钥匙串/本机私有文件,不进任何仓库。
