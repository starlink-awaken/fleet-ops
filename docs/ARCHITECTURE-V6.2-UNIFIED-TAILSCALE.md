# 全舰队体系化运维架构设计 V6.2（All-Tailscale 管理面统一版）

> **地位**：承接 [ARCHITECTURE-V6.md](ARCHITECTURE-V6.md)（一个数字大脑、逻辑中枢与物理机解耦、单一事实源）与 [NETWORK-ARCHITECTURE.md](NETWORK-ARCHITECTURE.md)，聚焦全舰队 **命名、管理、运维、运营** 四维体系化收敛与全员 Tailscale 统一管理落地。
> **基准时间**：2026-12-01

---

## 一、核心原则：四码合一，管理面 100% 走 Tailnet

1. **命名四码合一**：**`access_name` = `tailnet_name`（MagicDNS 首段） = OS `hostname` = 下游工具 node 名**（`omlx-smart-gateway`、`omlxc`、`HawkUI`、`SwiftBar`、`Cockpit`）。
   - 格式：`<site>-<kind>-NN`（`home | unit | mobile | cloud` × `mac | pc | phone | node | hv | ops | net | bot | vm | nas | vps | router | switch | ap | cpe | mifi` × `01..99`）。
   - `inventory/hosts.toml` 原有 `id` 保持永久不变，仅作为端点/卷台账外键及历史监控样本索引；所有旧称通过 `aliases` / `ssh_alias` 向后兼容。
2. **接入统一走 Tailscale**：
   - 全员（含 `unit-bot-01..08`、`unit-vm-01..02`、235H 双机、285H×3、UM870、i9、双 Studio）直接入 Tailnet，彻底淘汰 `via = "bot-01"` 单点跳板与旧 `lab-gw-01` 方案（仅在 SSOT 过渡期保留 `lab-gw-01` proposed 占位直到既有单测与治理合同正式退役）。
   - 所有跨机管理 SSH、oMLX、Splash、PVE、CoreDNS、私有 HTTPS 与备份流量的主入口一律绑定 Tailnet IP / MagicDNS，彻底免疫实验网 DHCP 地址漂移；LAN 地址（飞鱼星 `192.168.77.0/24`）仅作为底层出网与离线急救退路。
3. **单一事实源（SSOT）零手写分叉**：
   - `inventory/hosts.toml` 是唯一主机/端点/卷清单；`ssh_config.fleet`、`ansible_inventory.ini`、`nodes.json`、`ports.json`、`omlxc_backends.toml`、`iterm2-fleet.json` 全部由 `tools/inventory_gen.py`（`make gen`）派生。
   - 下游推理智能网关（`omlx-smart-gateway`）与集群调度器（`omlxc`）直接消费统一标准名与 Tailnet 地址，禁止再出现双套编号或硬编码明文令牌。

---

## 二、双 Studio 命名纠偏矩阵

| 资产身份 (`id`) | 唯一标准名 (`access_name`) | Tailnet IP | 历史错乱点 | 本轮纠偏目标 |
|---|---|---|---|---|
| `studio-01` | **`unit-mac-01`** | `100.74.244.58` | OS hostname `studio-01`；`smart-gateway` 反写为 `unit-studio-02`（`.115`）；`omlxc` 叫 `studio-m5-max-64g` 且显示“02”；`role = "infer"` | 全栈对齐 `unit-mac-01`，`role = "inference"`，`node_types = ["compute", "memory", "app"]`，`tier = "T1"`；登记 `:8001` Splash；OS `scutil` 对齐 `unit-mac-01` |
| `unit-studio-01` | **`unit-mac-02`** | `100.124.50.75` | `id` 与 OS 都叫 `01`；`smart-gateway` 反写为 `unit-studio-01`（`.112`）；`omlxc` 登记为“01”；`node_types` 缺失；LAN 实测漂移 `.203` | 全栈对齐 `unit-mac-02`，`role = "inference"`，`node_types = ["compute", "app"]`，`tier = "T1"`；OS `scutil` 对齐 `unit-mac-02`；Splash 迁往无头自启 |

> **235H 双机对称**：`infra-ops-01` 对应 `unit-ops-01`（`T0`, `["ops"]`）；`infra-net-01` 由旧 `unit-node-02` 规范化为 **`unit-net-01`**（`T0`, `["network"]`；2026-12-01 OS 主机名与 Tailscale MagicDNS 已完成切换为 `unit-net-01`，nginx `/healthz` 与私签证书暂沿用 `unit-node-02`，待后续单独迁移）。

---

## 三、38 节点全量分类 (`node_types`) 与 Tier / SLA 分级标准

### 3.1 分级 SLA 与告警路由

