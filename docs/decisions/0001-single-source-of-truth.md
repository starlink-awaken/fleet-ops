# ADR-0001 机器清单只有一份,其余全部生成

状态:采纳(2026-10-23)

## 背景
同一台机器在 fleet.yaml、aictl `nodes`、machine-anchors.json、ops_config.json 四处各有登记,叫法 2–4 种;Studio 与 muse 在多数清单里根本不存在。清单腐烂是 fleet 巡检"误注释 Host 后静默失败 3 天"一类事故的温床。

## 决定
`inventory/hosts.toml` 是唯一清单。ssh 配置片段、Ansible 清单、看板节点 JSON 由 `tools/inventory_gen.py` 生成并提交入仓;`--check` 在 CI 和测试里保证两者同步。校验器拒绝:重名/别名冲突、跳板不存在、多级跳转、第二个 lab-gw、IPv6 字面量。

## 后果
- 加机器只改一处。旧叫法保留为 aliases,由生成器输出,不丢兼容。
- 现有 4 份清单需逐步改为从本清单生成,迁移期间以本清单为准。
- 选 TOML:Python 3.11+ 标准库可读,无第三方依赖,允许写注释。
