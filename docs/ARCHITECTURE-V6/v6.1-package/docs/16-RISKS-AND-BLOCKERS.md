# 16｜风险台账：触发条件、优先级与阻断

| ID | 级别 | 风险 | 触发信号 | 处置/停止线 |
|---|---|---|---|---|
| R01 | P0 | 控制面迁移产生双 Writer | M4 迁移时旧 launcher 仍写 prod ledger | STOP、隔离旧写源，先写权 fencing |
| R02 | P0 | 单位域/企业 UOS 私自接入 | 跨网段读取企业文件或数据上云 | 不部署；先权限和数据协议 |
| R03 | P0 | 旧 2011 mini 有备份角色被重装 | Fleet / work-agent 角色冲突 | 只读对账，禁止重装 |
| R04 | P0 | OMO 原生 state 根不明 | code/install/state SHA 或路径不一致 | 禁止生产调度改动 |
| R05 | P0 | 误将 Agent 自评记忆晋升 | 没独立证据也写事实 | 拦截 Memory promotion |
| R06 | P1 | UM870 只有单主 SSD/DB | PG/WAL 无异机副本 | 隔离恢复成功前不可上关键数据 |
| R07 | P1 | Studio 知识与计算混载 | 交换、cache 争用、模型 OOM | 负载隔离，实测迁移 |
| R08 | P1 | 285H 24G 虚拟化过量 | swap/OOM/无余量 | 限额/预留、负载基准 |
| R09 | P1 | 工作负载热量和电力过载 | 机柜过热/硬盘 SMART 告警 | 降载、改善风道、UPS |
| R10 | P1 | 5G CPE 号称1G实际不稳定 | 高抖动/CGNAT/丢包 | 旧设备保留，AB test 再迁 |
| R11 | P1 | 家庭 HA 失联影响自动化 | 频繁断联/云依赖 | 不盲目刷机，恢复后决定 |
| R12 | P1 | 云代理/模型出口泄露敏感数据 | 无数据出域分类或密钥泄露 | 默认拒绝、完整审计 |
| R13 | P1 | 假绿/旧仪表盘数据 | 源未刷新而汇总时间更新 | freshness gate 严格 UNKNOWN |
| R14 | P2 | 大量老 Bot 低质量高能耗 | 每成果人审/电费上升 | 先 2 台 canary，再扩张 |
| R15 | P2 | 缺统一版本/服务注册 | 同名服务多安装位 | source/install/process SHA 对账 |
| R16 | P2 | 技术选型膨胀 | 新 Task DB/Kafka/K8s 与原仓重复 | 必须论证不可替代消费者 |
| R17 | P2 | 旧白皮书中的 hardware 方案漂移 | 文档仍写 13500HX / Studio 家庭 | 标 superseded 并加指针，先 ADR |
| R18 | P1 | 数据备份不可恢复 | 只有快照没有 PG 一致性检查 | 必须隔离恢复演练 |

负责人和验收任务映射见 `contracts/risks.json`。出现 P0 立即暂停可能产生副作用的任务并记录 evidence；不得自动关闭安全风险。
