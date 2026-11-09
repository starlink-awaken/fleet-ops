# 18｜阶段验收与独立 Oracle

## 每个任务的最低 evidence
`task_id/native_id`, `owner`, `executor`, `verifier`(不同身份), `preconditions`, `observed_at`, `source_or_host`, `code_sha`, `install_sha`, `state_root_identity`, `tests_run`, `raw_log_hash`, `artifact_refs`, `change_scope`, `risk`, `cost_spend`, `rollback_ref`, `human_verdict_ref`。仅接受摘要的检查结果不算强证明。

## Gate 设计
| Gate | 正向 Oracle | 必测负例 | 拦截条件 |
|---|---|---|---|
| G0 W0| 节点/权威/网络/备份证据采集齐 | 无法访问主机→UNKNOWN | 不得编造 verified |
| G1 Write Authority| 单写 task 变更有原生事件链 | 无 claim、错误 fence、迟到 Worker | 任何非法状态跃迁 |
| G2 Core Platform | App+PG 在受限网络运行 | 断开 DB/重启宿主 | 失败时无法安全恢复 |
| G3 Data Memory | 证据可溯源、权限/删除传播 | 跨域查询、失效证据、伪事实 | 隐私/数据所有权不符 |
| G4 Agent Model | 双身份验证，model policy 合规 | 云 fallback 越权、过期 lease | 非授权副作用 |
| G5 Home/Cloud | HOME 离线本地自动化可继续 | LAB 断网、CPE 断网 | 家庭关键功能挂掉 |
| G6 Operations | 72h、备份恢复、成本/价值 | 假绿、回滚失败、重复执行 | 未达到护栏或 RPO/RTO |

## Golden Slice 最小端到端
Goal 提交→受管 WorkPacket→`StepDispatched`→2 台以内受限 Worker 完成研究→285H-02 处理合法文件→Studio A 提供 MOS 查询→evidence 归档→独立 verifier 对来源、正确性和权限负例确认→Principal HumanVerdict；无一环证据便不可宣告业务完成。

## 结论状态
`PASS`, `FAIL`, `BLOCKED`, `NOT_TESTED`, `OUTCOME_UNKNOWN`。每条结论带 `tested_at`、原始证据引用与审查者；不能以“已装软件/已跑单测”代替现场演练。
