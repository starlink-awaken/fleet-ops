# 19｜职责分工、RACI 与委派机制

**R**执行，**A**最终负责，**C**审议，**I**知会。Principal 必须在所有重大变更中保留最终授权，不把安全审核和产品价值混为一人。

| 工作流 | Principal | Program Coordinator | Impl Agent | Verifier | Security | Domain Owner |
|---|---|---|---|---|---|---|
| 目标/价值定义 | A | R | I | C | C | C |
| W0只读盘点 | I | A | R | C | C | C |
| 权威/ADR Delta | A(批准) | R | C | C | C | C |
| 代码实现与测试 | A(写授权) | C | R | A(质量) | C | C |
| 生产部署与网络变更 | A(许可) | C | R | C | A(安全复核) | A(运维可用性) |
| 任务结果质量 | A(HumanVerdict) | C | R(产物) | A(独立验证) | I | C |
| MOS知识晋升 | A(高风险) | C | R(候选) | A(评测) | C | A(事实owner) |
| 备份与恢复 | A(恢复授权) | I | R(SRE) | A(演练验收) | C | A(数据owner) |

**RACI 说明**：某些审批可能同时需要 Principal + 组织管理权限，不能由 Principal 单方面批准企业资源接入；表内多个 A 表示不同维度的不可替代授权，不代表“双 Writer”。

## Handoff 样式
- `Context`：经审核的只读证据与决策背景；`Authority`：原生 ID / broker / claim/lease；`Scope`：精确 repo, branch, paths, data, environment, time, cost；`Dependencies`：task IDs；`Expected outputs`：文件/合同；`Oracle`：独立检验；`Rollback`：具体逆操作和快照；`Stop`：风险条件。
- 每个任务只选一个责任 Agent，每次最多2个并行 scoped Writer，同一路径只有一个。适配器可以协作，但不能绕过 OMO 的控制面。
