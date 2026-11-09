> **V6.1 ADR 协同边界**：Fleet-Ops `docs/decisions/0006-lab-gw-on-bot-01.md` 是该仓已采纳的网关角色决策，不能让旧本包候选反向覆盖。OMO 新发现的 Cron host scope / BET ledger CLI authority 是仓内治理债，不允许本包自行标记 CLOSED。Studio 的 Runbook 需要用户精确批准，并保留相关 Work-Agent 既有 PR 审批程序。

# 22｜需要提交审核的 ADR Delta（不直接更改已有 ADR）

| 候选 ADR | 主张 | 必须对账的现有来源 | 决策人 |
|---|---|---|---|
| ADR-V6-01 | 四域物理部署与 M4 主控迁移 | 根 ARCHITECTURE、ADR `0456-dev-runtime-profile-root.md` | Principal + 架构 |
| ADR-V6-02 | UM870 领域 DB 位置与备份、OGO ledger 维持原生 | OMO state root、data ownership | Principal + DB owner |
| ADR-V6-03 | Studio A/B 计算与模型职责 | MOS ADR-0372、AetherForge registry | Principal + Model |
| ADR-V6-04 | 三台 285H 差异化生产/ETL/预发 | 11-06 生产 A/B方案、Fleet-Ops | Principal + Infra |
| ADR-V6-05 | 2011 mini Worker 劳动池/保留 PBS | work-agent、Fleet-Ops current inventory | Principal + SRE |
| ADR-V6-06 | HOME M6 + HA 自治与跨域网关 | HA现状、企业/个人网络许可 | Principal + Home |
| ADR-V6-07 | 数据分类、NAS/14TB 备份与跨域存储 | 原 memory-os/source、data sovereignty | Principal + Security |

注意根仓 `0456-dev-runtime-profile-root.md` 同 ID 历史冲突，引用**完整文件名**。接受状态和未关闭 issue 必须现场重新读取；本包 ADR 仅是 `PROPOSED`。

## 决策记录模板
每个 ADR 至少包含：`Context / Alternatives / Decision / Authority / Security / Migration / Reversibility / Tests / Evidence / Owner / Effective date`，并注明 `SUPERSEDES` 仅指旧候选设计，不能未经原制度合法退役已接受 ADR。
