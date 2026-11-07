# HawkUI-Fleet — 个人多机运维面板

🦅 fleet-ops 的可视化管理面板:26 台机器实时状态、历史趋势、Tailscale 拓扑、告警阈值、(可选)远程命令执行。

- **后端**: Python 3.11+ / aiohttp,uv 管理依赖(`server.py`,~470 行)
- **前端**: Vue3 + ECharts 单页应用,零构建,vendor 本地化(`web/`)
- **数据**: 只读 `~/.local/state/fleet-ops/`(state.json / history.jsonl / alerts.json)+ `tailscale status`,自身状态只写本目录 `config.json`

## 快速启动

```bash
cd ~/Project/fleet-ops/hawkui
uv sync          # 首次: 安装 aiohttp
uv run server.py # → http://localhost:3000
```

开机自启(可选,默认不加载):

```bash
cp launchd/com.local.hawkui-fleet.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.local.hawkui-fleet.plist
```

## 页面

| Tab | 功能 |
|---|---|
| **总览** | 在线/离线/告警统计,Tier/Zone/状态/关键字筛选,机器卡片墙;点击卡片 → 单机详情(9 项实时 KPI + CPU/内存/负载/网络 4 张 24h 历史趋势图 + fleet 自带 breaches) |
| **拓扑** | Tailscale 网络拓扑力导向图:zone 着色、hub 居中、relay 虚线、未纳管 peer 灰色;60s 自动刷新 |
| **管理** | 远程命令执行(三层授权);**告警操作(静音1h/标记已处理, 转发 hub notify.py, 需 exec.enabled=true + Token)**;告警阈值 CRUD(保存即生效并实时广播) |

自定义阈值告警触发时,总览页顶部横幅高亮。

## 实时性

后端 watcher 每 1s 检查 `state.json` mtime,变化即通过 WebSocket 广播全量快照(实测 touch→推送 **0.58s**,满足 <2s 验收)。WS 断线自动重连(2s 间隔);历史趋势来自 `history.jsonl`(采集器每 5min 追加)。

## 配置(`config.json`,首次启动自动生成)

```jsonc
{
  "port": 3000,
  "exec": {
    "enabled": false,          // 远程执行总开关(默认关)
    "token": "<随机生成>",      // 授权 token,管理页执行时填入
    "allow_patterns": [ ... ], // 命令白名单(fnmatch glob)
    "timeout_s": 30
  },
  "thresholds": [              // 自定义告警阈值(可面板内编辑)
    {"metric": "cpu_used_pct", "op": ">", "value": 80, "for_minutes": 5, "severity": "warn"},
    ...
  ]
}
```

### 远程命令执行的三层授权

1. **总开关** `exec.enabled` 必须为 `true`(默认关闭)
2. **Token**: 请求头 `X-Hawk-Token` 须与 config 值严格匹配(`secrets.compare_digest`)
3. **命令白名单**: fnmatch 匹配 `allow_patterns`;同时硬性拒绝 `;` `&&` `|` 反引号 `$(`(防链式/管道/注入)

另外:目标主机必须来自 fleet 实时名单且能解析 ssh 别名(inventory `ssh_alias` 优先,本机 `~/.ssh/config` 可解析的 `aliases` 回退);SSH 用 `BatchMode + ConnectTimeout=8` 免交互执行,超时 30s。

已验证的拦截矩阵(2026-11-04 实测):错误 token → 403;白名单外(`rm -rf /`)→ 403;链式注入(`uptime; rm -rf /`)→ 400;未知主机 → 400;合法路径(`uptime`@control-01 / tencent-sv)→ exit 0 真实输出。

## API 文档

Base URL: `http://localhost:3000` — 全部 JSON;WS 与 HTTP 并存。