| Tier | 定位与恢复预期 | 告警策略 | 纳管节点 |
|---|---|---|---|
| **`T0`** | 核心中枢 / 运维网关 / DNS 与 HTTPS / 结构化数据主宿主 | 即时告警（ntfy / 外部看门狗），人工控制升级 | `home-mac-01` (`control-01`), `unit-ops-01` (`infra-ops-01`), `unit-net-01` (`infra-net-01`), `unit-hv-02` (`exec-host-01`) |
| **`T1`** | 主力推理 Studio / 单位 M4 Pro / NAS / PVE 计算宿主 / 移动工作站 | 即时告警（桌面 + 看板），高可用/无头自启 | `unit-mac-01` (`studio-01`), `unit-mac-02` (`unit-studio-01`), `unit-mac-03` (`unit-mac-03`), `unit-nas-01`, `unit-hv-01` (`285h-01`), `unit-hv-03` (`285h-03`), `unit-hv-04` (`285h-02`), `mobile-mac-01` (`infer-01`) |
| **`T2`** | 弹性 Bot 池 / VM Worker / 编译节点 / 可选客户端 / 云 VPS | 只进 HawkUI/SwiftBar 与每日巡检日报，不半夜吵人 | `unit-bot-01..08`, `unit-vm-01..02`, `unit-node-04` (`compute-i9-01`), `unit-node-05` (`lab-gw-01`), `home-mac-02`, `home-pc-01`, `home-nas-01`, `cloud-vps-01..09`, `cloud-node-01` |

> **纠偏说明**：纠正此前 `bot-06/07/08` 误标 `T0`、`unit-ops-01`/`unit-net-01` 误标 `T1` 的倒挂问题；补入 `unit-mac-03`（M4 Pro 24G）与 `unit-nas-01`（绿联 DH4300 Plus）归为 `T1`。

### 3.2 七维 `node_types` 全量归属（清零“待分类”）

| 域 | 标准访问名 (`access_name`) | `id` | `role` | `tier` | `node_types` |
|---|---|---|---|---|---|
| 家庭 | `home-mac-01` | `control-01` | `hub` | `T0` | `["ops", "compute", "storage"]` |
| 家庭 | `home-mac-02` | `embp2014` | `workstation` | `T2` | `["app"]` |
| 家庭 | `home-nas-01` | `nas` | `nas` | `T2` | `["storage"]` |
| 家庭 | `home-pc-01` | `y7000p` | `compute` | `T2` | `["compute"]` |
| 随身 | `mobile-mac-01` | `infer-01` | `workstation` | `T1` | `["compute", "ops", "app"]` |
| 单位 | `unit-mac-01` | `studio-01` | `inference` | `T1` | `["compute", "memory", "app"]` |
| 单位 | `unit-mac-02` | `unit-studio-01` | `inference` | `T1` | `["compute", "app"]` |
| 单位 | `unit-mac-03` | `unit-mac-03` | `compute` | `T1` | `["compute", "ops", "app"]` |
| 单位 | `unit-nas-01` | `unit-nas-01` | `nas` | `T1` | `["storage"]` |
| 单位 | `unit-ops-01` | `infra-ops-01` | `infra-ops` | `T0` | `["ops"]` |
| 单位 | `unit-net-01` | `infra-net-01` | `infra-net` | `T0` | `["network"]` |
| 单位 | `unit-hv-01` | `285h-01` | `hypervisor` | `T1` | `["compute", "app"]` |
| 单位 | `unit-hv-02` | `exec-host-01` | `hypervisor` | `T0` | `["compute", "storage"]` |
| 单位 | `unit-hv-03` | `285h-03` | `hypervisor` | `T1` | `["compute", "app"]` |
| 单位 | `unit-hv-04` | `285h-02` | `hypervisor` | `T1` | `["compute", "app"]` |
| 单位 | `unit-vm-01` | `vm-code-01` | `worker` | `T2` | `["bot", "app"]` |
| 单位 | `unit-vm-02` | `vm-browser-01` | `worker` | `T2` | `["bot", "app"]` |
| 单位 | `unit-bot-01..05` | `bot-01..05` | `worker` | `T2` | `["bot"]` |
| 单位 | `unit-bot-06..08` | `bot-06..08` | `backup` | `T2` | `["bot", "storage"]` |
| 单位 | `unit-node-04` | `compute-i9-01` | `compute` | `T2` | `["compute"]` |
| 单位 | `unit-node-05` | `lab-gw-01` | `lab-gw` | `T0` | `["network"]` |
| 云 | `cloud-vps-01,02,06,09` | `tencent-sv,hk-vm,bd-bj,tencent-light-01` | `vps` | `T2` | `["network", "ops"]` |
| 云 | `cloud-vps-03,04,05,08,10` | `tencent-sh,bj-aly,aly,bwg3,bwg4` | `vps` | `T2` | `["network"]` |

