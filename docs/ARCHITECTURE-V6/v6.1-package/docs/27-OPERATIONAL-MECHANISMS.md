# 27｜日常运行制度：任务队列、巡视、评审、进化、预算

| 机制 | 频率/事件 | Owner | 产物 | 停止条件 |
|---|---|---|---|---|
| Daily Triage | 每天最多 3 个用户事项 | Coordinator→Principal | Cockpit Today | 无可信来源则 UNKNOWN |
| Agent Tick | 轻量周期心跳/队列 | OMO/Runtime 原实现 | Task 状态/lease | 无授权不派发 |
| Worker Reap | 过期 lease / 断线 | OMO Watchdog / SRE | 过期/reclaim 事件 | 外部副作用未知不得重试 |
| Evidence Audit | 每个正式 Run | 独立 QA/Verifier | verify receipt | 证据不完整阻断完成 |
| Memory Consolidation | 低负载批处理 | MOS 原有 consolidate | candidate + eval | 敏感/未经核验记忆不晋升 |
| Host Maintenance | 每周/每月 | Fleet-Ops/SRE | SMART/容量/更新提案 | 主控无恢复能力时延期 |
| Backup Restore | 按数据级别 + 季度演练 | SRE + Data owner | 真实恢复/损失时间记录 | checksum/权限验证失败 |
| Expense Review | 每周/每月 | FinOps + Principal | Verified outcome unit cost | 超额 cap 停止出云/任务 |
| Strategy Review | 每月/季度 | Principal + Architecture | ADR delta / retire | 发现第二权威先冻结 |

## 长任务稳定性
所有 24×7 服务启用进程守护、资源上限、健康指标和出错状态；不要 10 个 Agent 模型进程长期空转。任务长时间等待通过 OMO 事件/租约/检查点持久化，不依赖一段孤立终端 session。
