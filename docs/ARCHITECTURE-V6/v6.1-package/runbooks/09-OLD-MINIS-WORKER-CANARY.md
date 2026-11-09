# RUNBOOK 09｜2011 老 Mac mini Bot 节点纳管

1. 先核各机 Fleet ID、OS、SSD/SMART、温度、供电、当前服务/PBS角色；发现备份节点必须保留，不计入可重装 Bot 池。
2. 选 1–2 台低风险执行 Worker，角色为可迁移 Agent；逐台一个并发试运行，限制 CPU/RAM、工具/文件白名单、网络出口。
3. Node 注册 Fleet；Worker 能力注册 Agora/Work-Agent 薄适配，只有经 OMO 原生 admission + lease 才能执行正式任务。
4. Canary 任务选只读研究、合成文件处理；测试错误身份、租约过期、网络中断与恢复；经验同步到 MOS/受管资料而不是只存本机。
5. 按一周任务质量、失败恢复、温度、功耗和存储压力决定是否开放其他节点。老机可被替换，技能不随机器消失。
