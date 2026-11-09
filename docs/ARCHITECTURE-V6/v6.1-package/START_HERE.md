# V6.1：先读本补丁硬门禁

**不要立即把本包的候选 Task 批量导入 OMO。** 先对账 2026-11-09 的 Gateway/Studio/Task/Cron 事实（`references/CURRENT-STATE-SOURCES-20261109.md`）。初始 W0 现在含 `W0-11/12/13` 三项只读专项审计，M4 主控切换依赖 `G0-CONTROL-READY`。受管改动分别为 `W1-11`（Studio）及 `W1-12`（cron/BET），只有对应准确授权才可能执行。

# START HERE：批准前行动顺序

## A. 当天可以完成的事情（零生产写入）
1. 阅读 `README.md`、`docs/00-EXECUTIVE-DECISIONS.md`、`docs/01-GOALS-AND-VALUE.md`、`docs/06-AUTHORITY-SSOT.md`、`docs/13-SECURITY-POLICY.md`。
2. `python3 scripts/validate_bundle.py` 验证本包结构与 DAG；`python3 scripts/plan_next.py --wave W0` 列出第一阶段审计工作。
3. 给主 Agent `prompts/GOAL-MODE-MASTER.md`，先在**现有真实仓库**读取 `AGENTS.md`、`ARCHITECTURE.md`、`GOVERNANCE.md`、`.omo/_truth/registry`、`bin/lib/repo_root.py`、`fleet-ops/inventory/hosts.toml`。
4. 将所有主机的事实按照 `templates/host-fact.example.json` 采集到**受控证据区**，禁止将 IP、账号、凭据和办公室业务数据放在公有 PR。
5. 由架构、基础设施、数据、安全、SRE、Agent 和模型方向**只读并行评审**，收敛成一个 authority map、一个节点计划及一个风险表。

## B. 用户需要批准的事项（不能自动假设）
- 家庭 M4 Pro 迁单位及服务切换、生产 state root/ledger 迁移或保持原位。
- UM870 新增数据库 VM、数据归属、备份目标及其 RPO/RTO。
- 单位个人实验设备常驻与企业 UOS 接入的网络/数据/自动化许可。
- Tailscale grant / 5G CPE 切换 / 云端出口、模型供应商外发、跨域备份与密钥方案。
- 第一条 Golden Slice 的源目录、数据分类、写权限、预算、时限、模型出口、验证者与 Stop 条件。

## C. 第一项可交付成果
`W0-10` 综合审计：带来源与时间戳的 source/installed/runtime 三重版本图、任务权威与 Writer 图、设备与磁盘事实、网络信任矩阵、风险清单；结论 GO/HOLD/NO-GO 只是**建议**。随后创建一个由 Principal 审批的最小原生 OMO WorkPacket，禁止批量导入 `contracts/tasks.json`。

## D. W1~W5 的正式转序门槛
- **W0→W1**：审计证据完整、未知风险列明、用户批准单个变更范围。
- **W1→W2**：唯一 Task authority/Writer、核心链路与基本备份验证通过。
- **W2→W3**：真实文档可追溯地摄入、召回、纠错和删除；不形成第二记忆写面。
- **W3→W4**：1–2 台旧 mini 按受管任务执行，有独立验证与回执；model gate 不静默跨域。
- **W4→W5**：家庭断网自治、HA 风险可控、UOS许可/云访问审计、备份轮换完成。
- **W5→生产扩大**：72h 观测、故障恢复演练、重复副作用测试、HumanVerdict 有真实证据。

## E. 最重要的禁止事项
**不得**对现有 PVE 宿主直接执行有损操作；不得在主工作区 commit；不得私自新开 OMO 任务真相、数据库或端口注册表；不得把本包硬编码的候选节点 ID 视为 `fleet-ops` 真实主机名；不得在单位管理网部署个人服务而绕过许可。
