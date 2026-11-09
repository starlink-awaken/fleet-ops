# 交付包使用与贡献契约

1. 本包是架构提案包，不是可直接运行的生产 Terraform/Ansible/Firewalld/SQL Migration；不要把其 candidate config 当事实推送。
2. 正式代码改动走 root `AGENTS.md/GOVERNANCE.md` 所要求的受管 worktree、原生 workflow 与 PR；本包不能授权绕过。
3. 文档状态标识严格区分 DOCUMENTED/USER_REPORTED/HISTORICAL/PROPOSED/UNKNOWN/VERIFIED。写新文档时保留来源、时间与事实 owner。
4. 修改部署设计、role 或 DAG 时同步更新对应 `docs/`、`contracts/` 与 `workpacks/`，运行 `scripts/run_offline_checks.sh`。
5. 不向本包提交真实 IP、个人邮箱/电话号码、企业资料、SSH key、token、API secret、用户医疗/金融敏感数据及受限日志原文。
6. W0 结束后应按当前运行态创建**被批准的正式 ADR/WorkPacket**，不要继续用这个 ZIP 作为长久的第二主权工作目录。
