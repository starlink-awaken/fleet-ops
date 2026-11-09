# 25｜技术选型、避免重复造轮子与可选项

## 明确沿用
- OMO Workflow Mesh：Task/Run/Lease/Evidence 权威。
- Agora/BOS：能力目录与路由。
- AetherForge/omlxc：模型门面与本地 Placement；Magpie 保留供应商配置权。
- MOS（Kairon 子包）+ GBrain + KOS/Vault + OMO evidence：记忆分层；本版不新开独立 MemoryOS。
- Fleet-Ops：`inventory/hosts.toml`；优先利用其 collect/notify/heartbeat/Ansible，并经测试验证。
- Proxmox：UM870 已有 PVE；285H-01/03 PVE 为候选，按兼容性/稳定性与操作能力评估。

## 何时引入新中间件
| 新技术 | 默认 | 允许条件 |
|---|---|---|
| Kafka / NATS / Redis Queue | 暂不新建新的顶层 queue | 证明现有 Mesh/Runtime 不能满足的吞吐、持久性且以内部 adapter 接入 |
| Kubernetes | 暂不引入 | 必须有容器密度/多团队发布需要、恢复演练和运维技能 |
| 专用向量数据库 | 暂不新增 | pgvector/MOS 当前适配不可满足可测的 recall latency/规模 |
| Neo4j | 不重新部署一套 | 先调查 MOS 当前 Neo4j adapter/实际 runtime 与注册表 |
| 第二监控 UI | 不引入 | 能作为 Cockpit/现有 Fleet 投影而非第二事实源 |
| 多机内存拼接 | 不作为基础方案 | 可重复 benchmark 证明收益、网络成本和复杂度可控 |

技术选型的第一标准是长期维护、权限、可恢复性和真实成果，而不是功能数量。
