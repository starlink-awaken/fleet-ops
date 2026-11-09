# 07｜Goal → WorkPacket → Run → Evidence → Verdict

## 原则
继承 OMO Native 工作流、ADR-0299 的 ACK/lease/reclaim 机制；这里只定义跨系统**最小兼容要求**，不创建第二个执行协议标准。实施前需从本地 `--help` 与 schema 映射当前版本，并记录 diff。

## 必须有的标识
`goal_id`、`task_id`(正式源生成)、`run_id`、`step_run_id`、`dispatch_id`、`worker_id`、`admission_id`、`claim_id/lease_id`、`fence_token`（存在时）、`idempotency_key`、`evidence_refs`、`data_scope`、`write_scope`、`expires_at`、`budget_cap`、`model_policy`、`verifier_id`、`human_verdict_ref`。正式原生字段名称以实际 OMO schema 为准。

## 事件链
`candidate → proposed → admitted → queued → StepDispatched → WorkerAcknowledged → WorkerLeaseRenewed? → evidence_pending → verifying → verified/completed`；旁支 `awaiting_approval, paused, rejected, failed, lease_expired, reclaimed, outcome_unknown, cancelled`。**此处是语义映射，不主张改动 OMO 现有枚举。**

### 不可变规则
1. 只有 OMO 正式 admission 才能启动有副作用的 Run；候选 JSON、Issue、文字指令不是授权。
2. `StepDispatched` 必须携带 `dispatch_id/worker_id/step_run_id/admission_id`；ACK 只能对应有效派发，续租基于已 ACK 与同一身份，失效后方可回收。
3. Worker 只提交结果与证据，不可通过自己写 YAML 或 dashboard 标注 “completed” 代替 OMO 事件。
4. 幂等键作用域至少包含 `side_effect_domain/action/target/resource/original_intent`；外部系统没原生幂等 API 时，维护读后核实 receipt 与补偿机制；不能宣称 exactly-once。
5. Worker 超时但副作用结果未知，标记 `OUTCOME_UNKNOWN`；禁止自动重试写动作，先 read-only reconcile 并请人审批。
6. 验证者身份必须与实施者分离，不能实施者自签；人类采纳属于不同的 HumanVerdict，不由 verifier 假冒。

## 分发仲裁
- `OMO` 决定是否能执行、何时重试、是否 stop；`Agora` 提供可调用能力；`Multica` 提供团队编排；`Orca` 提供监督/独立检查；`Runtime/Work-Agent` 执行；`Magpie` 提供预算/供应商状态；`AetherForge/omlxc` 做模型策略和落位。
- 准入路由根据 `trust_domain`, `data_class`, `tool_permissions`, `network_egress`, `compute_needs`, `cost_cap`, `SLO`, `input_artifacts` 过滤。选择失败则 `BLOCKED`，不能自动降级到违规云模型。

## 运行计划周期
1. Read facts/authority；2. Candidate DAG 与风险；3. Principal 一项一项 grant；4. 原生 workflow bootstrap/start/claim；5. 独立 worktree 任务；6. Verify + negatives；7. 审批/PR；8. HumanVerdict；9. Memory candidate；10. 复盘或退役。
