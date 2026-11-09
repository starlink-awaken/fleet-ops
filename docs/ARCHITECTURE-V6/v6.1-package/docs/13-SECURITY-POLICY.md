# 13｜安全、合规、权限、凭据与 Harness 禁令

## 主权与信任原则
1. Principal 独占目标、高风险写动作、跨域数据、云模型外发、生产部署和最后的价值判定。系统可提示申请，不可代签。
2. 单位个人实验网不等同单位授权信息系统。接入 UOS、单位网络和办公数据必须依该组织规定获批；未获批状态**只读概念设计，不做实际接入**。
3. 数据分级和最小权限跨越任何工具/模型；家庭 IoT 事件不默认许可远程执行；云主机不是全网 VPN 可信管理员。
4. Secrets 在系统 Keychain/Vault/受管私有存储，仓库只保存引用 ID，不打印明文、不出现在 Zip、CI 日志与 Agent memory。
5. 远程管理通过强身份、细粒度网络/主机 ACL、最少开放端口，个人服务不得绕过网络管理员安全策略。

## 永久禁令
- 不使用 `danger-full-access`、`--yolo`、`approval_policy=never` 等绕过审查模式；不得把“Goal 模式”理解为无限授权。
- 禁止 `curl | sh` 远程盲装、未知脚本改生产、自动 `rm -rf`、清空硬盘、格式化盘、自动改路由/防火墙、自动分配静态 IP、自动发信/付款/发布、自动 merge。
- 禁止跨域复制 Secret、私有家庭数据、企业资料；禁止测试环境复用 PROD 凭据或真实通知通道。
- 不准新建第二个 OMO Task DB/Writer、同步覆盖现有 Magpie config、修改正式 `fleet-ops` inventory 而不经相应仓库约束。
- 不用自己的评测给自己授权，也不因“系统承诺能完成”而跳过证据与回滚。

## Harness 强制字段
`task_id`, `principal_approval_ref`, `allowed_tools`, `allowed_paths`, `network_egress`, `data_class`, `environment`, `time_limit`, `cost_limit`, `write_owner`, `lease_ref`, `model_policy`, `evidence_sink`, `verifier`, `rollback_ref`, `stop_conditions`。缺任一关键字段，进入 `HOLD`，不得执行生产写入。

## 秘钥轮换
部署前登记密钥 owner、范围、有效期、撤销方式；在许可的凭据存储中生成，配置文件只指向引用；撤销或泄露立刻停相关能力，保留不含秘密的审计记录。
