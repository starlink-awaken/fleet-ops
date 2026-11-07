# fleet-ops

多机运维的单一项目仓库(私有):机器清单、配置基线、监控、告警、日志策略、SwiftBar 管理抓手、runbook 与决策记录。

覆盖:家里的 Mac(mini / MBP / Studio / 2014 MBP)、y7000p、单位实验网(um870 + 2 个 VM + 5 台 Debian 的 2011 款 mini)、公网 VPS。

## 一页看懂

| 想做什么 | 看哪里 / 跑什么 |
|---|---|
| **看全部机器清单(可读版)** | **`generated/INVENTORY.md`**(由清单自动生成:29 台表 + 域×状态汇总 + 每台备注) |
| 加/改一台机器 | 改 `inventory/hosts.toml` → `make gen` → 提交 `generated/` |
| 看全局状态 | 菜单栏 SwiftBar 的 `fleet`(`make install-swiftbar`) |
| 手动采集一轮 | `uv run --script tools/collect.py [--notify]` |
| 发/恢复/静音一条告警 | `tools/notify.py send|resolve|silence` |
| 查"该跑的任务有没有在跑" | `tools/heartbeat.py check [--notify]` |
| 查 IPv6 是否暴露到公网 | `tools/v6_exposure.py [--notify]` |
| 推基线到 Linux | `ansible/`(先 `--check --diff`,见 `docs/RUNBOOK-linux-baseline.md`) |
| 跑测试 | `make test` |

## 设计原则(详见 `docs/ARCHITECTURE.md`)

1. **事实源唯一**:`inventory/hosts.toml` 是唯一清单,ssh 配置 / Ansible 清单 / 看板节点全部生成,禁止手写第二份。
2. **监控必须被监控**:每个周期任务声明心跳;"从没出现过"也算失败;外部 VPS 看门狗盯 hub。
3. **每个东西只有一个写者**。
4. **按 tier 分配注意力**:T0/T1 才推送,T2 只进菜单栏和日报。
5. **对外暴露最小化**:实验网只有一个出口节点;IPv6 只出不进,并持续验证。
6. **复用优先**,轻量优先:不引入 MDM / K8s / ELK / Zabbix。

## 目录

```
inventory/hosts.toml        机器清单(SSOT)
generated/                  由清单生成(ssh 片段、节点 JSON、Ansible 清单、INVENTORY.md 可读清单),提交入仓便于审阅 diff
config/                     路由、阈值、心跳声明、IPv6 探测配置(均不含密钥)
tools/                      inventory_gen / notify / heartbeat / collect / v6_exposure / open_ssh / watchdog.sh
swiftbar/fleet.1m.py        菜单栏插件(只读状态文件,不采集)
ansible/                    Linux 基线 role
docs/                       架构、网络、IPv6、路线图、决策记录(ADR)、runbook
tests/                      单元测试,含"仓库里没有密钥"的守卫
```

## 不入仓的东西

运行时状态(`~/.local/state/fleet-ops/`)和本机私有配置(`~/.config/fleet-ops/`:通道命令、推送地址、本机身份)。见 `docs/SECURITY.md`。

## 本机首次使用

```sh
echo studio-01 > ~/.config/fleet-ops/host        # 本机在清单里的 id
make test && make check
make install-swiftbar                             # 菜单栏
```
