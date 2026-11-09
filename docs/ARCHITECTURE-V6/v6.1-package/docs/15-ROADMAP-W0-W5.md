> **V6.1 时序更正**：W0 增加 `W0-11/12/13` 只读专项；W1 把 `W1-11` Studio 风险缓解、`W1-12` cron/BET 结构债修复和 `W1-09` 独立监控放到 `W1-05` M4 主控切换**之前**。真实恢复演练 `W5-01` 是隔离测试环境写入，必须独立审批。若原表旧顺序与本段冲突，以更新后的 `contracts/tasks.json` 为准。

# 15｜W0–W5 90 天实施路线图（建议性 DAG）

## 排序原则
`事实/权威 → 最小核心底座 → 数据知识 → Agent 任务闭环 → 家庭/云/网络 → 稳态验收`。本包 2026-11-08 编制；阶段时长是容量规划，不能代替 Agent 对实际工作量的估计。任何跨阶段前置 Gate 未通过，下一阶段保持 HOLD。

| 阶段 | 建议时间窗 | 第一批责任方 | 产物 | Gate |
|---|---|---|---|---|
| W0 只读对账 | D1–D10 | Authority Auditor, Fleet, Security | 一份事实表、一份 SSOT/Writer、风险与提案 | 证据可复核 + 无未知高风险写口 |
| W1 底座落位 | D11–D30 | Platform, Data, SRE | Core control、Apps、PG、Observability | 单写、基础恢复通过 |
| W2 数据知识 | D25–D50 | Memory, Data, Knowledge | MOS 调用、溯源知识流水线、权限过滤 | 引用、纠错、遗忘、重建测试通过 |
| W3 Worker/算力 | D35–D65 | Agent/Compute/QA | 2个先行 Worker、Model capability、Golden Slice | 真实受控任务含独立验证 |
| W4 家庭/云/网络 | D50–D78 | Home/Network/SRE | M6、HA稳定、5G A/B、合法UOS、VPS最小职责 | HOME 离线仍可用/无违规跨域 |
| W5 运营验收 | D70–D90 | Independent Verifier/Principal | 72h SLO、RPO/RTO 演练、HumanVerdict、成本报表 | 用户批准扩大生产面 |

## 依赖原则
W0 部分任务可并行只读；W1 各变更只有在相应风险和审批已签后才可拆发；W2/W3 可以在不动生产的 shadow 端并行，生产数据接入要重审；W4 先家庭保障再开放跨域；W5 不允许“验收失败也宣布阶段完成”。详细任务详见 `contracts/tasks.json`。

## 每周例会（代理协作建议）
- 周一：Principal 看 Cockpit Today：最多 3 个需要裁决的事项，避免多头收件箱。
- 每日：SRE 稳态摘要（事实来源与 freshness）；Program Coordinator 只对高优先候选更新 Dag；每名 Worker 保留结果与异常证据。
- 每周：看 VVD、失败复盘、成本、Agent 质量、备份证明，淘汰无消费者的新服务。
- 月末：容量/可靠性/安全/文档漂移审查；按需提出采购或架构 ADR 而非默认扩容。

## 第一阶段不要做什么
不要一上来重装 8 台旧 mini、迁移 HA、切 5G 路由、移动 OMO Ledger 或把三个 285H 合成 HA；这五类操作都可能影响已运行链路，必须先完成 W0 事实和可回退方案。
