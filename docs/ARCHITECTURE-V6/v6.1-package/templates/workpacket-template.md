# WorkPacket：需要原生审批的最小单位

- **Candidate ID / Native Task ID**：
- **Goal 与用户价值定义**：
- **Principal approval ref / 有效期**：
- **组织管理权限（如适用）**：
- **执行 Agent / 独立 Verifier**：
- **Repo / branch / worktree / exact write allowlist**：
- **Node / trust domain / data class / data owner**：
- **Allowed tools + no-go tools**：
- **Cloud/network egress / auth references（不可包含秘密）**：
- **依赖/Claim/Lease/Fence/Idempotency key**：
- **时间上限 / Token/云费/电费 cap**：
- **预检快照和现有 Writer 真源**：
- **操作步骤/风险等级**：
- **测试 Oracle、负例、独立验收资料**：
- **失败与 OutcomeUnknown 的处置**：
- **回滚路径/恢复时点/停线条件**：
- **验收/Principal HumanVerdict**：

未明确以上关键字段时，只能编制提案，不得进入实际生产写入。
