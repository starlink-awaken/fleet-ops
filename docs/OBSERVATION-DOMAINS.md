# 观察体系：算力 / 存储 / 网络 三域（设计）

> 2026-12-04 设计定稿。事实源：`inventory/hosts.toml`（清单）、`config/thresholds.toml`（阈值）、
> `config/metrics.toml`（指标注册）、运行态实测（标注时间戳）。
> 本文管"观察面怎么做"；采集监控面见 [ARCHITECTURE.md](ARCHITECTURE.md)，网络面见
> [NETWORK-ARCHITECTURE.md](NETWORK-ARCHITECTURE.md)，排查见 [RUNBOOK-troubleshooting.md](RUNBOOK-troubleshooting.md)。
>
> **用户已裁决（2026-12-04）**：① 新增独立「观察」页签，内含三域分区；
> ② 授权在单位 4 台 Mac 采集 CPU 温度/风扇；③ 本轮含容量预测。

---

## 1. 目标与边界

**目标**：把散落在采集器、清单、服务健康里的信号，收敛成**一个可横向比较的观察面**——
每个对象（机器/卷/网段/设施）都回答同一组问题：**现在什么状态？凭什么这么判？什么时候的数据？**

**边界（不做）**：
- 不新增事实源。阈值只来自 `config/thresholds.toml`，清单只来自 `inventory/hosts.toml`，
  观察层是**只读投影**，不是第二本账。
- 面板**永不写**状态（`state.json` / `history.jsonl` / `alerts.json`）。
- 不做"看起来智能"的推断。没采到就写"未采集"，不写"正常"。
- 容量预测只做**触顶时间**（线性外推），不做调度/编排决策。

## 2. 现状盘点（2026-12-04 实测，非推测）

| 域 | 已有信号 | 缺口 |
|---|---|---|
| 算力 | `cpu_used_pct` / `load_per_core` / `mem_used_pct` / `swap_used_pct` / `probe_ms`；`temp_c` **13/35 台有值** | **风扇从未采集**；macOS 全部无温度；推理面（oMLX）只有端点登记、无活体指标 |
| 存储 | 主机根盘 `disk_used_pct`；`[[volume]]` 台账有 role/uuid/mount/state/purpose/deps | 卷**无活体用量**、无挂载一致性核验；`disk_used_pct` 未入历史（`history=false`）⇒ 无序列可预测 |
| 网络 | 网段/网关/设施/待确认交叉核对（2026-12-04）；每机吞吐 `net_rx_kbps`/`net_tx_kbps`；出口路径 `egress_via`；DERP/DNS/内网哨兵 | 缺**域级汇总与统一判定语义**；设施层只在拓扑页 |

温度来源与覆盖（实测）：`sensors -u` 的 `temp*_input` 取中位数（避开 TC0G=99/103 这类 Tjmax
阈值类读数）。有值机器：`285h-01/02/03`、`bot-01..08`、`compute-i9-01`、`infra-ops-01`、
`infra-net-01`（13 台）。`um870`(exec-host-01) 当前**无 `sensors`**（实测 `command -v sensors` 无输出）。

## 3. 架构

```
采集层  hub collect(5min) ──┬── 基础指标：collect.py PROBE（冻结，不动）
                            └── 扩展指标：probes.d/*.sh 片段（随 PROBE 经 stdin 推远端，零部署）
                                     ↓
                          state.json（当前值） / history.jsonl（趋势序列）
                                     ↓
归一层  hawkui/domains.py（新模块，只读投影）
       算力域 / 存储域 / 网络域 ⇒ 对象 × 指标 × 阈值判定 × 证据 × 数据新鲜度
                                     ↓
呈现层  面板新增「观察」页签：舰队汇总条 → 域内对象卡 → 详情抽屉（指标/阈值/趋势/证据/新鲜度）
```

**采集扩展走 `probes.d` 是既有制度**（`config/metrics.toml` 头部明文："新指标一律走片段，不改存量
（采集核心已双平台验证，保持冻结）"）。因此加风扇/卷用量**不需要改 `collect.py`**——这同时避开了
与另一会话在制品的重叠。

