# MBP 主 Prometheus 告警规则版本化快照（SSOT 恢复基线）

- **线上加载路径**：`/Users/xiamingxing/monitoring/prometheus-fleet/rules/*.rules.yml`（见 `prometheus.yml` 的 `rule_files`，只匹配 `*.rules.yml`；目录里的 `*.bak` 不会被加载）。
- **本目录用途**：把原先仅存于 MBP 本地磁盘的 4 个告警规则文件纳入 git 版本管理与备份（每次热改线上规则未回仓时可发现并回滚/恢复）。
- **只读漂移核对**：`python3 tools/prometheus_rules_drift.py`（默认比对线上目录；`--rules-dir` 可指定其它目录）。一致退出码 0，哈希不一致 / 缺文件 / 多出 `.rules.yml` 文件均退出码 1。
- **回写线上纪律**（勿直接手改不留备份）：
  1. 覆盖前备份线上目录（或执行 `tools/fleet-change-log.sh snapshot prometheus-rules`）；
  2. 将对应 `.rules.yml` 复制到线上 `rules/`（权限 0644）；
  3. 向 Prometheus 进程发 `SIGHUP` 热重载（本实例未启用 `--web.enable-lifecycle`，`/-/reload` HTTP 端点不可用）；
  4. 查 `GET /api/v1/status/runtimeinfo` 确认 `reloadConfigSuccess=True` 与 `/api/v1/rules` 组数正常，再登记 `fleet-change-log.sh record prometheus-rules ...`。