> `muse`(规划名 `cloud-node-01`)已于 2026-12-02 退役移出在册清单(见 ROADMAP 快照注); 本表在册 38 台。

---

## 四、操作系统与服务运维标准

### 4.1 Linux 统一基线（Debian / Ubuntu / PVE，由 `ansible/roles/base` 托管）
- **身份与入网**：`hostnamectl` 对齐 `<site>-<kind>-NN`，`/etc/hosts` `127.0.1.1` 双绑标准名与兼容名；安装官方 `tailscale` 包并 `systemctl enable --now tailscaled`。
- **SSH 密钥平面**：所有机器统一分发三方公钥（`mobile-mac-01` / `home-mac-01` / `unit-ops-01` 主公钥 `id_ed25519`）。
- **基础守护与安全**：
  - 时区统一 `Asia/Shanghai` + `chrony`；
  - `systemd-journald` 持久化并限制 `500M / 1month`；
  - `prometheus-node-exporter` 默认仅监听 `127.0.0.1:9100`（不暴露公网/LAN 裸端口）；
  - Bot/VM 开启 `unattended-upgrades`，T0 宿主（PVE）与企业源机器按 `group_vars` 禁用自动大版本升级；
  - 确认全员公钥登录稳定后开启 `base_ssh_harden=true`（禁用密码/交互认证）。

### 4.2 macOS 无头自启与零密钥边界（`unit-mac-01` / `unit-mac-02` / `home-mac-01`）
- **不依赖桌面登录**：关键服务（`tailscaled`、`oMLX :8000`、`Splash :8001`、`magpie :3425`、`rclone webdav :8090`）一律收编为 `/Library/LaunchDaemons/` 或独立无头守护，杜绝“重启停在锁屏即服务失联”。
- **消除死代理污染**：禁止在没有运行 `:7890` 代理的主机（如 `unit-mac-01`）向 daemon plist 或全局 `~/.zshenv` 注入 `HTTP(S)_PROXY=127.0.0.1:7890`。
- **凭据安全**：所有网关脚本（如 `omlx-smart-gateway.py`）仅从 macOS Keychain / 受限 env 读取令牌，严禁脚本或配置文件出现硬编码明文密钥。
- **外置卷识别**：严禁硬编码 `/Volumes/<Name>`，统一通过 `tools/volume_resolve.py` 按 UUID 解析。

---

## 五、全周期运营闭环

1. **分钟级健康与心跳**：`unit-ops-01`（单位域本地源站）+ `home-mac-01`（全局采集与 VPS 外部看门狗）联动 `tools/collect.py`、`tools/heartbeat.py`、`tools/service_health.py`、`tools/drift_check.py`。
2. **日级漂移与容量治理**：每日核对 `drift.json` 中的 `tailnet_names`（期望全部 `MATCH`）、`unregistered`、`generated` 同步态及 `expiry.toml`。
3. **周级滚动更新节奏**：每批先更新 `T2`（`unit-bot-*` / `unit-vm-*`），验证通过再人工窗口更新 `T1`/`T0`（PVE 宿主与双 Studio）。

---

## 六、2026-12-01 V6.2 落地实测进度

| 类别 | 当前状态 | 说明 |
|---|---|---|
| 在册资产总数 | **38 台** | 家庭 4 · 单位 23 · 移动 2 · 云 9 |
| 单位 Tailnet 节点 | **22 台已接入** | `unit-mac-01..04`、`unit-nas-01` (`100.78.228.91`)、`unit-bot-01..08`（全 8 台配 AC 掉电自启）、`unit-hv-01..04`、`unit-ops-01`、`unit-net-01`、`unit-node-04`、`unit-vm-01/02` |
| 控制面代理与无头自启 | 已全面落地 | `exec-host-01` 部署 `ts-controlplane-proxy`（支持控制面 SOCKS5 容灾 + 3 座自建 DERP 直连放行）；`unit-mac-01/02` oMLX/Splash 迁入 `/Library/LaunchDaemons/`，`unit-mac-02/03` 接入 `tailscaled` 代理 |
| 沙箱与跳板例外 | `unit-vm-01/02` | 沙箱 VM 保留 `--shields-up` 与 `ProxyJump unit-hv-02` + PVE `sandboxvms` 隔离（`unit-nas-01` 已完成 Docker TS 与 `UG_SSH_INPUT` 放行并解除跳板依赖） |
| 后续新增规划 | 1 台已落地 · 余 4 台待装机 | `unit-nas-01` 已上线 `100.78.228.91`；待装机推进 X99（`unit-hv-05`）、2× Mac mini 2011（`unit-bot-09/10`）、单位国产化电脑（本地独立非密办公 Agent），详见 [`PLAN-five-node-onboarding.md`](PLAN-five-node-onboarding.md) |
| 客户端与看板收敛 | 已对齐 | `collect.py` 注入来源/`timeout`、`fleet.1m.py` 含地址与物理寻机、`cluster.10s.py` 动态读取 `nodes.json`、`make sync-iterm2` 同步 |