**SSOT 边界**：阈值数值只在 `thresholds.toml`；指标名/类型/是否进历史只在 `metrics.toml`；
机器/端点/卷/设施登记只在 `hosts.toml`。归一层不得自己发明阈值或对象。

## 4. 三域定义

### 4.1 算力域
- **对象**：机器（按站点/角色分组）。
- **指标**：CPU%、负载/核、内存%、Swap%、核数、温度、风扇转速、探测时延（可达性）。
- **判定**：最差项优先（阈值命中即降级）+ 可达性状态；`temp_c` warn 75 / crit 85（既有阈值）。
- **证据**：原始样本时间戳 + 采集来源（collector/transport）+ 是否历史补齐。

### 4.2 存储域
- **对象**：① 外置卷（`[[volume]]` 台账驱动，按 role 分组）；② 主机根盘。
- **指标**：卷已用%、挂载状态（台账 vs 现场）、容量、备份新鲜度、依赖面数量。
- **判定**：容量阈值（`disk_used_pct` 80/90 既有）+ 挂载一致性 + 备份新鲜度。
- **注意**：台账里 `studio-01-weights`/`infer-01-store` 等标注 `not-mounted` ⇒ 现场没挂载是**已知状态**，
  不是故障；观测层必须区分"未挂载（台账已声明）"与"应挂未挂"。

### 4.3 网络域
- **对象**：网段（en0/en1/…）、网络设施（`[[facility]]`）、出口链路。
- **指标**：邻居数、已登记/待确认数、设施在线/现场未见、网段吞吐、出口路径（`egress_via` vs
  `primary_gw`）、DNS/DERP/内网哨兵。
- **判定**：设施离线、待确认设备堆积、出口跑在备路、哨兵失败。

## 5. 硬件遥测的可行性（实测结论，非推测）

| 平台 | 温度 | 风扇 | 取法 |
|---|---|---|---|
| Linux（13 台有 sensors） | ✅ 已有 | ✅ `sensors -u` 的 `fan*_input` | `probes.d/hw_sensors.sh` |
| macOS（Apple Silicon, macOS 27.0/27.2） | ❌ **无接口** | ❌ **无接口** | 只剩"热压力级别"，见下 |

**macOS 实测证据（2026-12-04，含 root 身份复测）**：
1. `ioreg` 无 CPU/风扇温度键（只有 `AppleEmbeddedNVMeTemperatureSensor` 对象，无值）。
2. `pmset -g therm` 报 `0xe00002bc`（无 thermal/performance warning level）。
3. `brew` 无 `iStats`/`smc` 包（`istat-menus` 是 Bjango 的菜单栏应用；`istat-server` 仅 Intel，
   需 Rosetta，且 Rosetta 卸载困难 ⇒ 不装）。
4. **SMC 直读**（自研 ctypes reader）：`IOServiceOpen("AppleSMC")` 成功，但
   `IOConnectCallStructMethod` 返回 `0xE00002C2 (kIOReturnNotPrivileged)` ——
   ⚠ **2026-12-04 补测：root 身份同样被拒** ⇒ 不再是"需要 root"，是"Apple Silicon 上
   第三方进程根本读不到 SMC"。
5. **`powermetrics` 在 macOS 26+ 移除了 `sensors`/`smc` 采样器**：
   `--sensors` → `unrecognized option`；`-s sensors` → `unrecognized sampler`；
   root 身份跑 `-s all` 只有功率/频率/驻留，**没有温度、没有风扇转速**。

⇒ **结论（与原计划不同，以实测为准）**：macOS 上 **CPU 温度与风扇转速无接口可取**，
不是"授权一下就能取到"。唯一还能取到的热信号是 `powermetrics` 的 **thermal 采样器
给出的热压力级别**（`Current pressure level: Nominal/Fair/Serious/Critical`）⇒
观测层新增 `therm_pressure` 指标（0=名义 / 1=尚可 / 2=严重 / 3=危急，与 Apple 的
`thermalState` 枚举同义），阈值 `[therm_pressure] warn=0.5 crit=1.5`（半级切点表达
"≥1 关注、≥2 异常"，保持全局"只判 >"的语义）。

