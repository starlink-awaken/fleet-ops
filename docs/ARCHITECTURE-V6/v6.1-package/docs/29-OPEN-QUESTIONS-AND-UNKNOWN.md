> **V6.1 新增阻断**：OMO BET Ledger CLI 跨工作树读数分叉、Cron registry 主机维度缺失、Studio oMLX 监管双主/重启恢复、Studio 凭据副本/认证与暴露、`bot-01` 网关和 `bot-05` PBS 角色冲突。新证据记录请读 `references/CURRENT-STATE-SOURCES-20261109.md`，不可把已提交/已合并的代码当实机修复。

# 29｜未知事实与问题清单（阻断与非阻断）

| 问题 | 当前状态 | 是否阻断写任务 | 补证方式 |
|---|---|---|---|
| M4 Pro 真实 CPU/RAM/SSD/OS/网络及当前常驻服务 | USER_REPORTED 部分 | 是 | system_profiler、launchd、Fleet、服务运行根 |
| 两台 Studio 准确型号、统一内存、SSD、各自位置 | UNKNOWN | 迁移是 | 本机只读报告/模型吞吐样本 |
| M6 型号标识、OS、开机自启及 HAOS 支持条件 | USER_REPORTED | 家庭上线是 | 本地型号查询/虚拟化 PoC |
| 235H/285H 主板/存储/网卡/散热/虚拟化支持 | USER_REPORTED | 生产安装是 | BIOS/OS/设备盘点 |
| UM870 PVE 版本、VM 序号、PBS 用途、存储剩余 | HISTORICAL | 是 | PVE 只读状态/盘阵/备份记录 |
| bot-05 是否仍担任 PBS，不可被覆盖 | HISTORICAL 冲突 | 是 | Fleet/Work-Agent live 对账 |
| OMO active writer/ledger/lease、根仓 SHA 对应 | UNKNOWN | **绝对阻断** | code/install/state 三根和运行进程对账 |
| 单位网络与企业设备常驻及UOS许可 | UNKNOWN | **绝对阻断** | 组织许可/网络政策 |
| NAS 实际盘位/冗余、14TB 盘可靠性和离线位置 | UNKNOWN | 备份上线是 | SMART/存储配置/恢复演练 |
| 新5G CPE 标准、流量、上行、CGNAT/公网入口 | USER_REPORTED | 切换是 | A/B采样 |
| MOS Neo4j/pgvector 当前物理部署和可用性 | CODE DOCUMENTED, runtime UNKNOWN | 正式迁移是 | MOS status + store/probe |
| 现有云主机数量、费用、权限与配置 | USER_REPORTED | 云改动是 | 账号方确认及只读资产对账 |
| 家庭 HA 失联真正原因 | USER_REPORTED | HA迁移是 | 日志、备份、网络/供电排查 |

**UNKNOWN 不是失败，但其对应影响范围必须保持 HOLD**。缺少事实时可以继续不相关的只读工作，不能靠猜测补齐。
