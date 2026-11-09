# 05｜服务部署、环境、依赖与灾难影响

所有 placement 均是 `CANDIDATE`；`services` 名称是逻辑标签，与真实项目进程名及端口须 W0 对账。现有仓库各子项目的服务目录、端口注册、配置和状态根必须被实际读取，禁止按此文件写死端口。

| 服务 | 首选 Node | 备选/依赖 | 环境 | 故障时 |
|---|---|---|---|---|
| Cockpit/Web/OMO Coordinator | M4 Pro | 285H-03 恢复副本（禁止同时写） | LAB PROD | 人工控制面受限；运行中任务按现有 Mesh 语义恢复 |
| OMO 原生 state root/ledger | **既有权威位置待查** | 受控备份/恢复，不预设搬到 UM870 | PROD | 不得启用第二主 |
| Agora/BOS Gateway | M4 Pro / 已有安装根 | 285H-01 按需薄适配 | PROD | 能力发现降级 |
| 外部业务 API | 285H-01 | 285H-03 人工恢复 | PROD | 暂停外部服务或降级 |
| Domain PostgreSQL | UM870 VM | 备份恢复到其他节点 | PROD | 领域业务暂停；不假定 OMO ledger 同机 |
| MOS/GBrain/Kairon compute | Studio A | 285H-02 / 已有服务临时恢复 | PROD | 记忆检索降级，原始事实不消失 |
| Knowledge ETL | 285H-02 | i9/Studio A | BATCH | 队列延迟，数据不可丢 |
| AetherForge/omlxc model | Studio B（主力）、Studio A | MBP（授权时段）/已批准云模型 | MIXED | 明确失败/排队，不静默出云 |
| Monitoring Fleet-Ops | 235H | 云外部只读探针 | OPS | 外部探针检测盲区 |
| Build CI Runner | i9 | 285H-03 临时 Runner | CI | 构建排队 |
| Restricted Work-Agent | 旧 mini | 285H 受限沙盒 | EXEC | 可重排，保障 Claim/Lease |
| Home Apps / Home Agent | M6 | 家庭 HA 原生控制保活 | HOME | 家庭关键自动化独立运行 |
| HA Core | 现有 HA 盒子（先诊断） | M6 HAOS VM 候选，先完成恢复演练 | HOME | 家庭自动化可能受影响 |
| File archive | 家庭 NAS / 明确的实验域文件库 | HDD + 加密异地副本 | DATA | 取数延迟，不能影响任务权威 |

## 生产/预发/开发数据隔离
- **DEV**：Mac/MBP 开发工作区，各自独立账号、测试库和 endpoint；不共享 PROD secret 与 state root。
- **STAGING**：285H-03 PVE 隔离 VM / 网络，使用合成或脱敏数据；只在明确授权下模拟外部动作。
- **PROD**：M4 业务控制面、285H-01 生产应用、UM870 domain DB；只允许 OMO 原生治理变更。
- **OPS**：235H/Fleet-Ops 只读采集；可审计告警，不默认自愈。
- **HOME/ORG**：按信任域而非服务镜像区分授权。

## 迁移与升级
每个服务记录 `repo + commit SHA + install_root + state_root + process identity + service ID + data owner + version + start mechanism + runtime_hash + health probe + restore target`。发布按先后顺序：审计→备份→影子运行→单写切换→独立验证→观察→清理。绝不启用双活写入，然后“期待数据库锁解决”。