### 5.1 macOS 的 root 授权（窄到参数级）

`powermetrics` 有 `-o|--output-file` ⇒ 宽规则 `NOPASSWD: /usr/bin/powermetrics`
等价于"该用户可让 root 写任意文件"。因此规则**写死三种固定调用**，与
`probes.d/hw_sensors.sh` 的实际调用一一对应：

```
<user> ALL=(root) NOPASSWD: /usr/bin/powermetrics -s thermal -n 1 -i 1000
<user> ALL=(root) NOPASSWD: /usr/bin/powermetrics --sensors -n 1 -i 1000
<user> ALL=(root) NOPASSWD: /usr/bin/powermetrics -s sensors -n 1 -i 1000
```

安装器：`tools/enable-macos-powermetrics-sudo.sh`（幂等 · 落盘前 `visudo -cf` 校验 ·
旧规则备份到 `/var/backups/fleet-ops/` · 自带"白名单放行 / `-o` 仍需密码"两项自检 ·
`--verify` 只校验不改盘 · `--print` 干跑）。

```bash
# 在目标 Mac 上执行(需该机密码); --user 指定要授权的账号
sudo sh /tmp/enable-macos-powermetrics-sudo.sh --user xiamingxing
# 或三台一次(在本机跑, 会逐台提示密码)
for h in studio-lan unit-studio-lan unit-mac-04-lan; do
  ssh -F ~/Project/fleet-ops/generated/ssh_config.fleet -t "$h" \
    "sudo sh /tmp/enable-macos-powermetrics-sudo.sh --user xiamingxing"
done
# 复验(已授权的机器上, 不需要任何密码 —— 规则本身已免密)
sh /tmp/enable-macos-powermetrics-sudo.sh --user xiamingxing --verify
```

> **自检口径（2026-12-04 修正）**：旧版自检写的是 `sudo -u <user> -n powermetrics …`
> —— 那是把命令**降权成普通用户**跑，powermetrics 必然回 `must be invoked as the
> superuser` ⇒ **无论规则装没装都打印 OK**（假阳性）；而且以 root 运行时 `sudo -u`
> 本身不需要密码 ⇒「`-o` 仍需密码」那条同样恒真（16:41 那次它甚至真的以用户身份
> 建出了 `/tmp/hawkui-should-not-exist.txt`）。现在改成**以目标用户身份申请提权**
> （root 跑 ⇒ `sudo -u <user> sudo -n …` 先降权再申请；目标用户自己跑 ⇒ 直接
> `sudo -n …`），与探针的真实路径一致；证明不了就打印 `FAIL`/`UNKNOWN`，绝不打印 OK。

> **授权前后的差别**：没授权 ⇒ `sudo -n` 失败 ⇒ 探针整条不输出 ⇒ 面板显示"未采集"
> （**不是"温度正常"**）；授权后 ⇒ macOS 侧出 `therm_pressure`（热压力级别），
> `temp_c`/`fan_rpm` 在 macOS 上**仍然没有**（平台没有这个接口，不是没配好）。


## 6. 容量预测模型

**问题**："按增长率推算何时触顶" ⇒ 定义清楚，避免变成玄学。

- **预测对象**：① 主机根盘已用%；② 外置卷已用%；③ 主机负载/核（逼近 `load_per_core` warn=2.0）。
- **方法**：对最近 N 个样本做**最小二乘线性拟合**（值 ~ 时间），取"外推到达阈值线的天数"。
- **触顶线**：**取自 `thresholds.toml` 既有 warn 值**（不是新造的数）⇒ 预测口径与告警口径同源。
- **置信度闸门**：样本数 < 6 或时间跨度 < 6 小时 ⇒ **不预测**，显示"样本不足（n/6，跨度 xh）"。
  宁可不给数，也不给假数。
- **数据前提**：`disk_used_pct` 当前 `history=false` ⇒ 需在 `metrics.toml` 改 `history=true`
  （**只改历史开关，不改采集**），历史从改动后开始积累；卷用量是新增指标，一上线即进历史。
