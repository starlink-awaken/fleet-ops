# 11｜观测、SLO、故障等级和运营机制

沿用 Fleet-Ops：`inventory/hosts.toml` 是资产源，采集/健康不重复建数据库。235H 作为独立观测节点优先，但其日志也需异机持久化/轮换；云上小探针可只读检查 hub 的外部可达性，不能取得内网读写能力。

## 指标五类
- 机器：温度、CPU/RAM/swap、磁盘 SMART/wear、存储容量/IO、网络/UPS、近 24h 重启、风扇异常。
- 服务：ready vs live、端点时间戳、版本 SHA、进程启动方式、依赖健康、应用错误率/P95。
- 任务：pending/claimed/running/evidence_pending/unknown、lease 过期、reclaim、队列滞留、重复幂等命中。
- 知识：源更新时间 vs 索引更新时间、索引滞后、召回质量、失效/遗忘传播、引用覆盖。
- 价值/成本：经 HumanVerdict 的 VVD、模型成本、云流量、电力、人工审查成本、误报和未授权副作用数。

## 事实状态
`HEALTHY` 必须来自具有 `observed_at/source/verified_healthy` 的当前证据；`STALE` 是上游无新数据、即使 publisher 版本更新；`UNKNOWN` 表示缺监控；`DEGRADED` 表示部分能力；`FAILED` 表示证据显示不可用。绝不“探针未跑=零错误/绿色”。

## 初期 SLO 目标（非现时达成）
| 服务/功能 | 初期目标 | 测试方法 |
|---|---|---|
| LAB 控制面 | 每 30 天 99% 可达 | 外部+内部不同来源探针 |
| 正式任务可追溯 | 100% 进入原生 ledger | Run ID 对账 |
| 高危未授权副作用 | 0 | 注入负例+审计 |
| 任务重复外部效果 | 0 | 同幂等键+超时反例 |
| 核心备份可恢复 | 季度演练100%关键目标 | 实际隔离 restore |
| 家庭关键自动化断网可用 | 离线演练通过 | 断掉 LAB 后验证本地回路 |
| 核心数据 RPO/RTO | 候选 1h/4h | Restore time + source seq 证明 |

## 事件等级
SEV1：权限/跨域泄露、双 Writer、数据不可恢复、不可控外部动作；立即 STOP 并隔离。SEV2：任务大量卡住/生产部分不可用；暂停相关写任务、保留证据。SEV3：延迟、容量/热问题；可排期解决。SEV4：文档和优化候选。
