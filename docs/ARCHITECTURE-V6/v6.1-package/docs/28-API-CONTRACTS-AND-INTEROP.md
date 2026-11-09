# 28｜跨系统接口与 WorkPacket 设计（候选映射）

## 统一信封
字段候选：`schema_version`, `correlation_id`, `goal_ref`, `native_task_ref`, `run_ref`, `source_provenance`, `actor_identity`, `target_capability_uri`, `input_artifact_refs`, `data_class`, `consent_ref`, `expires_at`, `budget_cap`, `permissions`, `environment`, `lease_ref`, `idempotency_key`, `expected_receipts`, `evidence_sink`, `rollback_ref`。

**警告**：这不是 OMO 原生 API 定义，不能要求 Work-Agent 直接按本字段提交真实生产事件。以当前 OMO schema 和 Agora descriptor 格式做 adapter 映射，在独立工作树里通过兼容测试后接入。

## 推荐接口
- `Cockpit → OMO`: 由现有 CLI/API 提交 human-approved Goal/Task，保留权限/审计。
- `OMO → Runtime`: `StepDispatched/ACK/Renew/Expired/Reclaimed`，参考 ADR-0299；Worker 仅提交 receipt。
- `Runtime → Agora`: 根据 `bos://capability/*` 等已注册 BOS 路由读能力，不把工具调用当权限发放。
- `Agent/Memory → MOS`: `bos://memory/mos/*`（read/write/forget 等以版本可用和 scope 审查为前提），由 MOS 分流到 GBrain/KOS/Vault/OMO evidence。
- `Agent/Model → AetherForge`: `bos://compute/aetherforge/infer`，显式数据出云/费用/失败处理。
- `Fleet-Ops → Cockpit`: 只读带 freshness 的投影，不持有 Task 真相。

## 错误契约
`UNAUTHORIZED`, `POLICY_DENIED`, `STALE_SOURCE`, `LEASE_INVALID`, `OUTCOME_UNKNOWN`, `DEPENDENCY_FAILED`, `QUOTA_EXCEEDED`, `MODEL_UNAVAILABLE`, `EVIDENCE_MISSING`, `SCHEMA_MISMATCH`；不要把这些状态自动转为 200/绿灯或同意回退。
