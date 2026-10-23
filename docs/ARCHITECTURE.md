# 架构

## 为什么有这个仓库

事故复盘(`local-ops/maintenance/`)里反复出现同一类根因:**漂移、双写、静默失败**。机器增多后这些问题只会变多。症结不是缺工具,而是:

- 同一台机器在 4 份清单里有 2–4 种叫法,互不引用;
- 周期任务挂了没人知道(studio-health 掉线 2 天、fleet 巡检因误注释 ssh-fail 3 天);
- 告警分散在 5 条通道,没有路由、去重、升级;
- 调度(launchd/cron)没有 registry,各机手工维护;
- 实验网靠一台会休眠的笔记本做桥。

## 数据流

```
 inventory/hosts.toml ──inventory_gen──▶ generated/{ssh_config.fleet, nodes.json, ansible_inventory.ini}
          │
          ▼
   collect.py (hub 上每 5 分钟)
     ├─ 经 ssh 对每台机器跑同一段只读探针
     ├─ 写 state.json ───────────────┐
     ├─ 阈值判断 → notify.py ─┐       │
     └─ heartbeat beat ───────┼──▶ alerts.json / events.jsonl
                              │       │
         外部 VPS 看门狗 ◀─ push ┘       ▼
       (盯 hub 心跳,失联则推送)    SwiftBar fleet.1m.py(只读展示 + 一键操作)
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
| `swiftbar/fleet.1m.py` | 展示 + 触发动作 | 不采集、不直接连机器 |

## 告警策略

- 严重度 `info → 日报`,`warn → 日报 + 菜单栏`,`crit → 日报 + 菜单栏 + 手机推送`。
- **tier 门控**:只有 T0/T1 的 crit 会推送;T2 的 crit 自动降为 warn(实验网 worker 掉线不应半夜叫醒你)。
- 去重键 `host/check`;冷却 crit 10 分钟、warn 1 小时;**严重度升级立即发送**。
- 恢复显式记录;静音有到期时间。
- 外部通道未配置时事件里记 `push-unconfigured`,而不是静默丢弃。

## 调度(待落地)

目标是 `config/schedule/<role>.yaml` 声明所有周期任务并由生成器渲染 plist/crontab,把 mini 上 `scheduler-compile.py`"生成,勿手改"的做法推广到全部机器。当前只有 `collect.py` 与 `heartbeat.py check` 需要被调度,见 `docs/ROADMAP.md`。

## 与现有体系的关系

- `dotfiles`(shell 四件套、Brewfile、bootstrap)继续负责 macOS 个人环境;本仓库不重复。
- `local-ops`(aictl、secretctl、magpie 工具)继续负责 AI 栈与密钥;本仓库只提供清单与监控骨架,逐步让 aictl 的 `nodes` 由 `generated/nodes.json` 生成。
- `work-agent`(WorkAgent、ops_engine)的 `machine-anchors.json` 保存物理身份(machine-id);本仓库 id 命名与之对齐。
- 密钥红线沿用:凭据只在钥匙串/本机私有文件,不进任何仓库。
