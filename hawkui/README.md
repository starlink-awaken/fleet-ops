# HawkUI-Fleet — 个人多机运维面板

🦅 fleet-ops 的可视化管理面板:26 台机器实时状态、历史趋势、Tailscale 拓扑、告警阈值、(可选)远程命令执行。

- **后端**: Python 3.11+ / aiohttp,uv 管理依赖(`server.py`,~470 行)
- **前端**: Vue3 + ECharts 单页应用,零构建,vendor 本地化(`web/`)
- **数据**: 只读 `~/.local/state/fleet-ops/`(state.json / history.jsonl / alerts.json)+ `tailscale status`,自身状态只写本目录 `config.json`

## Fleet Ops 工作台角色

HawkUI 是 Fleet Ops 工作台入口，组织舰队状态、主机详情、运维指标与工具导航。它只聚合既有只读状态，不是清单、配置或运维手册的替代事实源。Prometheus、Grafana、Alertmanager、Loki 仍按各自专业用途使用；World Observatory / Genesis Gap 是独立项目治理观察者，不提供舰队实时健康。入口目录的端点响应只表示端点收到响应，不等同于应用健康；未知/过期显示为未知，而不是健康或零。

### 服务观测覆盖

服务健康的 `FRESH` 仅说明样本时间有效，不证明所有登记探针已观测。现有采集器从库存 SSOT 派生 `lifecycle: {active: [...], retired: [...]}`，随同一观测快照写入。HawkUI 接收端仅投影其合法、唯一、互斥的端点 ID 集合及观察结果的覆盖计数；不新增库存或重采集，也不凭服务样本倒推应有范围。API `coverage` 分开表达：

- `COMPLETE`：所有声明 active ID 都有样本，且无额外 ID；检查本身仍可能失败。
- `PARTIAL`：缺少 active 样本，未测不等于离线；`INVALID`：生命周期畸形、重复或存在未声明/已退役端点的样本。
- `UNKNOWN`：旧版上游未传 lifecycle；保留合法已观测样本，但不显示绿色通过，不把缺失分母猜成零。

`expected_active`、`observed_unique`、`missing_count`、`unexpected_count` 与 `retired_count` 是覆盖而非运行指标；未知分母使用 null。全部退役且覆盖完整为中性状态；降级访问路径仍不显示绿色通过。`provenance=inventory_lifecycle` 仅表示收到结构合法的、生产者声明的库存派生生命周期，不是额外的运行时库存版本验证。未传 lifecycle 的历史摘要保持兼容但覆盖未知，不能用已有样本替代其声明。该投影没有改变采集器、运行配置、主机或告警动作。

**客户端过期**：`/api/service-health` 的 FRESH 响应带 `observed_at` 与 `ttl_seconds`（当前 660s）。页面每 1s 用 `observed_at + ttl_seconds` 在本地把样本降级为 `STALE`（丢弃 endpoints），不等下一次 30s 轮询才覆盖 —— 过期样本不继续以「当前通过」呈现。

## 快速启动

```bash
cd ~/Project/fleet-ops/hawkui
uv sync          # 首次: 安装 aiohttp
uv run server.py # → http://localhost:3000
```

开机自启(可选,默认不加载):

```bash
# 模板化路径（Track-A MEDIUM 整改：原 plist 硬编码 checkout 路径，换工作树/机器即失效）
sed -e "s|{{REPO}}|$HOME/Project/fleet-ops|g" \
    -e "s|{{HOME}}|$HOME|g" \
    launchd/com.local.hawkui-fleet.plist.tmpl > ~/Library/LaunchAgents/com.local.hawkui-fleet.plist
launchctl load ~/Library/LaunchAgents/com.local.hawkui-fleet.plist
```

> ⚠️ 无人值守机器请改用 cron 方案（见仓库根 `docs/OPS-HUB-RUNBOOK.md`）：
> macOS LaunchAgent 仅在该用户有 GUI 登录会话时运行，登录窗口状态下会静默停止。

## 页面

