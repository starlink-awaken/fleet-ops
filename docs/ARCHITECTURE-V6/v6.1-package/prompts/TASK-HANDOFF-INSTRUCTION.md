# 使用 workpacks 单任务指令的标准步骤

1. 从 `workpacks/W*-*.md` 选择一份，**先查 `contracts/tasks.json` 的 deps** 和实际 OMO 原生任务是否已存在。不得将 `candidate_id` 误当 `task_id`。
2. Owner 在报告中填 `VERIFIED/UNKNOWN` 并提出 scope/time/cost/side_effect/rollback；W0 可只读执行，所有后续写任务必须受管原生批准。
3. 配合现行 `AGENTS.md`：主仓只读、独立 worktree、原生 workflow，最终交独立 Verifier。不得让多个 Agent 各自新建事实/数据库。
4. 如果任务需要跨域数据或企业 UOS，组织许可是额外必要条件；授权未知则 HOLD。
5. 输出一个 evidence receipt，之后由 OMO 状态权威推进，不允许写本地清单冒充完成。
