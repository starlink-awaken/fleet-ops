# W0 只读审计蜂群指令（第一轮首选）

组织五名只读 Agent。Agent-A Source/Authority 审查 OMO Git、ADR、writer/state_root/lease；Agent-B Fleet/Network 核 `fleet-ops/inventory/hosts.toml`、小主机真实配置与 5G；Agent-C Data/Memory 核 UM870/PBS/MOS/GBrain/Vault/KOS 与备份；Agent-D Compute/Models 核 Studio/MBP/Intel/NVIDIA 的模型 API、Magpie/AetherForge；Agent-E Security/SRE 核企业 UOS 许可、家/云/实验信任边界与 HA/备份/假绿。

输出分别进入 `W0-01..09` 的**候选**交付路径；必须让所有工作在只读工具和正式允许范围内进行，不能修改 SSH known_hosts、防火墙、路由、LaunchAgent、PVE 配置、Git 或 OMO 事件。汇总者给出 `Authority map; UNKNOWN list; P0 risk; Go/Hold/No-go recommendation; 1 proposal for Principal`，不批量开启后续阶段。
