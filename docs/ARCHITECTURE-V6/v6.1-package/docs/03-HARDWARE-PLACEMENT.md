> **V6.1 优先补丁**：bot-01 已被 Fleet ADR-0006 接受为实验网网关/跳板；bot-05 保留 PBS 备份职责。普通 Worker 首批从核验合格的 bot-02 等机器中选择。Studio 两台 64GB M5 Max 属于 Work-Agent 11-08 的只读记录而非本轮现场验机；完整迁移前必须检查其已在运行的服务。细节见 `docs/30-V61-DELTA-REVIEW.md`。

# 03｜物理硬件、规格、主职责和容量建议

**全部设备配置是 USER_REPORTED，不是机型实测。** 权威资产及其 IP/host_id 以 `fleet-ops/inventory/hosts.toml` 为准。本表 `candidate_id` 是临时别名，不用于 SSH 或生产变更。

| candidate_id | 设备 | 报告配置 | 地点 | 首要角色 | 启用条件 |
|---|---|---|---|---|---|
| control-m4pro | Mac mini M4 Pro | RAM/SSD 待 W0 复核 | 单位实验域 | Goal/Task 控制面 | 现有 writer/state_root 真源对齐后受控迁移 |
| home-m6 | Mac mini M6 | 16G/512G | 家庭 | 家庭 App/Agent 网关 | 本地自治与回滚验证 |
| studio-knowledge | Mac Studio A | 型号/内存待确认 | 单位实验域 | MOS/知识服务与上下文处理 | 测试实际内存、存储与模型兼容 |
| studio-inference | Mac Studio B | 型号/内存待确认 | 单位实验域 | 模型主力推理 | 可恢复模型 API，AetherForge 纳管 |
| um870 | MINISFORUM UM870 Slim | 32G RAM / 1T+2T SSD，PVE 历史 | 单位实验域 | 结构化数据/领域 VM | 当前 PVE、存储池、健康读数验证 |
| mini-285h-01 | Core Ultra 285H | 24G/1T | 单位实验域 | 生产 App | 环境隔离与备份 |
| mini-285h-02 | Core Ultra 285H | 24G/1T | 单位实验域 | ETL/解析/批处理 | 本地 ML 加速实测 |
| mini-285h-03 | Core Ultra 285H | 24G/1T | 单位实验域 | 预发/恢复 | 恢复演练成功后称为恢复着陆 |
| mini-235h | Core Ultra 235H | 12G/512G | 单位实验域 | Fleet/监控 | 轻量负载；不能堆大日志 |
| build-i9 | i9-14900 | 32G/512G | 单位实验域 | CI/编译 | BIOS/稳定性/散热测试 |
| bot-01..08 | 2011 Intel Mac mini ×8 | 约16G/256G each，逐台核验 | 单位实验域 | 受限 Agent Worker | 先审既有 PBS/基础设施职责，优先 1–2 台在线 |
| office-uos | UOS 设备 | 型号/授权待确认 | 企业域或受限隔离域 | 合规办公工具 Worker | 权限/信息流审批 |
| mbp-workstation | MBP M5 Max | RAM/SSD 待验 | 移动 | 研发、人工审批、高复杂推理 | 不作不可替代 24×7 服务 |
| home-y7000p | Lenovo Y7000P | RTX4060 8GB / 48GB RAM / 5T 储存历史 | 家庭 | CUDA/多模态 | 按需开机，非核心常驻 |
| home-nas | 小米 NAS | 8TB 口径待核 | 家庭 | 家庭对象与文件主档 | 逐盘健康、阵列/文件系统核对 |
| home-ha | HA 盒子 | 待验 | 家庭 | 独立智能家居控制 | 先排查失联，不盲目刷机 |
| backup-usb-a/b | 14TB ×2 移动 HDD | 待验真容量/SMART | 单位或受控轮换位置 | 加密备份、轮换离线 | 非数据库直接工作盘 |
| vps-01..N | 现有轻量 VPS | 数量/地区/合规待验 | 云 | 出口/事件/外部探测 | 存储加密与最小访问 |

**防错：** 历史 work-agent 资料显示某台 `bot-05` 曾承担 PBS/备份宿主角色，不应因为新用户期望“八台 Bot”就把它重装。W0 需要以实际角色和用户意图解决冲突。

## 初期资源预算（建议值，仅用于容量估计）
UM870 32GB：PVE 主机及余量至少 6–8GB；`db-01` 候选 12GB、`knowledge-utils` 候选 6GB、`ops` 候选 2–4GB；实际受已有 VM 和存储占用约束，**禁止按本表自动开满虚拟机**。285H/24GB 每台先给宿主和缓存保留至少 4–6GB，再按负载拆分 VM，不在同机同时运行过量 VM 和大模型。

老 mini x86 CPU 不适合承诺重本地模型推理；使用隔离 Linux Bot/CLI/Web 工具执行，模型远端经受控调用。Studio 和 MBP 的 RAM 大小确认后再决定大模型、长上下文和 kv-cache 的真实 Placement。
