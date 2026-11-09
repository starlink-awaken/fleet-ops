# V6.1 增量更新入口（2026-11-09）

**这是完整 V6.0 包的安全迭代版，不是对现有 OMOStation 根仓状态的替换。** 必读 `docs/30-V61-DELTA-REVIEW.md`、`docs/31-CONTROL-CUTOVER-GATE.md`、`docs/34-CRITICAL-PATH-AND-SWARM.md`，Agent 必须在读取原 `prompts/GOAL-MODE-MASTER.md` 后追加 `prompts/GOAL-MODE-V61-DELTA.md`。本轮增量把 bot-01 改为网关保护角色、bot-05 改为 PBS 保护角色，提早处理 Studio/cron/BET 的 P0，修复 W5 恢复演练权限分类。所有服务仍未因本包在生产上变更。

# OMOStation / 本地智慧大脑 V6.0 — 战略、体系架构与多 Agent 落地工作包

**版本**：6.0.0 / 2026-11-08 · **状态**：PROPOSED / REVIEW ONLY / NOT DEPLOYED  
**使用范围**：规划、W0 只读盘点、受控原生任务提案。**本包不是生产授权、不是第二套 SSOT、不是设备在线证明。**

## 30 秒看懂
这是对战略白皮书 v3、Infrastructure MasterPlan v5、2026-11-06 家庭-单位部署基线及 eCOS v6 现行架构的**部署视图和执行工作包**。原有 eCOS v6 / OMOStation、Cockpit、Workflow Mesh、Agora、Runtime、MOS、GBrain、Kairon、AetherForge/omlxc、Magpie、Work-Agent、Fleet-Ops 的权威不因本包改变。新硬件清单按 2026-11-08 用户更新拟定，未实际验机。

### 三个入口
1. **Principal / 人类**：`START_HERE.md` → `docs/00-EXECUTIVE-DECISIONS.md` → `docs/15-ROADMAP-W0-W5.md` → `docs/26-PRINCIPAL-APPROVALS.md`。
2. **Codex / 主协调 Agent**：将 `prompts/GOAL-MODE-MASTER.md` 粘贴给 Agent；该 Agent **先只读审计**，不得将候选任务视为 OMO 正式任务。
3. **多 Agent 实施团队**：`contracts/tasks.json` + `contracts/agent-roles.json` + `prompts/ROLE-*.md`，用既有 OMO 原生 workflow / claim / lease 接入，验证者独立。

### 架构原则
- 主权：1 Principal；价值与进化双闭环；8 体系、5 横切、1 元体系（战略视图）。
- 工程：保留 eCOS v6 `5+4+1+1` 分层、SFOP/DFSQ 约束；**只允许 OMO Workflow Mesh 拥有正式 Task/Run/Lease/Verify 事件真相**。
- 四个信任/部署域：云、家庭、通用实验、办公；**企业管理资源与个人实验设备即使在同一地点，也不自动属于同一信任域**。
- 七种能力平面：目标与决策、执行、模型算力、数据/存储、记忆/知识、网络连接、治理/观测；家庭/办公是应用域。
- “一机一主职、多机共享能力”。容灾和高可用不能仅凭主机数量宣称完成。

## 本包内容
- `docs/`：战略、架构、节点、网络、SSOT、任务治理、数据记忆、模型算力、可靠性、容量、风险、迁移、验收、分工、预算。
- `contracts/`：候选机器资产 / 服务落位 / Agent 角色 / 任务 DAG / 授权策略 / 状态证据 / 价值 KPI。**均为 proposal 或 candidate，不是现有系统权威注册表。**
- `prompts/`：Goal 模式主指令、Program Coordinator、各职能 Agent、独立验证者、阶段推进脚本。
- `runbooks/`：只读盘点、变更、故障、恢复、家庭 HA、5G CPE、双 Studio、PVE、M4 迁移。
- `schemas/`：任务回执与事实记录 JSON Schema（建议契约，需映射现有原生 schema）。
- `scripts/`：纯本地、无外部网络的校验和离线候选 DAG 查询；`collect-host-readonly.sh` 仅读本机事实。
- `references/legacy/`：可用的用户历史白皮书与方案副本；`references/SOURCES.md` 说明来源、GitHub 路径与版本。

## 立即运行：**只做本地包检查**
```bash
python3 scripts/validate_bundle.py
python3 scripts/plan_next.py --wave W0
python3 scripts/plan_next.py --wave W1  # 仅显示候选，绝不派发
```
脚本不自动 SSH，不改 Git，不调整防火墙，不部署，不使用 API 密钥，不把文件上传到网络。`GOAL-MODE-MASTER.md` 的第一轮输出只允许 W0 只读报告与待审候选。

## 与真实仓库的对接方式
本包不要复制到根仓当作新的 `AGENTS.md` 或 `ARCHITECTURE.md`，也不要覆盖 `fleet-ops/inventory/hosts.toml`、OMO 原生 state root、MOS registry、Magpie 的配置或密钥。审批后在受管 **独立 worktree** 中，以 ADR/PR 逐项对账和落地。

**判定：** 文档存在 ≠ 实现；CI 绿 ≠ 生产健康；Worker 回执 ≠ 人类价值；候选任务 ≠ 受治理准入；设备购置 ≠ 在线可用。
