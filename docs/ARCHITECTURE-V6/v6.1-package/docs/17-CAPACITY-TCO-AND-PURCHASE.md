# 17｜容量、成本、能耗、采购决策

## 容量流程（先监控，再决定）
1. 收集每台 `7d/30d CPU P95, mem peak, swap, diskIO P95, SSD wear, thermal throttle, network P95, failed jobs, useful outcomes`。
2. 分配 CPU/RAM 限额；PROD 数据库优先保证 Page Cache 与持续 WAL 吞吐，VM 不做 100% 内存 overcommit。
3. 建立每日备份增长表：**有效保护容量 ≠ 所有硬盘标称容量之和**；算上文件版本、加密、归档副本和恢复空间。
4. i9 的 32GB/512GB 对大构建可能偏紧，但先记录 peak RAM 和构建 cache；低端主机数量已较多，除真实压力外不新增同型机器。
5. Studio 评估峰值模型、KV Cache、并发，而非只看总统一内存；Y7000P CUDA 8GB 只作定向任务。

## 成本公式
`CostPerVerifiedEpisode = (云模型费用 + VPS/流量 + 估计电费 + 可归因硬件摊销 + 人工复核成本) / 经用户批准的有效 Episode 数`。没有 HumanVerdict 不纳入分母。

## 采购阈值（建议）
- 计算：连续 4 周 `P95 queue wait` 高于目标、现有节点 P95 资源长期 >80%，性能优化及非高峰调度后仍不能达标，再提出扩容。
- 存储：剩余可靠可恢复空间低于 20%，预测 90 日耗尽，并有真实备份策略，再讨论单位 NAS/PBS 或额外 SSD。
- 网络：跨节点大文件占用超过 1GbE 带宽稳定瓶颈，且源/目标均支持更高速度，考虑 2.5GbE。
- UPS：关键设备可验证重启恢复、网络、电力数据符合需求前优先于新增计算机。
- GPU：CUDA 长期显存失败或吞吐瓶颈有任务价值数据支持后，才评估独立 NVIDIA 工作站/云 GPU。

禁止用历史电价/理论 TDP 当成实时成本结论；计价、功耗、电费和负载记录需标 observed_at。
