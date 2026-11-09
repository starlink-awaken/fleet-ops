# RUNBOOK 02｜M4 Pro 任务主控迁移（**危险变更，未批准禁止执行**）

**适用**：W1-05；只有 W0 原生 Writer/Lease、旧机服务、真实备份、Principal 批准均齐备时执行。

- PRECHECK：列出现有程序源 SHA、运行安装位 SHA、`state_root`、原生事件 ledger seq、当前 lease；确认同一任务 writer 只有一个，记录正在运行的外部动作。
- SNAPSHOT：验证 ledger 一致性备份、凭据引用可恢复、应急进入/回滚手册；不可假定 PVE 快照能替代 OMO ledger 备份。
- SHADOW：在目标 M4 Pro 独立 install root + **独立空 state** 中跑只读健康探针，不触碰正式写状态。
- FREEZE：到批准维护窗口，先关旧任务领取、fence 旧 writer，独立审计仍活跃的 launchd/cron/daemon；必须证明无第二个写者。
- CUTOVER：按照已批准 ADR 移动必要 state/入口（或保持原位、仅迁控制服务），启用 M4 Pro 上唯一正式 writer，确认事件续接与旧 lease 处理。
- VERIFY：注入错误 worker、过期 lease、重复 dispatch、结果未知负例；带 source/install/process SHA 及 external receipt。跨域连接仅限批准服务。
- OBSERVE：持续观测，非自动扩域；生产身份、端口与 Fleet 注册表更新由受管 PR 完成。
- ROLLBACK：一旦写者冲突/事件序列异常，STOP 新写；先只读对账原/新状态与外部副作用，制定单向可审计恢复，**不能双向同步、不能两个节点一起恢复写入**。
