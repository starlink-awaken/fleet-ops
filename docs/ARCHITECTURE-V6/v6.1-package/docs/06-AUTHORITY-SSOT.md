# 06｜SSOT、写入权、任务事实与冲突处置

本包**不是**新的 SSOT。现有 GitHub 根 `ARCHITECTURE.md` + 已批准 ADR 才决定权威分布；端口和服务 ID 从注册表读取，数据当前状态从实际进程/状态根读取。

| 事实或写权 | 原权威（必须沿用） | 代理/消费者 | 禁止 |
|---|---|---|---|
| 人类目标/敏感许可/价值 | Principal + 现有 OMO 受管记录 | Cockpit/Agent | Agent 自行审批 |
| Task/BET、WorkflowRun、Claim/Lease/Verify | OMO Workflow Mesh native append-only events + brokers | Multica/Orca/Runtime | 新的 task_queue.sqlite、第二写入面 |
| 人机入口 | Cockpit | M6 UI、MBP UI 只作入口投影 | 第二正式收件箱 |
| 能力与 BOS URI | Agora Registry | Worker/Agent | 复制 BOS 路由表进本包当真源 |
| 模型访问、选择/策略 | AetherForge + sml/omlxc 物理placement | Magpie/Studio | 无审批静默云回退 |
| 供应商账号和客户端额度 | Magpie / credential owner | read-only 统计 | 自动覆盖 Magpie Keychain 或配置 |
| MOS 记忆控制 | MOS `memory-os.yaml` + GBrain/Vault/OMO 原分工 | Studio A、Kairon | 另立私有记忆真相 DB |
| 主机与位置 | Fleet-Ops `inventory/hosts.toml` | 由它派生的 Ansible/SSH/仪表板 | 本包 candidate ID 反向覆盖 |
| 源代码/安装/状态根 | `bin/lib/repo_root.py` 三根解析契约 | 开发和运行工作区 | 通过硬编码路径推断生产身份 |
| 项目元数据 / 端口 | `docs/project-registry.yaml`、`protocols/port-registry.yaml` | 所有部署方 | 复制静态端口至文档永久使用 |
| 文件/证据 | 对应 Vault/KOS/OMO evidence/受托存储 | NAS/Studio/知识索引 | RAG 结果当原文事实 |

## 三根（继承已接受的 `0456-dev-runtime-profile-root.md`）
- `code_root()`：当前 checkout 的只读代码/治理定义。
- `state_root()`：用户配置的 profile 对应写状态；示例 `~/.local/state/omostation/prod`，**不要把示例当作实际位置**。
- `install_root()`：实际运行代码安装位；与开发 clone 分离，必须记录 SHA 和服务启动命令。实际命令 `python3 bin/lib/repo_root.py --json` 必须在授权仓库中 W0 只读执行。
- 检查启动器、launchd、cron、daemon、Pod/VM 是否仍引用旧路径；仅 GitHub main 更新不代表生产安装位更新。

## Writer 治理
- 本轮候选默认**全局同时最多两个 scoped 写 Agent，每个 repo/路径/Task writer 只能一个**；更严格的现行原生规则优先。
- 所有候选写操作需具体 worktree、repo/path allowlist、TaskID/claim/lease/fence、授权有效期、成本上限、结果 oracle、可逆方案。只读研究者人数可多于写者。
- 两个独立写者改同一文件/数据库 schema 时按同一写面处理，不能用分支隔离“绕过”单写规则。
- Watchdog、runtime logs、dispatch YAML、Issue/PR、工作清单仅是派生运行材料；不能自行推进 OMO 事件状态。

## 状态分级
`VERIFIED`：有现时 host/process/readout/observed_at 和可复核证据；`DOCUMENTED`：源码/已接受 ADR 明确；`USER_REPORTED`：用户提供尚未实测；`HISTORICAL`：过期资料；`PROPOSED`：本包设计；`UNKNOWN`：不可验证。`FAILED/STALE/BLOCKED/OUTCOME_UNKNOWN` 不得降格为成功或默认健康。
