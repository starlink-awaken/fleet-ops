# 08｜多 Agent 协作组织、权限边界和专家进化

## 组织层级
- **Principal**：唯一战略目标、合规边界、超额费用、跨域数据、生产发布和价值裁决。
- **Program Coordinator**：临时可撤销的 read-mostly 计划协调器，只生成差距、DAG、原生 Task 的**候选**；不成为另一个 Scheduler。
- **Architecture Steward**：审冲突与 ADR；**Authority Auditor**：事实/证据与 Writer 真源；**Infra/Network Engineer**：节点与网络；**Data Steward**：DB/存储/数据分类；**Memory Engineer**：MOS/gbrain；**Model Engineer**：AetherForge/omlxc/Magpie；**Agent Integrator**：Work-Agent/Multica；**SRE/Recovery Engineer**：观测/备份/恢复；**Home Engineer**：HA/M6；**Security Reviewer**：边界/许可；**Independent Verifier**：验收回执；**Release Steward**：合规发布（不是自动 merge）。

## 多 Agent 并发
- W0 审计 Agent 可**并行只读**：Repo/Authority、Fleet/Network、Storage/Data、Memory/Model、Security/Backup。
- 写任务默认**最多两位并发且相互隔离**；同一 repo、DB schema、配置写面始终单 Writer；实施方不能为自己做最后的验证。
- 跨 Agent handoff 必须有 WorkPacket：目的、输入版本/sha、精确 write_scope、read_scope、预算、有效期、验收 oracle、失败/超时 Stop、恢复策略和脱敏 artifacts。
- 专家不是物理机器：`AgentDefinition/SkillVersion/EvalSet/ExperienceCandidate` 归仓库与已批准知识面；旧 mini 只是 `Worker/Node`。永久 agent 状态不得只存旧 2011 主机。

## 专业目录（首批候选）
Research（来源核验）、Coding（TS/Python 工程）、QA（回归/审计）、Infra（只读诊断）、Knowledge（资料规范化）、Analyst（数据建模）、Office（受许可）、Home（本地家庭）、Security（守门）、SRE（恢复）、Model（算力评测）、Verifier（独立 oracle）。不必固定“八台 = 八个角色”；建议先 2 个低并发节点。

## 专家进化五阶段
1. `Observation`：附来源的 Task trace、结果和人工意见，不是长期事实。
2. `Candidate`：规则/提示词/技能/知识修改提案与适用边界。
3. `Offline Eval`：回归数据集、成功失败对比、隐私/安全检查。
4. `Shadow / Canary`：低风险限制范围内对照，成本、质量、回滚准备。
5. `Promotion / Retirement`：由受管变更+Principal/授权策略裁决，保存版本与撤销路径。

任何 Agent 不得修改自己的授予权限或审核规则，不得把自己的自评写成真实运营事实；高风险领域禁止“自学习即自动执行”。
