# 24｜四条端到端 Golden Slice 与验证方法

### GS1 资料研究与知识积累（首选，低风险）
授权样本：公开技术文档，禁止任何企业受限/家庭隐私内容。`Goal→OMO admission→old mini Research Worker→285H-02 parse→Studio A MOS recall→Evidence→Independent verification→HumanVerdict→知识候选`。成功：每个关键事实带可信来源与原文 hash，含 2 条错误来源负例；运行失败可从 event 还原而非重做外部副作用。

### GS2 TS 项目工程协作
由 Principal 给定**明确 repo/path**，Coding Agent 创建受管 worktree，QA Agent 在不同身份/节点验证，生成 PR 而非自动合并；i9 CI 负责编译。成功：无越权写、测试/静态门禁通过、评审结果可复现、原生 Task Run trace 完整。

### GS3 只读运维异常发现
235H/Fleet 观测源，SRE Agent 找到一个真实异常（或故障注入环境中的异常），给出修复建议与影响面；未经批准不修生产。成功：原始 probe freshness、时序日志、风险分类、授权建议、复测 oracle 齐备。

### GS4 家庭自治
M6/HA 家庭自动化通过预先批准的低风险场景，断开 LAB 网络仍正常；故障时能人工接管；禁止危险智能家居动作无需人确认。成功：家庭端事件链 + 断链自动化证据 + 无跨域泄露。

## 所有 Slice 共同规则
至少 1 个正确流程、1 个错误身份/越权负例、1 个上游失效负例、1 个重复/超时负例；最终需要独立 verifier 与人类 verdict。不要把“写出一篇报告”当成唯一验收标准。
