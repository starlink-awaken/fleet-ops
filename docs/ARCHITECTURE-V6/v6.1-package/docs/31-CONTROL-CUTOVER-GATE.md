# 31｜G0-CONTROL-READY：M4 Pro 唯一控制面迁移硬门禁

## 适用范围
现有控制面的主控落位与 OMO writer 切换。不是“软件装成功即可上生产”。任何一项 UNKNOWN = HOLD；具体执行需真实 Principal 批准、当前 OMO 原生 claim/lease/fence。

| 门禁 | 必备证据 | 负例测试 | 没通过怎么办 |
|---|---|---|---|
| G0-A 三根权威与实时安装 | code/install/state root、process SHA、service owner、当前 OMO ledger seq、旧/新节点 | code SHA=新而 install SHA=旧时不得宣称新功能在跑 | 保留旧 writer；只运行 shadow |
| G0-B Ledger 与 Cron 一致 | 两个工作树 BET 读数可解释并收敛；crontab/launchd host scope、任务实例表 | 同一 job 在不同机器注册应正确区分；双 scheduler 注入应报错 | 先修治理债，不切主控 |
| G0-C 任务生命周期可恢复 | 原生 ack/lease/fence/step/receipt 的静态与动态证据；异机备份及恢复见证 | 迟到提交、失效租约、重发外部副作用拒绝 | 不进入生产 write |
| G0-D 网络与独立监控 | 旧/新机跨域最小路径、网关/中继可达、真正运行的监控主机/外部告警 | 单一 DERP 中断/断 CPE/默认路由被抢时仍能告警 | 先补网络/观测冗余 |
| G0-E 模型与 Studio 可用性 | two Studio 的服务身份、认证、负载、监督者、自恢复、key scope、端口曝光 | 端口假服务、401 假红、无 headless gui、重启后 30min 不可用 | 修 Studio 后再作为依赖 |
| G0-F 数据边界与回滚 | 是否持有企业域数据、凭据引用、恢复记录、旧 writer fencing、用户批准单 | 两端都写、跨域出云、回退重放时必须拒绝 | HOLD + 写明确风险 |

## 切换推荐顺序
1. W0 只读 6 轨审计，与既有 Fleet/Work-Agent/OMO Issue 和 ADR 去重。
2. 先让 **现有** Fleet 监控和备用探针具备自证的 freshness；若 235H 已上机，可经批准迁移观测，不要求它在 W0 被装好。
3. 以现有原生治理流程修复 BET/cron 的可证明权威分裂；不改新 Task DB。
4. Studio 双节点补观测/缓解暴露、验无头自启并产生 recovery evidence。
5. M4 Pro 单独部署可撤销只读/影子实例，检查现有实时 state root/复制约束。
6. 维护窗口旧 writer 停止、fence & snapshot、启新 writer；严格单向恢复，绝不双写。
7. 先跑只有低风险公开资料的真实 Golden Slice，再增加任务并发；恢复后持续监控。

> `W1-05` 改为依赖 `W1-09/W1-11/W1-12`，而不是仅把 UM870 新数据库当迁移前提。UM870 的领域数据库与原生 OMO ledger 是两个权威面。
