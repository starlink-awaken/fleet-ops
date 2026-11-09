# 14｜Dev / Test / Staging / Prod / Ops 环境与交付生命周期

## 环境隔离
| 环境 | 承载 | 写权与网络 | 数据 |
|---|---|---|---|
| DEV | MBP + 独立 Git worktree / 旧 mini 可选 | 只能 DEV sandbox | fixture/synthetic，不连 Prod |
| TEST | 285H-03 临时 VM、i9 CI | 测试配额/沙盒网络 | synthetic、匿名化 |
| STAGING | 285H-03 | 与生产相同 API 契约但独立密钥、Ledger 和 DB | anonymized/latest schema |
| PROD | M4 control + 285H-01 App + UM870 domain DB | 仅已授权 broker + deployment approval | 正式授权数据 |
| OPS | 235H/Fleet-Ops、外部探针 | 默认只读；变更需独立授权 | 指标/脱敏事件 |
| HOME | M6+HA+NAS | 家庭自治，外部联系仅受控 | 家庭域资料 |

## Git / Worktree / Release
1. `git status --short` → 读根与子项目 `AGENTS.md`、`CLAUDE.md`、ADR、registry。
2. 用现有 `bash bin/gac/gac-worktree.sh claim <session>` 创建**独立 worktree**；主工作区不能 commit。
3. 通过已存在的 `agent-workflow.py` 合规入口执行 `bootstrap→start --profile→claim→verify→closeout`；命令以 `--help` 实测和现行 schema 为准。
4. 提交小范围 PR，记录代码和子模块 gitlink SHA、构建 digest、migration ID、feature flag、schema compatibility；自测与独立验证分开。
5. 生产部署受 Principal/运维许可，先 snapshot 和回滚；影子/小流量；确认单 Writer；发布后采集 source/install/process SHA；退役旧 Writer 前不得并行正式写。

## 发布门禁
`check-layers`, `ssot-status`, `gac-local-gate`, 项目测试、身份/权限/数据出域负例、任务幂等和恢复 smoke。以上命令存在 GitHub 文档，但必须现场确认当前 CLI、依赖和可用性；不自行声称通过。

## 配置管理
所有静态配置有 schema、owner、approval 和版本；Secrets 不入 Git。主机 IP/端口不硬编码进 docs；机器身份沿用 Fleet-Ops SSOT；模型配置沿用 AetherForge/Magpie 权威；别制造第三份 `hosts.yaml`。
