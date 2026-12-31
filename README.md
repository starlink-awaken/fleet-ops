# fleet-ops

多机运维的单一项目仓库(私有):机器清单、配置基线、监控、告警、日志策略、SwiftBar 管理抓手、runbook 与决策记录。

覆盖家庭、单位实验网、移动设备和云节点；完整资产范围与状态以 `generated/INVENTORY.md` 为准。

## 一页看懂

| 想做什么 | 看哪里 / 跑什么 |
|---|---|
| **Agent 执行契约 / L4 运维权威** | **[`AGENTS.md`](AGENTS.md)**（本仓执行契约）与 **[`docs/OPS-HANDBOOK.md`](docs/OPS-HANDBOOK.md)**（L4 运维权威手册，属主具名采纳） |
| **OPS 资料总导航** | **[`docs/INDEX.md`](docs/INDEX.md)**（架构、Runbook、配置真源、工具速查全索引） |
| **现行 V6.2 架构规范** | **[`docs/ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md`](docs/ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md)**（四码合一 + All-Tailscale） |
| **看全部机器清单(可读版)** | **`generated/INVENTORY.md`**(由清单自动生成:统一访问名 + 稳定 ID + 域×状态汇总 + 每台备注) |
| **机柜无标签贴标与寻机** | **[`docs/PHYSICAL-LABELS.md`](docs/PHYSICAL-LABELS.md)** + `uv run --script tools/identify_node.py <节点>` |
| 加/改一台机器 | 改 `inventory/hosts.toml` → `make gen && make check && make test` → `make sync-iterm2` |
| 逐机验收网络加固与性能 | `uv run --script tools/maintenance_check.py`，见[逐机网络加固与性能验收](docs/RUNBOOK-machine-maintenance.md) |
| **Fleet Ops 工作台 / 看全局状态** | **[HawkUI](hawkui/README.md)**（`http://127.0.0.1:3000`）优先；菜单栏速览用 SwiftBar `fleet.1m.py`（`make install-swiftbar`） |
| 对账 Tailnet 漂移 | `make drift`（调用 `tools/drift_check.py`） |
| 手动采集一轮 | `uv run --script tools/collect.py [--notify]` |
| 发/恢复/静音一条告警 | `tools/notify.py send|resolve|silence` |
| 查"该跑的任务有没有在跑" | `tools/heartbeat.py check [--notify]` |
| 查 IPv6 是否暴露到公网 | `tools/v6_exposure.py [--notify]` |
| 推基线到 Linux | `ansible/`(先 `--check --diff`,见 `docs/RUNBOOK-linux-baseline.md`) |
| 跑测试 | `make test`（unittest 主体 + pytest 纯函数风格模块，见[测试入口](#测试入口)） |

## 工作台与产品边界

**[HawkUI](hawkui/README.md) 是 Fleet Ops 工作台**：从舰队总览进入主机详情与运维观测；它组织已有事实与工具入口，不替代清单、配置真源或专用监控工具。

| 专项工具（仓内运维文档） | 职责 |
|---|---|
| [Grafana](docs/OPS-HANDBOOK.md) | 仪表盘、趋势与深度分析 |
| [Prometheus](docs/OPS-HANDBOOK.md) | 指标查询与抓取排障 |
| [Alertmanager](docs/OPS-HANDBOOK.md) | 告警分组、路由与静默排查 |
| [Loki](docs/OPS-HANDBOOK.md) | 日志检索与关联排障 |

这些链接指向仓内文档，不表示工具当前可达或健康。

**项目治理观察边界**：Genesis Gap / World Observatory 是独立的项目治理观察者，不是 Fleet Ops 舰队实时状态提供者；其治理信号不得替代主机、服务的实时健康证据。

**Fleet Hub：`UNKNOWN`**。在本次观察窗口内未能识别或连通该服务；不能据此断言其属主、健康状态，或将其等同于 HawkUI、采集中枢或其他服务。服务身份与访问问题须由具名属主/创建者提供调查路径；此处不包含其完整 Tailnet URL，也不授权 DNS、ACL 或生产变更。

## 测试入口

`make test` 是仓内**唯一**的全套测试入口；它依次运行 inventory norm、仓库 unittest、service-probe reliability unittest、HawkUI API unittest、HawkUI / observation / catalog pytest contracts，以及 browser-independent Node.js 行为测试。CI 对应运行同一测试集合。

只运行 Python pytest contract 子集：`make test-pytest`。Node 行为测试可独立用 `node --test tests/test_hawkui_discovery_freshness.mjs tests/test_hawkui_service_health.mjs tests/hawkui_naming.test.cjs` 运行。

### 测试纪律

- **跑全套测试期间不得并发其他重活**（SSH 批量探测、反复跑子集 pytest、curl 压测、编译等）。全套本身约 3 分钟；并发命令会使其耗时翻倍，并把带 `subprocess timeout` 的慢测试（如 `test_ts_proxy_watchdog`）拖到超时，产生"幽灵失败"。本仓真实基线：干净环境 194s / 1609 passed / 0 failed；并发负载下 384s / 1 failed。诊断见 `evidence/WATCHDOG-TIMEOUT-DIAGNOSIS-20261217.md`。
- **归因不能替代修复**："他轨既有问题""环境竞态""与本次改动无关"可以写进报告，但不能作为收工理由。声称全绿前，必须在零并发的干净环境下重跑全套，拿到 0 failed 的实际输出。
- **先定位根因再动测试**：若怀疑是超时/竞态，先做受控对照实验（干净基线 vs 故障负载 A/B）证明，不要直接调大 timeout 或跳过用例来凑绿。

## 设计原则(详见 `docs/ARCHITECTURE.md`)

1. **事实源唯一**:`inventory/hosts.toml` 是唯一清单,ssh 配置 / Ansible 清单 / 看板节点全部生成,禁止手写第二份。
2. **监控必须被监控**:每个周期任务声明心跳;"从没出现过"也算失败;外部 VPS 看门狗盯 hub。
3. **每个东西只有一个写者**。
4. **按 tier 分配注意力**:T0/T1 才推送,T2 只进菜单栏和日报。
5. **全员直连与最小暴露**:管理面统一走 Tailscale（V6.2），IPv6 只出不进并持续验证；沙箱 VM 保留 `--shields-up` 边界。
6. **复用优先**,轻量优先:不引入 MDM / K8s / ELK / Zabbix。

## 统一命名与兼容入口

`id` 是永久资产身份，继续用于本机 identity、端点外键、状态索引、告警和历史。
`access_name` 是统一访问名，格式为 `<site>-<kind>-NN`：站点 `home / unit / mobile / cloud`，
类别例如 `mac / node / hv / bot / vm / nas / vps`，序号从 `01` 开始，设备搬网不重新编号。
`zone=lab` 对应站点 `unit`，保留既有 zone 枚举。`display_name` 是中文友好名，硬件型号可作辅助标签。
所有名称字段按大小写归一后检查跨资产冲突；旧 `aliases`、`ssh_alias` 保留兼容。

生成的 `ssh_config.fleet` 为已有可生成路径增加新名，仍与旧入口共用原地址、用户、密钥和跳板。
`reach=alias` 的云机器依赖每台客户端已有的手写 SSH 配置，本投影明确标为“未生成”；
新名尚不能直接连接，需逐客户端核验 `ssh -G <旧入口>` 并迁移其实际连接参数。
不能把 `HostName` 简单设为旧 SSH 别名，因为 SSH 不会再匹配一次 `Host` 段。
`proposed / unregistered` 不生成连接配置；名称登记不代表已部署或已通过远端验收。

`generated/iterm2-fleet.json`（schema 1）供 dotfiles 生成 iTerm 配置：`ssh_target` 表示本阶段可用的连接入口，
`ssh_eligible` 表示登记能力是否满足 SSH，`legacy_profile_alias` 保留旧配置 GUID 的输入。
`ssh_access_state=generated / legacy-alias / unavailable` 区分新名入口、旧入口与不可连接条目。
这份投影只声明配置能力，不承诺当前网络可达。iTerm 不维护第二份主机名单。
采集器写入名称元数据，SwiftBar 也按稳定 ID 关联本机 `generated/nodes.json`，
让远端 hub 尚未升级的旧样本仍显示中文名、访问名和资产 ID；动作、样本和历史仍用稳定 ID。
HawkUI 的 HTML 拓扑提示框统一转义名称；离线行为回归运行 `node --test tests/hawkui_naming.test.cjs`。

`tailnet_name` 仅记录实际 MagicDNS 机器名，并与 [`tools/drift_check.py`](tools/drift_check.py) 保持闭环核验。
`drift_check.py` 的 `tailnet_names` 逐机输出 `MATCH / DRIFT / UNKNOWN`：
DNSName 的首段是比对依据，IP 相同不能掩盖名称漂移，缺 CLI、节点、DNS 或身份歧义均为 `UNKNOWN`。
V6.2 全员已基本完成标准名与 Tailnet 对齐；仅 PVE 宿主机为保持 `/etc/pve/nodes/` 集群一致而保留原 OS 名（如 `285h-01` / `exec-host-01`）。

## 目录

```
inventory/hosts.toml        机器、端点与外置卷清单(SSOT)
generated/                  由清单生成(ssh 片段、节点/端口/卷 JSON、iTerm2 投影、Ansible 清单、INVENTORY.md),提交入仓便于审阅 diff
config/                     路由、阈值、心跳声明、指标、日志、到期、IPv6 探测配置(均不含密钥)
tools/                      inventory_gen / collect / drift_check / identify_node / sync_state / omlx_smart_gateway 等
hawkui/                     本地 Web 运维面板与观测投影层(http://127.0.0.1:3000)
swiftbar/fleet.1m.py        菜单栏插件(只读状态文件,支持一键 SSH 与声光/语音寻机)
ansible/                    Linux 基线 role
docs/                       总索引(INDEX.md)、V6.2 架构、物理标签手册、网络、IPv6、ADR 与 runbook
tests/                      单元测试与 HawkUI 命名测试,含"仓库里没有密钥"守卫
```

## 项目治理

本仓库为专有项目（[`LICENSE`](LICENSE)）。仓库级约定集中在这里：

| 想做什么 | 看哪里 |
|---|---|
| 贡献与协作规范、测试纪律、提交规范 | [`CONTRIBUTING.md`](CONTRIBUTING.md) |
| 仓库级重要变更记录 | [`CHANGELOG.md`](CHANGELOG.md) |
| 安全边界与密钥约定 | [`SECURITY.md`](SECURITY.md) → [`docs/SECURITY.md`](docs/SECURITY.md) |
| 编辑器统一格式 | `.editorconfig` |

## 不入仓的东西

运行时状态(`~/.local/state/fleet-ops/`)和本机私有配置(`~/.config/fleet-ops/`:通道命令、推送地址、本机身份)。见 `docs/SECURITY.md`。

## 本机首次使用

```sh
echo studio-01 > ~/.config/fleet-ops/host        # 本机在清单里的 id
echo unit-mac-03 > ~/.config/fleet-ops/hub       # 中枢(跑采集/审计的那台); 中枢自己 host=hub
make test && make check
make install-swiftbar                             # 菜单栏
```

⚠ 2026-12-22 §0.91: `host` 与 `hub` 是**每台机器本地私有**的角色配置, 不入仓(各机不同)。
缺 `hub` 时 `tools/cycle.sh` 会 fail-closed 直接退出(exit 3), 不会误跑全量采集把别台机器
写成假 down。中枢 machines: `echo unit-mac-03 > ~/.config/fleet-ops/host` 且 hub 同值。
