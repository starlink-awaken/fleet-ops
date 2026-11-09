# 34｜V6.1 关键路径与多 Agent 工作制度

## 六条只读并行轨道（首次执行）

| 轨道 | Principal 未审批前可做 | Owner | 输出 |
|---|---|---|---|
| T1 Governance | OMO 真源与 Cron/BET 分叉负例、roots 三态 | AuthorityAuditor | authority-fence-report.md |
| T2 Fleet | 从现有 hosts.toml 盘点 bot-01 gateway、bot-05 PBS、新机器真假、旧系统职责 | FleetAuditor | actual-to-candidate-map.csv |
| T3 Network | 三通道、gateway、CPE、DR、切网风险、端口暴露只读审计 | NetworkEngineer | route-failure-matrix.md |
| T4 Studio/Models | 两机服务监管、认证、资源监测、Magpie/omlxc/MOS 真实路径 | ModelEngineer + SRE | studio-readiness-report.md |
| T5 Data/DR | 现有 OMO ledger、MOS/Vault、PVE/PBS、异机备份和恢复证据 | DataSteward | data-authority-and-restore.md |
| T6 Security/QA | 错误权限、凭据分布存在性、UOS/跨域许可、独立 negative oracle | SecurityReviewer | security-holds-and-oracles.md |

**收敛**：Program Coordinator 合并为一个 W0 Findings Ledger，所有冲突标 SOURCE/OBSERVED_AT/UNKNOWN。最多报 3 个需要用户决定的高价值事项；从 53 项候选中只选 1 个 `NOW` 和至多 2 个不重叠的写面。不得把候选直接导入 OMO 正式台账。

## 先行目标（第一轮 P0/P1）

1. `W0-01/02/03/05/06/07` 并行读真相；`W0-11/12/13` 对新问题专项审查；`W0-10` 统一审计结果。
2. `W1-12` 受管修复 cron host scope + BET ledger authoritative CLI 分叉，必须能跨两台主机、两个工作树复验。
3. `W1-11` Studio 启动监管、安全与授权边界分批整改，独立验证，禁止误撤当前唯一保活。
4. `W1-02/W1-09` 独立监控接管，留真实外部告警通道。
5. `W1-05` M4 控制面影子部署与单写 cutover；若前置门禁未通过，保持 HOLD。
6. `W3-01/W3-02` 选 `bot-02` 等普通 Worker 做一个公开资料任务 canary（先核实际身份），拒绝 bot-01 / bot-05。

## 实施 WorkPacket 最小合同

`native_task_id`, `source_repo_sha`, `install_sha`, `state_root_id`, `owner_role`, `exact_write_paths`, `node`, `data_class`, `policy_ref`, `model_route`, `max_cost`, `max_duration`, `lease`, `idempotency`, `expected_receipt`, `negative_oracle`, `independent_verifier`, `rollback`, `STOP`。缺少任何高风险字段则只发候选提案。

## 价值衡量

每周验证 1 个用户认可的真实 Episode；报告编译/模型/网络/人工时间、恢复时间、任务完成与误报。Agent 数量/运行时长/代码行数不构成完成度。按真实瓶颈而不是可用硬件数量扩容。
