# 23｜事实证据、来源时间与假绿防治

## 事实四元
每项断言具备 `claim`, `evidence_level`, `source_ref`, `observed_at`; 对 runtime 还需要 `node_identity`, `code_sha`, `install_sha`, `process_identity`, `data_freshness`, `verifier`。

证据等级：`DOCUMENTED`（当前源码/正式契约）、`USER_REPORTED`（当前购买/计划）、`HISTORICAL`（旧快照）、`PROPOSED`（设计）、`UNKNOWN`（缺访问/无法证实）、`VERIFIED`（实测当前事实）。

## 重要的不同真相
- 本包文件存在 ≠ 设备可达、VM 已开、服务可用。
- HTTP 200 ≠ 推理真实成功；模型可用要检查实际返回、上下文与资源占用。
- CI 通过 ≠ 生产进程运行该 SHA；需实测服务启动命令和 install_root。
- 源上游 stale ≠ “采集器今天执行了”就变 healthy。
- PVE snapshot exists ≠ DB restore successful。
- `WorkerComplete` ≠ 独立核验 ≠ Principal 采纳。

## W0 输出最低要求
Repo/Runtime/Node/Writer/Lease/Data/Memory/Model/Network/Storage 10 张对账表；每表标 `observed_at`、证据、冲突与未知风险；有冲突时必须明确批准选择或进一步只读验证，不得“自行合理推断并执行”。
