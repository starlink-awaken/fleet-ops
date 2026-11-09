# RUNBOOK 07｜隔离恢复、RPO/RTO 计量与防双主

- 指定数据 owner 与恢复 source hash；明确旧 Writer fencing，隔离目标 VM 不可到达真实生产 API。
- 不直接启动旧备份的 Daemon 与所有正式 Agent；先以只读挂载/隔离 SQL 连接检查数据完整性、时间/序列与权限。
- 实际记录：`backup_completed_at`, `last_recoverable_event_at`, `failure_simulated_at`, `restore_start/finish`, `database_check`, `workflow_event_seq`, `checksum`。
- `actual_RPO = failure_cutoff - last_recoverable_event_at`；`actual_RTO = first_usable_restore - failure_begin`。只有相关数据和业务读写检验全部通过才可标 PASS。
- 如发现序列分叉/数据不一致、风险传播，停止，保留原镜像与日志；不得由恢复脚本自动把测试 VM 升为 PROD。
