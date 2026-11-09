# 02｜架构视图：战略、业务、逻辑、物理与时序

## 视图 A：eCOS v6 既有代码分层（不重新发明）
| 层 | 权威归属 | 主要组件 |
|---|---|---|
| L0 Protocol | eCOS | MOF / SSB / L0 constraints |
| L1 Runtime | Runtime | Matrix / Scheduler / KEI / sandbox |
| L2 Engine | 已有领域引擎 | OMO、Kairon、GBrain、MetaOS、family-hub、L4 kernel |
| L3 Entry | Cockpit | 唯一人类 CLI/Web 入口 |
| I0 Weave | Agora | MCP/BOS 发现与受控路由 |
| 横切 | model-driven/observability 等 | 生命周期、算力、策略、观测 |

必须遵守既有 `ARCHITECTURE.md` 和 `docs/layer-contract.yaml`；技术方案如与正式 ADR 冲突，停止并提出 ADR delta，不暗中覆盖。

## 视图 B：运行平面
```mermaid
flowchart TB
  P[Principal / HumanVerdict] --> C[Cockpit]
  C --> M[OMO / Workflow Mesh\nAdmission · Events · Lease · Verify]
  M --> A[Agora / Capability Catalog]
  M --> R[Runtime / Work-Agent Adapters]
  A --> AF[AetherForge / Model Policy]
  AF --> X[omlxc · Studio / MBP / CUDA / Cloud]
  R --> W[285H · i9 · Old Minis · UOS · M6]
  R --> E[Evidence & Receipts]
  M --> E
  E --> V[Independent Verifier]
  V --> P
  E --> MOS[MOS / GBrain / Kairon]
  MOS --> C
```

Mermaid 表示目标依赖，不证明服务已经部署。AetherForge 是受控推理入口，Magpie 仅拥有供应商配置/配额观测，不自行授权数据跨云。

## 视图 C：部署/信任域
```mermaid
flowchart LR
  subgraph HOME[家庭域 · 自治]
    H1[M6 Home Apps]
    H2[HA Box]
    H3[Home NAS]
    H4[Y7000P CUDA]
  end
  subgraph LAB[单位的个人实验/办公侧私有计算域]
    O1[M4 Pro Control]
    O2[UM870 Structured Data]
    O3[Studio A Memory Compute]
    O4[Studio B Model Compute]
    O5[285H-01 App / 02 ETL / 03 Staging]
    O6[235H Fleet / i9 / Bot Pool]
  end
  subgraph ORG[企业管理域]
    U[UOS / Authorized Tools]
  end
  subgraph CLOUD[云边缘域]
    V[VPS Proxy / Event / Offsite Backup]
  end
  HOME -. scoped approved API .-> LAB
  LAB -. conditional scoped permission .-> ORG
  CLOUD -. zero-trust minimal .-> LAB
```

跨域虚线是**须审议接口**，不是已建立连通。零信任策略从拒绝开始，保护既有互联网服务与家庭离线生存能力。

## 视图 D：任务时序
1. Principal 在 Cockpit 创建或批准 Goal；现有 OMO broker 分配原生 ID。
2. Workflow Mesh 检查 admission/fence/budget → append `StepDispatched`。
3. Agora 决定能力候选，Runtime/Work-Agent 领取租约并 ACK；`dispatch_id/worker_id/step_run_id/admission_id` 必须一致。
4. Worker 在授权沙盒完成步骤，返回原始证据、效果回执与状态；Lease 可续租，但租约过期不代表外部副作用未发生。
5. Verifier 独立核对，无法判定则 `OUTCOME_UNKNOWN` 并阻止重放。
6. Cockpit 展示可审计结果；Principal 写 HumanVerdict。MOS 只接受符合来源和权限政策的记忆候选。

## 扩展原则
新增节点只需注册身份、标签、服务能力、资源约束及可观测性；新增系统先查 owner overlap、消费者与已有接口，优先薄适配。除明确缺口通过 ADR 外，不引入新 Task DB、第二 dashboard、人造 fifth ontology、第二模型出口。