- **诚实边界**：这是**趋势外推**，不是承诺。遇到清理/迁移/换代会失真 ⇒ 面板须写明"外推"，
  并在样本出现拐点（斜率变号）时标注"趋势已转折"。

## 7. 数据新鲜度语义（本体系的第一性约束）

每个对象都必须带 `observed_at` 与 `age_seconds`：
- `age > 2 × 采样周期` ⇒ **数据过期**，对象状态标"数据过期"，**不参与阈值判定**（避免用旧数据报警或掩盖）。
- 未采集到某指标 ≠ 正常：指标显示"—"并注明"未采集"；只有明确采到值才判定。
- 快照时间必须为有效的非未来 epoch；时钟回拨、异常超大整数或无效时间不得替换 last-good。`/api/overview` 保留历史记录但返回 `data_state=UNKNOWN`/`stale=true`；普通已知过期样本仍为 `KNOWN` + `stale=true`。文件 mtime 不赋予观测新鲜度。
- 判据：采集周期 5min（`config/schedule.toml`），阈值用 2× = 10min。

`/api/overview` 的 `passive_coverage` 为既有观测快照的聚合契约；它不采集、不推送、不派发，也不替代现有机器清单。声明资产仅是分母，不是探测义务。未取得清单时分母为 unknown/null；旧快照、读取异常或无效时间不能作为当前零/成功。新一轮成功观测与仍新鲜的历史沿用样本分别计数，原始快照到期时间固定；覆盖不代表业务健康或执行授权。

## 8. 分阶段实施与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| **P1 硬件遥测** | `probes.d/hw_sensors.sh`（Linux 风扇/macOS powermetrics）+ `metrics.toml` 注册 `fan_rpm`/`fan_stopped` + `thresholds.toml` 风扇停转阈值 + 面板机器卡/抽屉显示温度与风扇 | 13 台 Linux 出现 `fan_rpm`；4 台 Mac 出现温度（需授权）或显式"未采集"；`fan_stopped=1` 能触发告警 |
| **P2 归一层 + 观察页签** | `hawkui/domains.py` + `/api/domains` + 「观察」页签三域分区 | 三域各有对象卡/汇总条；每对象带判定+证据+新鲜度；面板只读（state/history/alerts 指纹不变） |
| **P3 存储域** | `probes.d/vol_usage.sh` + 卷用量注册 + 挂载一致性 + 备份新鲜度接入 | 卷卡显示台账 vs 现场（已用%/挂载状态）；`not-mounted` 不误报故障 |
| **P4 容量预测** | `disk_used_pct` 进历史 + 线性拟合触顶时间 + 置信度闸门 + 面板预测卡 | 样本不足时显式说明；触顶线与 thresholds 同源；趋势转折有标注 |
| **P5 网络域归并** | 网络域对象/判定并入观察页签（拓扑页保留现场视图） | 网段卡与设施卡在观察页可见，出口备路/待确认堆积可判定 |

**每阶段必须留证**：改动前后跑全量 `python -m unittest discover` + node 合同测试 +
`inventory_gen --check` + 面板真机渲染截图 + 只读性实测（state/history/alerts 指纹逐字节不变）。

---

## 8.1 实施结果（2026-12-04 落地）

| 阶段 | 落地物 | 状态 |
|---|---|---|
| P1 | `probes.d/hw_sensors.sh`（Linux 风扇 / macOS powermetrics 需 root）、`metrics.toml` 注册 `fan_rpm` | ✅ 探针就位；**风扇数值靠面板直读先顶上**（采集器尚未带上，见 §8.2）；**4 台单位 Mac 的 root 授权已全部落地并复验**（§8.4） |
| P2 | `hawkui/domains.py`（三域投影）、`/api/domains`、「观察」页签 | ✅ 三域 35/41/10 个对象 |
| P3 | `probes.d/vol_usage.sh`、卷用量键注册、`capacity_managed` 台账开关、机器级"卷挂载一致性"对象 | ✅ 现场发现 unit-mac-04 的 2 TB 模型盘 **90% 已用**、MBP 的 8.3 MB 适配器卷按台账豁免容量判定 |
| P4 | `hawkui/forecast.py`（最小二乘外推 + 置信度闸门 + 趋势转折）、`disk_used_pct` 进历史 | ✅ 预测卡已渲染；**样本从零积累**（历史开关生效后才会有序列） |
| P5 | 网络域补"出口链路"与"对外哨兵"对象 | ✅ 发现 unit-studio-01 的 DNS 污染哨兵失败（`dns_poison_fail=1`） |

