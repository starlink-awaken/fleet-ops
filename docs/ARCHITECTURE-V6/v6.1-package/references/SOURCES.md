## 2026-11-09 新增只读来源

见 `references/CURRENT-STATE-SOURCES-20261109.md`，涵盖 OMO Cron/BET、Fleet 网络 ADR、Work-Agent Studio 监管、凭据只读清单。请区别「PR/文档描述」与「真正生产实测」；本包并未登录这些主机。

# 资料、原始依据与来源等级

**本包编制于 2026-11-08，历史资料与仓库正文并不证明设备此刻可访问。** 这里将“可获取的旧文件”“当前 GitHub 只读查看”“用户最新报告”和“V6 新方案”分开记录。

## 带入的历史资料（见 `references/legacy/`）
1. `OMOStation-Strategic-Architecture-Whitepaper-v3.0.pdf`：战略 1-2-8-5-1、唯一控制脊柱、Sovereign value、HumanVerdict、ADR 与安全门槛；原文件自身标 REVIEW ONLY。
2. `OMOStation_Infrastructure_MasterPlan_V5.0.docx`：2026-10-30 四域/8 能力、目标价值流、Fleet/Studio/MBP/家庭定位和 90 天设计；已因最新硬件调整部分 superseded。
3. `home-office-platform-final-plan.docx`：2026-11-06 单位应用+双Studio+家庭 HA 的原落地三线任务计划；旧 13500HX A/B 对称部署由最新3×285H取代。
4. 用户此前 `GOAL-MODE-MASTER.md`：临时 Coordinator/W0/单写者/独立验证/HumanVerdict/Go-Hold-No-go 约束，本包 `prompts/GOAL-MODE-MASTER.md` 为融合改写，不声称原文逐字复制。

## 本轮 GitHub 只读文档
仓库：`https://github.com/starlink-awaken/omostation`
- `README.md` blob SHA `40703c4fc39bc51c7b74db27067401f06001f585`：eCOS v6 5+4+1+1、工程入口、已有原生工具。
- `ARCHITECTURE.md` blob SHA `70bef617712cfde3830e1ed606b4725b1a838d96`：SSOT Map、Cockpit/Agora/OMO/BOS、source/install/state 三根。
- `AGENTS.md` blob SHA `6153fc57018238d821a7c9a89fb2494d34f7c679`：2026-11-07 已更新的 worktree/workflow/AetherForge/路径约束。
- `GOVERNANCE.md` blob SHA `e23fed0c5210f79fe9e3a9db52b9787622b3cf52`：主 workspace 只读/原生 workflow。
- `.omo/_knowledge/decisions/0299-workflow-mesh-worker-lease-and-reclaim.md` blob SHA `27969f58dc29bf2435661e1d640c11655d7856c5`：StepDispatched + ACK/Renew/Expired/Reclaimed。
- `.omo/_knowledge/decisions/0456-dev-runtime-profile-root.md` blob SHA `2f8ddd95c794afb6e9e69888e0e59ac8ecaa062d`：code/install/state_root、迁移规则、ADR ID 命名冲突（以文件名为准）。
- `docs/architecture/memory-os.md` blob SHA `87132777ed972859d120f1af8551ff3a7d8bf428`：MOS 类型与权威后端；Neo4j/Graphiti/Mem0 功能分期仍需实机状态验收。

其他用户项目：
- `https://github.com/starlink-awaken/work-agent` `README.md` blob SHA `62a68697fdabc2a6b2153e54b000fa4ffcca810b`：原单位实验网历史 IP 不代表现状，`bot-05` 曾被识别为 PBS 备份宿主，所有机器需盘点。
- `https://github.com/starlink-awaken/fleet-ops` `README.md` blob SHA `94d5de691a7221ff3a81b928d593eabda99f6ad`：`inventory/hosts.toml` 为真实资产 SSOT，生成 Ansible/SSH/看板。

## 使用说明
仓库文档的 blob SHA 是**对应文件内容的历史快照**，不是仓库 commit SHA 或真实部署 SHA。使用时应重新查询最新 branch 和本机安装位、运行进程；如与本包描述不同，把冲突升级为审计项。尚未取到白皮书 v4 完整原文或 Multica/Orca 的现行安装 API，相关内容均以既有源为线索，W0 必须补证。
