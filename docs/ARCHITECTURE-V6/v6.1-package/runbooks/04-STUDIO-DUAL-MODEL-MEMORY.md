# RUNBOOK 04｜双 Studio 服务迁移与本地模型路由

- W0 先核两机 `Chip/RAM/SSD/OS/网络`，区分 Studio A/B 的物理身份，不默认两台完全同型号。
- Studio A 只承载 MOS/GBrain/Kairon **计算与 API** 以及 embedding/rerank/上下文缓存；真正事实/文档以 MOS registry/Vault/OMO/知识 owner 为权威。复制数据必须有校验与留存策略。
- Studio B 作为模型主力，沿用 AetherForge facade/omlxc placement，所有客户端从 BOS route；Magpie 凭据和额度配置独立。
- 为模型建立基准：质量、Tokens/s、TTFT、上下文、内存峰值、排队、失败和费率；对数据限制和云回退做负例。
- 先 shadow/备机 endpoint，再逐流量切换；模型“端口存活”不代表能回答。失败时可主动排队/返回 unavailable，不默认云外发。