### `GET /api/overview`
全量快照(与 WS 初始推送同构)。
```jsonc
{
  "type": "snapshot", "ts": 1793797665, "collector": "control-01",
  "age_s": 401.3, "stale": false,
  "hosts": {
    "control-01": {
      "state": "up", "status": "up|down|warn|crit",   // status 为 HawkUI 归一化(含 breaches 推导)
      "tier": "T0", "zone": "home", "role": "hub", "os": "Darwin",
      "cpu_used_pct": 20.7, "mem_used_pct": 67.0, "disk_used_pct": 69.0,
      "load_per_core": 0.21, "swap_used_pct": 95.6, "cores": 12,
      "net_rx_kbps": 522, "net_tx_kbps": 479, "probe_ms": 10294,
      "breaches": {"disk": null, "mem": null, "load": null, "cpu": null, "swap": "crit"},
      "ssh_alias": "mini"
    }, ...
  },
  "fleet_alerts": { "host/check": { ... alerts.json 原样 ... } },
  "custom_alerts": [ {"host": "...", "metric": "...", "value": 85, "op": ">", "threshold": 80,
                      "for_minutes": 5, "severity": "warn", "ts": ...} ],
  "thresholds": [ ... 当前阈值配置 ... ]
}
```

### `GET /api/history?host=<id>&hours=<n>`
历史序列(上限 48h,来自 history.jsonl)。
```jsonc
{ "host": "infer-01", "hours": 12,
  "ts": [1793000000, ...], "cpu_used_pct": [10.5, ...], "mem_used_pct": [...],
  "load_per_core": [...], "net_rx_kbps": [...], "net_tx_kbps": [...] }
```

### `GET /api/topology`
Tailscale 拓扑(fleet inventory × tailscale peers 融合,60s 服务端缓存)。
```jsonc
{ "type": "topology", "hub": "control-01", "tailnet_peers": 9,
  "nodes": [ {"id": "control-01", "zone": "home", "tier": "T0", "role": "hub",
              "status": "up", "on_tailnet": true, "online": true,
              "peer_rx": 12345, "peer_tx": 6789} ... ],
  "links": [ {"source": "control-01", "target": "studio-01", "relay": "direct"} ... ] }
```

### `GET /api/alerts-config` / `PUT /api/alerts-config`
读/写阈值。PUT body: `{"thresholds": [...]}`;metric 限 `cpu_used_pct|mem_used_pct|disk_used_pct|load_per_core|swap_used_pct|net_rx_kbps|net_tx_kbps|probe_ms`,op 限 `>|<`。保存后立即重评估并 WS 广播。

### `POST /api/exec/preview`
body `{"command": "uptime"}` → `{"allowed": true, "patterns": [...], "enabled": false}`。不执行,仅供前端预检。

### `POST /api/exec`
body `{"host": "control-01", "command": "uptime"}`,头 `X-Hawk-Token: <token>`。
```jsonc
// 200
{ "host": "control-01", "command": "uptime", "exit": 0, "output": "21:45  up 17 days...", "ts": 1793800000 }
// 403 未启用 / token 无效 / 命令不在白名单 ; 400 非法字符 / 未知主机
{ "error": "..." }
```

### `WS /ws`
连接即推全量快照;之后 state.json 每次变化推送 `{"type":"snapshot",...}`;阈值告警集合变化推送 `{"type":"alerts",...}`。客户端发 `ping` 得 `pong`(心跳);服务端 30s 心跳探测。

## 目录

```
hawkui/
├── server.py                 # aiohttp 后端(API + WS + 告警引擎 + exec 授权)
├── pyproject.toml            # uv 依赖(仅 aiohttp)
├── config.json               # 运行配置(自动生成;token/白名单/阈值)
├── web/                      # 前端(零构建)
│   ├── index.html            # 单页骨架
│   ├── app.js                # Vue3 应用(WS 重连/图表/拓扑/管理)
│   ├── style.css
│   └── vendor/               # vue 3.5.13 + echarts 5.5.1(本地化,无 CDN 依赖)
└── launchd/                  # 开机自启 plist(默认不加载)
```

## 边界

- 对 fleet-ops 全部产物**只读**;绝不写 state.json/history.jsonl/alerts.json
- 面板自身不采集指标——数据永远以 fleet-ops 采集器为唯一事实源
- 织星驾驶舱导航集成:驾驶舱侧栏「工程」组新增 🦅 HawkUI-Fleet 外链(见 issue 交付说明)
