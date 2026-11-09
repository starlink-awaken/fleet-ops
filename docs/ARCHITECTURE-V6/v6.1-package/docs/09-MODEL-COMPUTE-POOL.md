# 09｜异构模型与计算池：能力、调度、成本、回退

## 角色
- Studio B：常驻主力本地模型推理，优先长期服务；Studio A：Memory/Embedding/Rerank + 余量推理；MBP M5 Max：交互式高复杂推理与研发，按可用窗口；i9：编译测试和 CPU 并行计算；285H-02：ETL/媒体处理/轻量推理、Intel GPU/NPU 实测探索；Y7000P 4060 8G：CUDA 专项；旧 mini：推理客户端与工具 Worker。
- 不做“多机统一显存”的隐式假设；统一的是模型**服务路由与任务派发**，不是 GPU 共享内存。

## 模型路由规则
1. AetherForge 是唯一合规推理入口，omlxc 实际 local placement，Magpie 的额度/账号本身保持自己的 owner。
2. 每个 `model_capability` 必须有名称、服务端 ID、context、量化、max-concurrency、tok/s/TTFT、内存、数据准出、成本、最近健康证据、source_version 和 fallback_reason。
3. `HOME_PRIVATE/ORG_RESTRICTED` 默认只在所属域本地处理；不能因排队/超时自动云回退。允许云 fallback 必须精确预批数据分类、目标供应商、预算与日志脱敏。
4. 高风险工作选正确性与验证优先，不只看 tokens/s；上下文超长任务考虑分段、检索、快照和缓存命中，不假定硬件可无限扩展上下文。
5. 路由超时、异常费用和 OOM 必须反馈给任务系统，不能 Worker 静默切换。模型性能季度重测或重大变更后重测。

## 基准流程
定义 ≥5 类任务：简单分类、代码生成+测试、跨文件重构、检索问答、长任务多轮工具调用。每个模型测 `quality_pass_rate`, `P50/P95_latency`, `tokens_per_sec`, `memory_peak`, `cache_hit`, `cost_per_verified_outcome`, `mean_recovery_time`，并在相同任务集上比较。`MODEL-EXPERIMENT` 属设计层，未测不能标 `supported=true`。

## 8G NVIDIA 节点
优先做小参数量量化模型、视觉/语音工具、CUDA 驱动兼容验证；不要将其作为常开 70B 模型主推理。是否购买更大显存设备，只依据 6–8 周稳定真实负载、显存溢出频率与成本对比决定。