| Tab | 功能 |
|---|---|
| **总览** | 顶栏**大读数**(可达/待处理,等宽字;快照未知或过期时显示「未知」而非 0) + **机队心跳横梁**(每机一格、zone 图例、加载逐格点亮;快照未知/过期时换成中性斜纹并标「状态未知」，不再用 last-known 状态色冒充当前健康) → 摘要卡(可达环形读数 + 故障/越阈值/新鲜度/T0;未知态一律「—」) → **需要关注**(严重度排序,默认铺最严重 6 台) → 舰队 24h 趋势(拖选缩放) → 观测链路带 → 机器墙(**三柱微图**: 高度=占用、色=状态、虚线=阈值;按站点/层级分组) → 点击卡片 → 单机详情(9 项 KPI 大读数+mini 条 + 4 张历史图 + 区间切换 + ←/→ 换机) |
| **观察** | 三域(算力/存储/网络) × 状态分组(异常/关注/未采集/正常)。**指标按告警置顶排序**(crit→warn→…),crit/warn 指标自成色块+数字放大;**正常组收瓦片**(名签三行扫完,指标只属于出事的机器);卡内短名层+title 全名悬浮;容量预测卡。底层采集快照读取失败/过期或域投影超过 `stale_after_s` 时显示降级横幅，摘要计数变「—」而不是把历史投影当当前结论。|
| **拓扑** | 双视图:**站点泳道**(每机一格,节点条"正常维度色/越线状态色"双层语义)或**连通图**;上方**现场网络设施层**(网段摘要 + ARP/路由/管理口四路交叉的设备表,无响应行降噪);中继分布比例条;点击节点 → inspector |
| **运维中枢** | 聚合 Prometheus / 规则 / 服务探测 / 产品入口目录。provider 失败局部降级为 UNKNOWN,不拖垮整个聚合;firing 明细仅在校验通过(state=KNOWN)时展示,任何组/行畸形整批丢弃;**产品入口目录在观测过期时保留导航链接并逐项标注「观测过期」,目录未知/配置错误时不展示未验证入口**;读取失败时显示最近一次成功读数时点并明确「不可作为当前状态」。 |
| **管理** | 三段式:① 危险操作(远程命令执行,独立红标 + 三层授权状态条)② 告警处置(严重度分组,次数徽章分级 ×N/×NN/×100+;快照未知时「待处置数未知」而非 0)③ 告警阈值配置(色点语义,写回 hub;命中数未知时显示「命中数未知」而非空白) |

### 设计语言(2026-12-10 重设计)

**亮色主题**:雾蓝白底 `#eef2f7`(非纯白——纯白让状态色失去参照),状态色加深一档保 ≥4.5:1 对比,柔影。**读数层**:全部数字等宽 tabular-nums(SF Mono),跳动不抖、自带仪表感;KPI/大读数 19-21px。**布局铁律**:正常是背景,异常是前景——在线卡边框降淡、观察正常组瓦片化、零值哨兵降淡;告警指标置顶+块化。资源由 server 发 `Cache-Control: no-cache`,改版秒生效。

### 窄屏

≤420px 时 tab 行与外链自动换行，管理页网格允许收缩到零最小宽度，表单标签和控件逐行排列，避免远程执行表单把页面撑出横向滚动。已用本机 Chrome / Playwright 在 320、375、420、768、1280px 五种视口逐 tab 验证：无页面横向溢出、无表单行内溢出、无浏览器脚本异常；产品入口过期目录在 320px 下同时显示过期说明与全部导航链接。

### 键盘

`/` 聚焦搜索 · `1`-`5` 切 tab(切换后焦点移到对应 tab 按钮,屏幕阅读器有播报) · tablist 上 `←`/`→`/`Home`/`End` 平移焦点(外链已移出 tablist) · 模态内 `←`/`→` 上一台/下一台(模态打开时不再兼任 tab 导航) · `Esc` 关模态/抽屉(输入框内打字时只放行 Esc)。图表**拖框放大**细看异常时段(不劫持滚轮)。 主 tab 与观察域 tab 都遵循 tablist 键盘规则(`←`/`→`/`Home`/`End` 移动并聚焦);主机卡与需要关注的行是 `role="button"` 且可 `Enter`/`Space` 打开详情。详情模态打开时焦点移到「关闭」按钮、`Tab`/`Shift+Tab` 在对话框内循环、关闭后焦点归还触发元素。心跳横梁容器为 `role="group"`(内部每格是可点击按钮),不再用 `role="img"` 包住交互元素。

