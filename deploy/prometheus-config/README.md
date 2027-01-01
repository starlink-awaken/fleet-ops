# MBP 主 Prometheus 抓取配置版本化快照（脱敏安全检查通过）

- **线上路径**：`/Users/xiamingxing/monitoring/prometheus-fleet/prometheus.yml`（`prometheus --config.file=...`）。
- **凭据安全（已验证）**：全部 3 处 `basic_auth` 均使用 `password_file` 文件引用，无任何明文字面 `password` / `bearer_token`；有测试强制防明文回潮。注意该文件含 tailnet/LAN IP 与 job 路径属内部拓扑信息，回写线上时切勿从公网分支拉来路不明版本覆盖。
- **只读核对**：`python3 tools/prometheus_rules_drift.py --include-config`（同时核对 `deploy/prometheus-rules/*.rules.yml` 与 `deploy/prometheus-config/prometheus.yml` 和线上文件的 SHA-256 是否一致）。
- **回写线上纪律**：覆盖前先 `tools/fleet-change-log.sh snapshot prometheus` 备份线上配置；覆盖后先向 Prometheus 进程发 `SIGHUP`（本实例未启用 `--web.enable-lifecycle`），再查 `/api/v1/status/runtimeinfo` 的 `reloadConfigSuccess=True` 与 `/api/v1/status/config` 确认加载成功，最后登记 `fleet-change-log.sh record prometheus` 台账。
