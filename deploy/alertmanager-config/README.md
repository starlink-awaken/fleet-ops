# Alertmanager 路由与抑制策略脱敏快照（来自 AM API `config.original`）

- **来源**：运行中的 Alertmanager `/api/v2/status` 返回的 `config.original`（由 AM 重新序列化并展开默认公共字段）。
- **脱敏性质（安全保证）**：AM 官方已将全部 5 个 receiver 的 webhook `url:` 值替换为字面 `<secret>`，文件不含任何真实 webhook token 或密码；其余 `https://...` 均为 AM 默认公共 API 地址（telegram/pagerduty 等）与 `http_config`。CI 测试强制断言快照里不得出现任何非 `<secret>` 的 `url:` 值。
- **用途**：版本化留存路由规则（severity 路由、group_by、repeat_interval）与 inhibit_rules 抑制链，支持用 `tools/alertmanager_policy_drift.py` 只读核对当前线上策略是否发生未回仓漂移。
- **重要警示**：`<secret>` 是 AM 的脱敏占位符，**严禁直接拿本快照文件覆盖线上真实 `alertmanager.yml`**（会把真实 webhook URL 冲成 `<secret>` 导致推送全断）。恢复策略时只对照其中的 `route` / `inhibit_rules` 字段修改线上 `/opt/genesis/monitoring/alertmanager-0.28.1.linux-amd64/alertmanager.yml`，保留原有真实 URL，改前备份并用 `amtool check-config` 校验后再 reload。
