# 2026-11-09 只读依据与新鲜度

> 本文件依据当前可访问 GitHub 仓库文件/提交记录，不代表直接登录全部主机。工作流和网络状态以现场 `observed_at` 回执为准。

- **OMO 任务状态读取分叉** · 2026-11-09 · [https://github.com/starlink-awaken/omostation/commit/121b6aab2aa0f9fbe579fb233e6764d01de3ffc8](https://github.com/starlink-awaken/omostation/commit/121b6aab2aa0f9fbe579fb233e6764d01de3ffc8)。用途：BET ledger 工作树读数与 origin/main 证据矛盾；属于治理债登记，不能认定已修复
- **OMO cron registry 缺主机作用域** · 2026-11-09 · [https://github.com/starlink-awaken/omostation/commit/bd57c8ba68e8634ba60ed1752e748771ca9d9fbb](https://github.com/starlink-awaken/omostation/commit/bd57c8ba68e8634ba60ed1752e748771ca9d9fbb)。用途：跨主机并集误算 drift；已立案，需校验收敛
- **OMO 同类 cron 重复与 HOME 口径修复** · 2026-11-09 · [https://github.com/starlink-awaken/omostation/commit/f232e2762559e6d27717dae4b63ea4dca9b7e99b](https://github.com/starlink-awaken/omostation/commit/f232e2762559e6d27717dae4b63ea4dca9b7e99b)。用途：部分重复登记已修，不代表 cron 所有主机的注册面已对齐
- **Fleet bot-01 网关正式裁决** · 2026-11-09 · [https://github.com/starlink-awaken/fleet-ops/blob/dd6e981c6de787b31fe5f6b029bde6638945a9fd/docs/decisions/0006-lab-gw-on-bot-01.md](https://github.com/starlink-awaken/fleet-ops/blob/dd6e981c6de787b31fe5f6b029bde6638945a9fd/docs/decisions/0006-lab-gw-on-bot-01.md)。用途：bot-01 为 lab gateway/jump host; bot-05 PBS 已有台账证据
- **Fleet 网络三通道全景** · 2026-11-09 · [https://github.com/starlink-awaken/fleet-ops/blob/dd6e981c6de787b31fe5f6b029bde6638945a9fd/docs/NETWORK-ARCHITECTURE.md](https://github.com/starlink-awaken/fleet-ops/blob/dd6e981c6de787b31fe5f6b029bde6638945a9fd/docs/NETWORK-ARCHITECTURE.md)。用途：现有 Tailscale/DERP、Clash、直连 SSH；部分历史风险后续已缓解，复核当前状态
- **Fleet 远端快照阶段性缓解** · 2026-11-09 · [https://github.com/starlink-awaken/fleet-ops/commit/5f4365b11d93048d18f0c74c257d61af108ecf6d](https://github.com/starlink-awaken/fleet-ops/commit/5f4365b11d93048d18f0c74c257d61af108ecf6d)。用途：现有 state.json 每 5 分钟推远端；不是完整主控热备或数据库恢复
- **Fleet 网络近期修正** · 2026-11-09 · [https://github.com/starlink-awaken/fleet-ops/commit/b32091aa8c76b416008cb16239533be3c66b2e27](https://github.com/starlink-awaken/fleet-ops/commit/b32091aa8c76b416008cb16239533be3c66b2e27)。用途：bot-01 网关+路由故障/代理分发改良；旧全景的开放问题需要按新提交重判
- **Studio 监管冲突诊断** · 2026-11-09 · [https://github.com/starlink-awaken/work-agent/commit/6227688eb2289dd807db1dc8a972d4882b7de552](https://github.com/starlink-awaken/work-agent/commit/6227688eb2289dd807db1dc8a972d4882b7de552)。用途：omlx 曾长时间未自恢复; cron/LaunchDaemon 竞争同端口; 需经批准修复
- **Studio 台账对账进展** · 2026-11-09 · [https://github.com/starlink-awaken/work-agent/commit/6d9094cc7eb99f15b3969be720d54674dfe2bbfa](https://github.com/starlink-awaken/work-agent/commit/6d9094cc7eb99f15b3969be720d54674dfe2bbfa)。用途：身份与监听台账部分已修；授权面仍有未对齐情况
- **Studio 凭据权限只读审计 PR** · 2026-11-09 · [https://github.com/starlink-awaken/work-agent/pull/234](https://github.com/starlink-awaken/work-agent/pull/234)。用途：只读审计提出可撤回旧凭据副本和修权限; PR 不代表整改完成
- **Studio 监管修改 Runbook** · 2026-11-09 · [https://github.com/starlink-awaken/work-agent/blob/6d9094cc7eb99f15b3969be720d54674dfe2bbfa/docs/2026-11-09-STUDIO-OMLX-KEEPALIVE-RUNBOOK.md](https://github.com/starlink-awaken/work-agent/blob/6d9094cc7eb99f15b3969be720d54674dfe2bbfa/docs/2026-11-09-STUDIO-OMLX-KEEPALIVE-RUNBOOK.md)。用途：需要 sudo/用户授权，不能自行执行
- **Fleet launchd 会话与 cron 保活** · 2026-11-09 · [https://github.com/starlink-awaken/fleet-ops/commit/5c7a642f460e86f5a093101e938866dba13bbcb6](https://github.com/starlink-awaken/fleet-ops/commit/5c7a642f460e86f5a093101e938866dba13bbcb6)。用途：macOS headless user LaunchAgent 缺陷调查，避免一刀切撤掉当前唯一有效监管路径

## 事实边界

- 「已合并 PR / 文档已存在 / Gate 绿」不等于生产服务恢复、权限轮换完成或主机可达；以 CODE_DOCUMENTED 标注。
- 不能把本文件引用的公网地址、内网地址、机器身份、服务端口复制进公开任务评论。
- 部分新 PR 的状态未校验合并，需当场读取最新状态；尤其凭据权限整改单。
- 最新硬件型号与到货均来自用户陈述；235H/285H/M6 实际 BIOS、RAM、网络、热设计仍须 W0 读取。
