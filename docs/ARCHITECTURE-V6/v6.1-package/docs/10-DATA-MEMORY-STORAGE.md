# 10｜数据、记忆、知识、文件、备份的分层与权威

## 关键澄清
- **UM870 PostgreSQL 是领域结构化数据的候选权威服务，不意味着 OMO 事件 ledger 自动换库**。现有 `state_root/event_ledger_path` 和 OMO 迁移采用独立 ADR；无正式迁移前维持旧原生权威。
- **Studio A 是知识/记忆计算服务中心，不是事实所有权的唯一硬盘**。已有 MOS 统一记忆控制面、GBrain facts、Vault 原文、KOS 检索索引、OMO evidence 分工保留。不要重建第二套 MemoryOS。

## 五级数据
| 层级 | 内容 | 权威/主保存 | 生命周期 |
|---|---|---|---|
| D0 原始/证据 | 文件、文档、PDF、媒体、证据 | Vault/被授权 NAS、对象或 OMO evidence owners | 有审计与保留策略 |
| D1 结构化事实 | 项目/资源/领域实体、关系、审计引用 | UM870 domain DB 或已有领域权威 | schema version+backups |
| D2 类型化记忆 | working、episodic、semantic、procedural、institutional、governance_ref | MOS 控制；后端由 memory-os registry 指定 | 来源、撤销、TTL、分类 |
| D3 上下文与索引 | RAG chunk、embedding、rerank、prompt cache | Studio A / KOS 及可重建索引 | 派生，可重建，不独占原文 |
| D4 恢复/归档 | PG/WAL/逻辑导出、文件快照、配置、镜像 | 两块 14TB 轮换+授权的异地副本 | 加密/校验/恢复演练 |

## 管理规则
- `data_class`：`PUBLIC`, `PERSONAL`, `HOME_PRIVATE`, `ORG_RESTRICTED`, `SECRET`, `SYSTEM_INTERNAL`；跨域/跨模型传输的合法性由 policy 决定。
- 每个数据产品须有 owner、physical store、logical namespace、schema、backup target、RPO/RTO、reader ACL、write broker、retention、delete propagation、restore_proof。
- 文档摄入采用 `hash → dedupe → classify → redact(if allowed) → parse → source record → chunk → embed → index → verify → publish`；保留 provenance，任务/知识索引从权威重建。
- 长期语义记忆不能由单轮 LLM 自评自动高置信晋升。记忆候选带 evidence ref、人类纠错/撤销、有效期，敏感源不可在摘要中泄露。
- 结构化数据备份要含 WAL + consistent snapshots + schema/migrations；PVE 全机快照不等于 PG 一致性备份。恢复校验包括 checksum、时间戳、schema 和读取测试。
- 家庭 NAS 不替代单位域主存储；办公受限数据不能私自进入家庭 NAS/个人云。

## 容量优先级
先统计每盘真实剩余空间、SMART、写放大、SSD wear、冷热比、备份体积和每日增长，再决定是否购买办公 NAS。两块 14TB USB 移动盘应明确**在线备份+轮换离线**用途，不能拼成缺冗余的唯一大卷。
