> **V6.1 裁决请求顺序**：优先审核 Studio 在现有服务上的安全与监管修复、OMO cron/BET 权威收敛，待 G0-A..F 达标后才审批 M4 Pro 主控 Writer 切换。不要为网络/HA/Office 数据权限做合并式空白授权。

# 26｜Principal 必须审议的最小授权事项

## 立即审议但不代替单任务审批
1. 是否接受新的物理职责方向（M4 Pro 单位主控、M6 家庭自治、双 Studio 单位、285H 三分工）？
2. 单位的个人设备常驻、5G CPE 上网、交换机及 UOS 的许可边界由谁批准？
3. 哪些私人文档可进入统一知识库？任何企业受限资料是否完全禁止摄入？
4. UM870 和 OMO Ledger 的 owner 分离是否接受？迁移 Ledger 是否另行提出 ADR？
5. Golden Slice 选 GS1，是否只读公开技术资料、零云模型外发/零生产写入、明确最多预算？

## 具体变更授权申请样式
- **Change ID / Native OMO ID**：不在本包预设正式 ID。
- **Change type**：READ-ONLY / DEV WRITE / STAGING / PROD / NETWORK / DATA MIGRATION / CROSS-DOMAIN。
- **Actor and verifier**：不同身份，附 Worktree/Node。
- **Data scope / repo path**：精确路径、分类、来源。
- **Action, target, time window, expiry, cap**：清晰边界。
- **Preflight evidence**：已备份、当前 writer fence、真实主机标识。
- **Acceptance / fallback / STOP**：独立测试，前向/回退条件。
- **Principal / Organization approval**：必要签署均存在；没有时状态 `HOLD`。

## 不授予的权限
本包**不包含**任何生产登录信息、API 密钥、SSH 目标 IP、破坏性预备命令、对云服务的付款授权或对公司数据处理的默许批准。
