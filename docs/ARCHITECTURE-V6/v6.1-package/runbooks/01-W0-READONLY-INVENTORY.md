# RUNBOOK 01｜W0 全网只读盘点（不自行连接未知目标）

**前置**：具有数据/设备访问许可；不得通过 SSH 暴力猜目标，也不得扫描企业网。先读真实 Fleet-Ops inventory 后逐台确定已授权 host ID。

1. 在本包 `python3 scripts/validate_bundle.py`；`python3 scripts/plan_next.py --wave W0`。
2. 在每台**已获准**的目标主机本地执行 `bash scripts/collect-host-readonly.sh`；标准输出留本地受控工作区，不能将主机名/IP/用户名/密钥上传公共仓库。
3. 在已存在的 OMO 仓库现场，按照其 `AGENTS.md` 核 Git/Submodule SHA 与 `python3 bin/lib/repo_root.py --json`；服务加载的 `install_root` 和 `state_root` 需通过实际进程环境补证。
4. 在 Fleet-Ops 仓库**只读查看** `inventory/hosts.toml`，核对当前生效的 `generated/INVENTORY.md`；不能本包硬编码地址。
5. 查看 PVE/PG/PBS 的当前 VM/存储/备份计划、日志（视账号许可）；标 `observed_at`、命令、退出状态、脱敏原始输出 hash。
6. 对同一物理机多服务身份进行分层：硬件→OS→进程→安装 SHA→Ledger/DB→Task/Lease→外部端口。避免只看 SSH ping 即说正常。
7. W0-10 合并为 `VERIFIED/DOCUMENTED/USER_REPORTED/HISTORICAL/UNKNOWN/CONFLICT` 和 Principal 所需的一个决策。

### 成功标准
全部拟改变节点的配置都有现场证据；所有关键 Writer 的归属清楚；未访问的主机保持 UNKNOWN；没有生产写动作。