### 8.2 落地时的三个关键决定

1. **两个数据通道，不混淆**：采集器（连续序列）与面板直读（`hawkui/direct.py`，随探针片段
   原样送远端执行，采样口径同源）都能提供指标。**采集器优先，直读兜底**，每个指标带
   `source` 标注（面板上标「直读」小徽章）。直读在后台周期刷新（45s 一次，自带 180s 缓存），
   HTTP 请求只读缓存 ⇒ 打开「观察」页签不会被 SSH 拖住。
2. **「没采到」不是「现场没有」**：卷的挂载一致性只有在采到该机的卷清单时才判；
   没采到就记「未采集」，不拿没数据说成「现场未见」。台账声明 `not-mounted` 的卷是
   **已知状态**（记 none），不是故障。
3. **容量线按卷可豁免**：`inventory/hosts.toml` 的 `[[volume]]` 可写
   `capacity_managed = false`（默认 true）—— 8.3 MB 的 USB 显示适配器小卷
   （`infer-01-aux`）登记它只是为了"别把它当成大盘"，80% 已用没有容量含义。

### 8.3 落地时踩到的三个坑（写进制度）

- **探针片段里禁止 `exit`**：`probes.d/*.sh` 按字母序拼进同一段远端 `sh`，
  `exit` 会吞掉后面的片段（derp_tcp.sh / dns_poison.sh 早已踩过并写在注释里）。
  本轮 `hw_sensors.sh` 的 macOS 分支差点重蹈覆辙（powermetrics 拿不到就 `exit 0`）
  ⇒ 已改成条件块，并在 `probes.d/_template.sh` 写进模板。
- **`disk_used_pct` 进历史后**，服务端 `FLEET_TREND_UNAVAILABLE` 的声明要同步改
  （"历史不含磁盘"这句话会变成假话）—— 声明与事实必须一起动。
- **别用 `sudo -u` 降权去"验证"提权**：它把命令降成普通用户跑，被测程序（powermetrics）
  因"必须 root"而失败 ⇒ 自检把这个失败当成"规则已放行" ⇒ 假阳性；更糟的是带 `-o`
  的那次会以用户身份真的建出文件。**验证提权必须以目标用户身份申请**
  （root 跑 ⇒ `sudo -u <user> sudo -n …` 先降权再申请；用户自己跑 ⇒ `sudo -n …`）。
  另一个方向的口径陷阱：**在 `launchctl bsexec 0` 上下文里没有 OpenDirectory**
  （`sudo: unknown user`）⇒ 那类上下文里做不了提权校验，脚本必须如实报 `UNKNOWN`。
- **请求路径不得现采慢数据**：网络层采集一次要 20~25s（4 次 SSH 到中枢 + 一次已知网段
  的批量 ping），而预热循环 45s 一次 < 缓存 TTL 120s ⇒ 循环里的调用常常直接命中缓存
  **不刷新** ⇒ 缓存实际每 ~135s 才更新一次，且更新窗口内的请求会各自去采一遍 ⇒
  `/api/domains` 实测偶发 **25.2s**（稳态 0.02~0.05s）。⇒ 请求路径改成**只读缓存**
  （`network.cached_layer()`），采集一律交给后台预热循环；实测修复后
  `/api/domains` 连测 6 次 0.020~0.037s、`/api/network` 0.001s。

### 8.4 macOS root 授权状态（2026-12-04 17:0x 收口：4/4 已装且已复验）

