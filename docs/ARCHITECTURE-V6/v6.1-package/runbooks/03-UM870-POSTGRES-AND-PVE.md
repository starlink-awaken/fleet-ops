# RUNBOOK 03｜UM870 PVE/结构化域数据库与恢复

- 只读查 `pveversion`、VM/CT 配置、`pvesm status`、SMART/盘寿命、现有备份数据、VM IDs、Storage pools、PBS 使用者。历史 1TB+2TB 双 NVMe 结构只做底图。
- 分配新的 VM ID 之前通过 `Fleet-Ops` / PVE 实况确认空闲，内存约束 32GB；保留宿主和现有 VM 的内存余量。
- 新服务应是**领域 PostgreSQL**，而非把 OMO 原生 Ledger 偷换成 PostgreSQL。只有独立批准的 OMO 数据迁移 ADR 才能改 Ledger 所属。
- DB 启动以内部访问控制为基础，TLS/账号/schemas、备份/恢复权限由生产 owner 管理；不要暴露 PG 到家庭或公网。
- 备份策略结合 PostgreSQL 一致性方式、WAL/基础备份和离线/异机副本。恢复到 285H-03 Staging 必须证明可读、数据版本与时点。
- 回滚：未删除老 VM、未覆盖旧备份和未迁移 ledger 的前提下停止新 VM；若已接正式数据，必须有数据回切审计与冻结写时间。
