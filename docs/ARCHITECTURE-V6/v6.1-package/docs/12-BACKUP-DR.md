# 12｜备份、恢复与可靠性设计

## 最低目标
关键任务/治理元数据和领域 DB 的初期候选 RPO=1h、RTO=4h；归档资料候选 RPO=24h、RTO=24h。指标只有恢复演练验证后才可标记为已实现。

## 备份对象与工具原则
| 对象 | 备份内容 | 备份频次建议 | 恢复目标 |
|---|---|---|---|
| OMO prod state_root | ledger + config + profile 元数据 + schema version | 每小时增量或受管事务一致快照 | 候选 285H-03 或原 host 手动单写恢复 |
| UM870 PostgreSQL | base backup / WAL + 逻辑/schema 导出 | 持续 WAL/每日 base，依实际 DB 实现评审 | 隔离 staging VM |
| 285H 应用 | Git SHA、镜像 digest、配置版本、持久 volumes | 每日/每次发布 | 285H-03 人工恢复 |
| MOS/Knowledge | 原权威事实与 provenance、对象源、索引重建 recipe | 按各 owner | Studio A/285H-02 重建 |
| NAS 文件 | 版本化文件及校验、授权数据清单 | 每日变更+周期完整 | 14TB 离线及异地副本 |
| 网络/基础设施配置 | CPE、防火墙/Tailscale policy、PVE/HA、Fleet inventory | 每次变更后 | 离线配置记录 + 回滚包 |

## 设计红线
- 两块 14TB 移动 HDD 不能因为“两份副本都插在同一机柜”就被称为异地备份；应实现至少一份离线或物理分离副本，秘密以密文保存，钥匙分离。
- 任何恢复过程必须先 fence 旧 Writer，确认原权威不可写，重新颁布恢复授权；测试环境不能连接真实生产副作用 endpoint。
- 备份成功退出码 ≠ 恢复可用；定期抽样解密、checksum、真实读取、回放日志与业务查询；记录恢复 duration、丢失 seq 和证据。
- 上云备份只可存获准数据，客户/机构禁止外发信息不能混入个人云。`SECRET` 原文不可塞任务回执。

## 必做的 4 个演练
1. OMO ledger 被关闭/不可达：任务停止转移写权，测试只读恢复与单写证明。
2. UM870 数据 VM 故障：在 285H-03 隔离 VM 恢复，核对一致性/时点。
3. Studio B 模型服务不可用：拒绝隐式违规云 fallback，明确排队或授权降级。
4. LAB 离线：家庭 HA/M6 能继续关键本地动作。