### 深链

`?tab=overview|topology|domains|admin` · `?host=<稳定ID>`(直接打开单机详情)· `?range=6|24|48`(历史区间)· `?focus=attention`(仅看异常)· `?group=zone|tier` · `?dom=compute|storage|network`(观察域) · `?obs=1`(直接开观测抽屉)。切页/开机器会回写 query,刷新后位置不丢。

### 颜色语义

**状态色**(ok/warn/crit/idle)只表达状态;**维度色**(站点/图表系列)只表达分组;**指标条按阈值状态着色**并画出配置阈值刻度线。越线判定复用服务端 `custom_alerts`(含 `for_minutes` 持续语义)与主机 `breaches`,前端不二次推断。

自定义阈值告警触发时,总览页「需要关注」区会列出对应主机。

### 故障分层

服务端按**告警引擎同一口径**(`config/thresholds.toml [reach].confirm`,当前 2)把每台机器归入一层,快照字段 `fault_layer`,前端只消费不二次推断:

| 层 | 判据 | 呈现 |
|---|---|---|
| `fault` | 连续失败达 `confirm`,或指标越线(crit/warn) | 红色/琥珀实线卡片,进「需要关注」,计入「持续故障」 |
| `transient` | 本轮失败但连续轮数未达 `confirm` | 弱化琥珀虚线卡片 + 「瞬时抖动」徽章,**不进关注区**,单列「抖动」筛选档 |
| `expected` | 清单显式 `expected_offline = true`(长期关机/端口未开放) | 灰色虚线卡片 + 「预期离线」徽章,不计入故障 |
| `not_collected` | 清单未声明 SSH 入口(`ssh_alias`/`ssh_user` 皆无) | 灰色点线卡片 + 「按清单不采集」徽章,并入「未采集」档 |
| `ok` | 其余 | 正常呈现 |

「未声明 SSH 入口」的判据与 `tools/inventory_gen.py` 生成 `ssh_config.fleet` 的准入判据一致 —— 清单没给入口的机器按契约就不该被 SSH 采集;采集器若仍去连它,那是采集侧偏差,不是机器故障。

### 可达与健康是两个口径

顶栏与摘要卡的「可达」= 采到样本（`up`/`warn`/`crit`/`relay_unreachable`）;「健康（无越线）」= `status === "up"`。指标越线的主机**仍是可达**（采样成功，只是读数越线），不能算成不可达；采集失败类状态（`down`/`timeout`/`noaccess`）才是不可达。摘要卡同时给出「无越线 N · 越线 M」，故障卡子行（瞬时抖动/预期离线/按清单不采集）与「越阈值」卡在快照未知时隐藏、正常时呈现。

主机状态里的 `up` 文案是「正常」（= 无越线），不再是「在线」；「可达」只用来说样本成功（含指标越线）。拓扑页在快照读取失败、快照过期或本次拓扑读取失败时显示降级横幅，旧图仅作参考。服务健康样本与现场网络设施层（120s）都按 `observed_at + ttl_seconds` 在客户端即时过期；现场层过期时侧栏「现场网段/网关/已登记设施/待确认设备」显示「—」、设备状态显示「未知（观测已过期）」，不再把历史观测当当前网络。

### 告警处置区与陈旧记录

「告警处置」区读的是 hub 的 `alerts.json`(真源在 hub,本机副本会被 rsync 覆盖),按 `severity` 分「严重 / 警告」两组,清单声明预期离线或未声明 SSH 入口的主机,其告警归入「不作为故障」组(仍可见、仍可静音/标记已处理,不占严重/警告位)。

