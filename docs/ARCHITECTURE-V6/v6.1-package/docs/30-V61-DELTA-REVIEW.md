# 30｜V6.1 增量差异评审：保留战略，修复现实冲突

状态：**PROPOSED / REVIEW ONLY / NOT DEPLOYED**；日期：2026-11-09。继承 V6.0 的 1 Principal、价值/进化双闭环、eCOS v6 5+4+1+1、SFOP、四个部署/信任域、一条 OMO Task/Run/Lease 事件权威。此处的 V6.1 是**部署建议与受控实施包版本**，不是既有根仓架构编号的替代。

## 1. 必须从 V6.0 改掉的假设

| V6.0 文档/契约 | 新证据（见 references） | V6.1 决策 | 状态 |
|---|---|---|---|
| `bot-01` 第一台可用 Worker Canary | Fleet ADR-0006：承担网关/跳板 | **剔除出普通执行池**，保留网关能力；`bot-05` 保护 PBS | CODE_DOCUMENTED；待实机核验 |
| M4Pro 主控 W1 直接迁移 | OMO 任务账本查询分叉、Cron 注册无 host scope | 建立 `G0-CONTROL-READY`，先一致性修复再切 Writer | 有未解决治理债 |
| 235H 监控需等 M4 切换后完成 | 监控是迁移的前置保护 | 将独立观测和网络探针提前到迁移之前 | PROPOSED |
| Studio 两台即可靠主力服务 | oMLX 重启失败、双监管重试风暴、端口/授权不一致 | **先做服务启动可靠性、安全隔离和凭据治理**，再承载控制依赖 | 部分治理已做，现场未全面验证 |
| 网络是“更换 5G 路由器后自然提速” | 三通道已经成型；中继可能是实际路径，route/DNS 曾互相抢 | 继承 Fleet 当前网络并做故障域/路径准入，不因新 CPE 直接改默认路由 | CODE_DOCUMENTED |
| 53 Task 全量顺序推进 | 现有真实基础设施债优先于新部署；2 个 writer 上限 | 保留 DAG 候选但以 `critical path` 为最小推进集合，每次最多 2 个受管写者 | PROPOSED |
| `W5-01` 真实恢复演练属于纯只读 | 隔离恢复需要写测试库/文件 | 改 `principal_change + STAGING_ISOLATED_RESTORE_ONLY` | 方案校正 |
| `W5-07` 审阅即“生产扩大” | Principal Verdict 不等于对外发布许可 | 仅产出生产扩大建议，正式扩大另需 scope-bound 审批 | 方案校正 |

## 2. 运行态原则调整

- 网络边界：实验网实际网关 `bot-01` 不参与不可信代码执行；`bot-05` 不得被 Agent 池重装。可执行普通 Bot 数量先取经核验的 `bot-02/03/04/06/07/08` 子集，绝不先承诺全部可用。
- 权威边界：OMO 根仓 `code_root/install_root/state_root` 现场检查；每台主机 Cron/LaunchDaemon 真正运行什么必须与 host-scope registry 一致；BET/Task status 差异为 HOLD。
- Studio 边界：已有两个 Studio 的机型/内存已在 Work-Agent 只读资料中记录为 M5 Max 64GiB×2；**这不是我对活体机器的直接验机**，且逻辑 A/B 分工必须对照现有真正跑的模型和受控变更执行。
- 数据边界：UM870 新 PostgreSQL **仅是领域数据服务候选**，不得悄悄替换既有 OMO ledger、MOS memory authority。办公限制数据不跨私有域。
- 恢复边界：`fleet-ops` 已有远端 state.json 副本；它是监控状态快照，不是 OMO ledger/PG/PBS 的完整灾难恢复能力。

## 3. 最先解决的真实问题（优先顺序）

1. 身份及访问：两台 Studio 的访问面、与授权表不一致的只读采集、潜在保留的凭据副本、共享 key 与非必要对外监听——确认当前事实，先风险缓解再迁移；不得输出密钥原文。
2. Scheduler/ledger：工作树 vs origin/main 任务状态读数差异、cron registry 缺主机维度；先独立事实采集并在既有仓治理流程内修复，禁止另设 scheduler。
3. Studio availability：oMLX 的服务自启/监管双主、日志静默、认证探针；先观测后整改，按用户已批准的 Runbook 且现场复验。
4. Network/DR：bot-01、实验网 CPE、域名/中继链路、交换机错误计数、MBP 多网卡路由，做风险矩阵和断网模拟；已有补丁须判是否已在运行机部署。
5. 新设备准入：235H/285H/M6 仅在实物核验、主机权限、风扇散热、恢复测试后加入 Fleet inventory，不能把规划节点自动注册成事实。

## 4. 暂缓与不做

- 暂不实现 Kubernetes/Ceph/“Mac GPU 统一内存拼接”。
- 暂不把 8 台旧 mini 全常开、全重装；必须保留网关/PBS 和既有有用执行节点。
- 不以 v6.1 方案更改已接受 ADR 的权威；冲突写成 ADR delta，Principal 审批。
- 不将《网络全景》旧红点视为全部未解——部分已于 11-09 提交修复；同样不能以提交声称已部署。
- 不购买新 NAS/GPU/SSD，先完成热/冷数据实测、备份窗口与吞吐、能耗、UPS/线缆/交换机端口勘测。

## 5. 下一步

看 `docs/31-CONTROL-CUTOVER-GATE.md`、`docs/32-NETWORK-AND-ROLE-POLICY.md`、`docs/33-STUDIO-RELIABILITY-SECURITY.md`、`docs/34-CRITICAL-PATH-AND-SWARM.md` 和 `contracts/v61-readiness-gates.json`。调用旧主指令必须附 `prompts/GOAL-MODE-V61-DELTA.md`。