---

## 七、Tailscale 服务暴露机制（2026-12-10 增量 · V6.3 候选）

> 本节补上 V6.2 未覆盖的一层：**服务如何从本机暴露到 tailnet**。
> 依据：`reports/运维中枢-L4成熟度评估-20261210.md` §6.10、`reports/运维中枢-L4差距分析与规划-20261210.md`。

### 7.1 三层模型

```
L3 注册表（唯一策略源）   config/tailscale-service-registry.toml
        │ 按本机 tailnet IPv4 匹配 address 派生
   ┌────┴────┐
   ▼         ▼
L2a serve   L2b forward
（tailscaled 内建）  （tailnet_forward.py 直绑 IPv4）
   └────┬────┘
        ▼
L1 应用绑定层（127.0.0.1 默认 / 直接绑 tailnet IP）
```

**原则**：

1. **注册表是唯一策略源**：新增服务只改注册表，不把端口散进脚本。
2. **`expose` 字段决定机制**：`serve` → L2a；`native` → L2b；`none` → 不暴露。
3. **应用不动**：转发层透明，应用继续绑 `127.0.0.1`，不因暴露需求改应用行为。
4. **可回切**：serve 上游修复后，把 `expose` 改回 `serve` 即可，转发器可停。

### 7.2 为什么需要 L2b（serve 在 macOS 的实测缺陷）

**C 级事实（可复现）**：`tailscaled 1.104.5` 在 macOS 上存在 **handler 创建与监听地址不一致**的竞态：

- 配置可见（`serve status` 正确），但 tailnet 请求稳定返回 **404**（handler 未注册）或 **502**（handler 注册但反代失败）。
- 用**纯 `python3 -m http.server`** 做对照（无认证/无 Host 校验/无业务逻辑）**同样 502** ⇒ 排除后端因素。
- 同一版本在 `unit-mac-03` 上正常 ⇒ 不是版本级 bug，是**该机环境下的时序竞态**。
- 日志可见 `listening on [IPv6]:端口` 与 IPv4 不一致；`force-netmap-update` / `clear-netmap-cache` 均无效。
- **serve 的 handler 只在 tailscaled 启动时从 state 加载**，运行时 POST 只写配置不注册 handler ⇒ 任何"改了配置不重启"的操作都看不到效果。

**因此**：依赖 serve 做唯一暴露机制，在 macOS 节点上不可靠。L2b 是**工程设计上的兜底**，不是临时 hack。

### 7.3 选择规则

| 节点类型 | 推荐机制 | 理由 |
|---|---|---|
| Linux（PVE / VPS / bot） | `serve` | 官方机制，实测稳定；无需额外进程 |
| macOS（单位机 / 随身机） | `native` + forwarder | serve 有竞态；forwarder 直绑 tailnet IPv4 实测可靠 |
| 内部/敏感（代理、VPN、备份） | `none` | 不进注册表暴露面 |

**判据不是"哪个更好"，是"哪个在该节点上可靠"。**

### 7.4 运维要点

- **新增 serve 服务必须重启 tailscaled 才生效**；`tools/serve_guard.py` 只保证配置存在且正确，**不保证 handler 生效**——这也是它评 **L3** 而非 L4 的原因。
- **转发器用用户级 LaunchAgent**（`com.local.tailnet-forward`），绑定 `100.x` 地址不需要 root；地址消失时自动退出、由 launchd 拉起。
- **反向代理 target 必须写 `127.0.0.1`**，不能写 `localhost`——macOS 会把 `localhost` 解析到 `::1`，而多数本地模型服务只监听 IPv4 ⇒ 502。
- **多机副本**：观察台读**本机** `REPO/config/tailscale-service-registry.toml`，改策略后必须同步到中枢机，否则面板与实际不一致且**不报错**。

### 7.5 已知未解（U 级）

- serve 该竞态是否为上游已知问题、是否在新版本修复 —— **未验证**，不假设"升级即可"。
- 回切到 serve 的条件：需先在目标机实测 serve 恢复正常，再改 `expose` 字段。