**注意**:`drift_check.py` 的自动恢复靠 `drift.json` 里**上一轮 findings 集合**做差集来 resolve 陈旧告警。若有人**不带 `--notify` 手工跑过一次** `drift_check`,`drift.json` 会被覆盖成当轮结果,自动恢复路径随之失效 —— 表现为「检查已清零,面板仍在报」,需在 hub 上显式恢复:

```bash
uv run --script tools/notify.py resolve --host fleet --check drift-<kind>-<key>
```

2026-12-03 清单基线收敛后据此恢复了 19 条陈旧记录,面板「警告」由 23 条降到 5 条。

## 实时性

后端 watcher 每 1s 检查 `state.json` mtime,变化即通过 WebSocket 广播全量快照(实测 touch→推送 **0.58s**,满足 <2s 验收);另有 5s 周期强制重查兜底 mtime 抖动。广播按内容签名去重(剥离随 `now` 变化的派生时龄字段),同底层数据不会每 5s 重复推送全量快照;快照读取失败时保留 last-good 并持续重试。WS 断线自动重连(2s 间隔);历史趋势来自 `history.jsonl`(采集器每 5min 追加)。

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
      "ssh_alias": "mini",
      "fails": 0,                       // 连续失败轮数(采集器写入,达标才叫故障)
      "fault_layer": "ok",             // ok / fault / transient / expected / not_collected
      "expected_offline": false,       // 清单显式声明预期离线
      "ssh_provisioned": true          // 清单是否声明了 SSH 入口
    }, ...
  },
  "fleet_alerts": { "host/check": { ... alerts.json 原样 ... } },
  "custom_alerts": [ {"host": "...", "metric": "...", "value": 85, "op": ">", "threshold": 80,
                      "for_minutes": 5, "severity": "warn", "ts": ...} ],
  "thresholds": [ ... 当前阈值配置 ... ],
  "reach_confirm": 2                 // 判定持续故障所需的连续失败轮数(取自 fleet-ops config/thresholds.toml)
}
```

### `GET /api/fleet/trend?hours=<1..48>`
全舰队历史聚合(只读,复用 `read_history()`;60s 服务端内存缓存)。
```jsonc
{
  "type": "fleet_trend", "hours": 24, "sample_count": 148,
  "ts": [1796240611, ...],
  "sampled": [32, 31, ...],                       // 每个采样时刻有样本的台数
  "cpu_used_pct": { "p50": [...], "p95": [...], "max": [...] },
  "mem_used_pct": { "p50": [...], "p95": [...], "max": [...] },
  "load_per_core": { "p50": [...], "p95": [...], "max": [...] },
  "net_rx_kbps":   { "p50": [...], "p95": [...], "max": [...] },
  "worst": { "cpu_used_pct": {"id": "bd-bj", "value": 84.9, "ts": 1796278567}, ... },
  "unavailable_metrics": ["disk_used_pct", "net_tx_kbps"]   // history.jsonl 确实没有这两项
}
```
> `history.jsonl` 的字段集由 `config/metrics.toml` 各段 `history = true` 驱动(加趋势指标不改代码)。
> 2026-12-10 起:CPU/内存/磁盘/负载/Swap/温度/↓↓都在采集——**Swap/温度/上传从该日下轮起积累**(老样本无此字段);
> 端点仍用 `unavailable_metrics` 显式声明缺项,前端不画空曲线。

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
  "tailnet_state": "ok", "reason": "",
  "nodes": [ {"id": "control-01", "zone": "home", "tier": "T0", "role": "hub",
              "status": "up", "on_tailnet": true, "online": true,
              "peer_rx": 12345, "peer_tx": 6789} ... ],
  "links": [ {"source": "control-01", "target": "studio-01", "relay": "direct"} ... ] }
```
`tailscale` 不可用(命令缺失/超时/输出不含自机信息)时:`tailnet_state="unavailable"`、
`reason` 给出原因、`tailnet_peers=null`(**读不到 ≠ 没有**,不折成 0 peer),
`hub` 回退到约定的 `control-01`。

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