| Mac | 清单 id | macOS | 规则 | 复验（以目标用户身份申请免密提权） | 热信号 |
|---|---|---|---|---|---|
| 单位 01 | `studio-01` | 27.0.1 | ✅ 16:41 用户本机安装 | ✅ 免密提权跑通 → `Current pressure level: Nominal`；`-o` 仍要密码 | `therm_pressure=0`（名义 · src=panel-direct） |
| 单位 02 | `unit-studio-01` | 27.2 | ✅ 16:41 用户本机安装 | ✅ 同上（退出码 0） | `therm_pressure=0`（名义 · src=panel-direct） |
| 单位 03（中枢） | `unit-mac-03` | 27.0 | ✅ 16:27 经既有免密通道安装 | ✅ 同上（退出码 0） | `therm_pressure=0`（名义 · src=panel-direct） |
| 单位 04 | `unit-mac-04` | 27.2.1 | ✅ 16:41 用户本机安装 | ✅ 同上（退出码 0） | `therm_pressure=0`（名义 · src=panel-direct） |

复验命令（**不需要密码**，规则本身已免密；4 台退出码均为 0）：

```bash
ssh -F generated/ssh_config.fleet <host> \
  'sh /tmp/enable-macos-powermetrics-sudo.sh --user xiamingxing --verify'
```

规则内容（root 读 `/etc/sudoers.d/hawkui-powermetrics`，0440 root:wheel，236 字节 ×3 条）
在 `unit-mac-03` 上实测核对过，与安装器生成的字节一致。

**"温度"这件事的实话**：macOS 27 上 `temp_c`（CPU 温度）与 `fan_rpm`（风扇转速）
**永远没有** —— 平台没有这个接口（§5 的实测结论），面板上这两项对这 4 台是
「未采集」而不是「0」。授权后**真正生效的热信号是热压力级别 `therm_pressure`**
（名义/尚可/严重/危急），探针取的是 `powermetrics -s thermal` 的
`Current pressure level`。

> 三台机器**没有免密 sudo 通道**（`sudo -n` 对所有被测二进制都要密码），所以必须由
> 本机密码授权一次 —— 面板/中枢都无法代替（中枢 `unit-mac-03` 有既有的免密 launchctl
> 通道，已用于装自己的规则，但那不构成对其它机器的授权）。

### 8.5 还没做完的（依赖上游）

- **采集器侧的卷用量与风扇**：`probes.d/vol_usage.sh` 与 `hw_sensors.sh` 要等采集中枢
  （unit-mac-03）的 checkout 更新到含这两个片段的版本才会随 PROBE 下发；在此之前
  这些数值靠面板直读顶着。
- **容量预测的样本**：`disk_used_pct` 自 2026-12-04 起进历史，攒够 ≥6 个样本且跨度
  ≥6h 才会给触顶时间；在那之前面板显示「样本不足（n/6）」。
- **macOS 的 CPU 温度/风扇**：不是"待授权"，而是**平台无此接口**（§5 实测）——
  这 4 台 Mac 在面板上永远只有 `therm_pressure`，`temp_c`/`fan_rpm` 恒为「未采集」。


## 9. 明确不做（YAGNI）

- 不做调度/编排/自动扩容建议（跨仓 omlxc/work-agent，另立）。
- 不做 SSD 磨损/磁盘 SMART（需 smartctl 且多数机无 root；等有授权再做）。
- 不做"网络流量抓包/带宽画像"（只读网段计数与主机速率已够回答"谁在跑满"）。
- 不为 macOS 装 Rosetta / iStats Server（Intel-only 且难以卸载）。
- 不引入第二个"观测清单"：对象只能来自 `hosts.toml` 与现场发现层。

---

*2026-12-04 定稿。实施顺序 P1→P5，每阶段独立提交 + 验证留证。*

HawkUI 总览的被动采集覆盖卡只消费上述既有快照。`counts_valid_until_epoch` 是快照、当前计入的新鲜成功观测与尝试中最早失效的时间；浏览器本地时钟到期、断开连接、快照绑定或计数关系不一致时隐藏数字，而不是显示零。登记清单不等于应探测目标，当前成功计数不等于业务健康，也不会触发采集或派发。
