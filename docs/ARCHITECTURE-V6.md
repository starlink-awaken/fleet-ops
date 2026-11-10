# 本地智慧大脑总体架构重构方案 V6.0（上游基准文档）

> **地位**：本仓（fleet-ops）及 work-agent 过渡期运维路线图的上游基准。
> 运维路线图见 work-agent `Plans/partitioned-pondering-parasol.md`（审计+路线图合体，2026-11-08 grilling 共识）。
> ⚠ 本文档 2026-11-08 由 Principal 提供（对话转档）；**2026-11-09 V6.1 精炼包全量归档后，原 TODO 细则已由包内文档补全**（见 §七 与各节指针）。

## 一、总体判断：保留原有战略架构，重新设计基础设施

结合既有规划：OMOStation v4.x 统一控制面与 Workflow Mesh、数字大脑白皮书（1 Principal、双闭环、8 体系、5 横切、1 元体系）、四集群（云服务/家庭/通用实验/办公）、各中枢与项目分工（Multica、Orca、Magpie、Work-Agent、MOS、GBrain、Kairon、Agora）、开发/测试/生产隔离、统一 SSOT、多 Agent 长期自治。

**核心判断**：战略方向成立，但硬件角色设计混合了"基础设施、系统服务、智能能力、Agent 角色"四个层次，导致：一台机器承载过多不可迁移的关键职责；项目间重复实现调度/记忆/状态管理；机器数量增加未必提高任务完成率与可靠性。

**裁决**：沿用顶层设计，下层重整为——

```
一个数字大脑 · 一个任务权威
OMOStation / Cockpit / Workflow Mesh
├─ 智能控制面  Goal · Planning · Policy · Dispatch
├─ 数据知识面  Memory · Knowledge · Context
├─ 能力执行面  Agent · Tools · Compute
└─ 四个独立部署与信任域: 办公域 / 家庭域 / 实验域 / 云服务域(受控协议协作, 非无边界大集群)
```

**关键调整**：中枢是逻辑能力，不永久等同于物理机——mini 可为控制面主节点但任务状态必须可恢复；Studio 可承载记忆服务但不能成为知识唯一存储；8 台老 mini 承载专业 Agent 但 Agent 经验/身份不绑定物理机。

## 二、与既有规划的衔接裁决

| 既有规划 | 本轮裁决 | 原因 |
|---|---|---|
| OMOStation 唯一任务控制面 | 保留 | 避免重建并行调度系统 |
| 家庭 M4 Pro 承担核心服务 | **迁移到单位** | 家庭改轻量自治，办公侧集中调度 |
| 两台 Studio 集中部署 | 沿用单位部署 | 一个偏知识处理、一个偏模型推理 |
| UM870 预发/恢复 | **改为结构化数据主节点** | 预发迁 285H；PG/pgvector 主节点 |
| 新购两台生产应用 | **升级为三台 285H 分工** | 生产应用 / 数据处理 / 验证恢复分开 |
| 235H 监控与基础服务 | 保留 | 12GB 更适合基础设施服务（**Fleet-Ops 未来宿主**） |
| 老 Mac mini = Bot | 保留，改变管理方式 | Agent 能力与物理节点解耦 |
| 家庭 HA 独立控制 | 暂时保留 | 先解决失联问题 |
| NAS 集中存储 | 保留，扩展为分层存储 | 结构化库 / 文件 / 记忆索引分层 |

> 注：以上为目标设计与部署决策，非已完成的现场迁移或生产验证。

## 三、机器定位（办公集群节选）

| 设备 | 最终主职 | 要点 |
|---|---|---|
| M4 Pro（迁移） | 主控制面 | 可恢复控制面，防单点 |
| Studio A/B | A=记忆知识计算（MOS/GBrain/Embedding）；B=主力推理（AetherForge/omlxc） | **按实测内存定 A/B，不按现命名** |
| 285H ×3 | 生产应用 / 数据流水线 / 预发恢复 | 内存瓶颈预警（TODO 补原表） |
| 235H | 监控/基础服务 | Fleet-Ops 独立观测节点（与被监控者分离） |
| UM870 | 结构化数据主节点 | PG/pgvector ×3 VM；WAL/异机副本防新单点 |
| i9 | 编译池 | Intel 13/14 代需 BIOS/微码稳定性检查 |
| Bot ×8 | Agent 池 | 能力与节点解耦 |
| 家庭 M6 / Y7000P | 轻自治 / CUDA 专项 | 全表见 `v6.1-package/docs/03-HARDWARE-PLACEMENT.md` |

## 四~六、W0-W5 阶段与 P0 风险（摘要）

- **W0 = 只读审计**：资产与权威基线冻结——机器配置/系统/网络/硬盘健康/已部署服务/Task/Writer/Lease 权威映射/Cron/LaunchAgent/端口/数据所有权，输出 VERIFIED / UNKNOWN / CONFLICT 清单。（work-agent `Plans/partitioned-pondering-parasol.md` 卷一为其先导基线，2026-11-08 已产出）
- **P0 风险**：M4 Pro 控制面单点（须可恢复）、双 Studio 防封闭孤岛、UM870 防新单点（WAL/异机副本）
- 五层存储/RPO-RTO 细则 → `v6.1-package/docs/10-DATA-MEMORY-STORAGE.md` + `12-BACKUP-DR.md`；阶段路线 → `15-ROADMAP-W0-W5.md` + `workpacks/`（58 个）；风险全表 → `16-RISKS-AND-BLOCKERS.md`

## 七、V6.1 精炼包归档（2026-11-09）

**`v6.1-package/`** = Principal 的 `OMOStation_V6_1_Refinement_Package_2026-11-09.zip` 全量（171 文件，SHA256SUMS 校验零失败）。定位：**完整 V6.0 包的安全迭代版，不替换现有 OMOStation 根仓状态**。

- 入口：`START_HERE.md`（硬门禁）→ `docs/INDEX.md`；V6.1 增量必读 `docs/30-V61-DELTA-REVIEW.md`、`31-CONTROL-CUTOVER-GATE.md`、`34-CRITICAL-PATH-AND-SWARM.md`
- 结构：docs×35（决策/架构/网络/SSOT/安全/路线…）+ workpacks×58（W0-W5）+ contracts/runbooks/schemas/templates/prompts/references
- **硬门禁摘要**：候选 Task 禁止批量导入 OMO；W0 现含 11/12/13 三项只读审计，M4 主控切换依赖 `G0-CONTROL-READY`；受管改动 W1-11（Studio）/W1-12（cron/BET）须对应准确授权；禁止对 PVE 宿主有损操作、主工作区 commit、私开任务真相/端口注册表
- 用户批准项（不可自动假设）：M4 迁单位与服务切换、UM870 数据归属与 RPO/RTO、实验设备常驻许可、TS grant/5G CPE/云端出口、Golden Slice 全链路参数——全表 `docs/26-PRINCIPAL-APPROVALS.md`

## 维护约定

- 本文档变更 = 架构基准变更，须 Principal 确认
- 过渡期运维（fleet-ops）一切新增机制标注"迁移时丢弃"或"可迁移到 235H"，不得加深任何机器的不可迁移职责
