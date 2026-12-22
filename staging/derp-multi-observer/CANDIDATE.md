# DERP 多 Region 外部观察器候选包

## 目的

为现役 900、901、903、904、905、906、907 建立一个独立于单机
`derp-external-watchdog.py` 的跨 Region 外部观察面。观察器只读
`config/derp_map.toml`，逐 Region 检查 HTTPS、证书指纹和 STUN，不修改
Tailscale 控制面，不切换 Region，不执行 derper 管理动作。

## 当前结论

- **候选状态**：`READY_FOR_AUTHORIZED_WINDOW`
- **生产状态**：未部署，`tools/watchdog.sh` 中 `DERP_MULTI_ENABLE` 默认值为 `0`
- **当前验证**：2026-12-22 本机 dry-run 以当前 Fleet Ops 配置读取 7 个 Region。复核中曾出现一次 Region 903 STUN 瞬时超时，随后两次 7/7 通过，当前仍未满足“三个自然周期无失败”的启用条件。
- **Region 908**：`39.105.203.11:8443` 因长连接 reset 退役，已从 `config/derp_map.toml` 和控制面移除，不纳入观察器分母。
- **现状限制**：一次 dry-run 不能证明持续可用性，也不能替代跨故障域自然采样
- **代码入口**：`tools/derp_multi_external_watchdog.py`
- **接入点**：`tools/watchdog.sh` 的可选 `DERP_MULTI_ENABLE=1` 分支

候选源 SHA-256（2026-12-22）：

```text
93c70cca5f4fc9ae7a395263a76b1e1a9d6e5e0e7e4cd1ccc7395b51a64cc10d  tools/derp_multi_external_watchdog.py
fcdc67804a7bb1cd95b2f6f4652da5f58490709f6616930772a942c17262cd58  tools/watchdog.sh
cb302bf2af8f4574957f64de275fa2c5f23e42dbb8fe6c616447534d2917719e  config/derp_map.toml
```

## 候选组成

部署窗口中只允许把下列文件复制到一个已经存在、已经承担 Fleet Ops 看门狗职责的节点：

1. `tools/derp_multi_external_watchdog.py`
2. `config/derp_map.toml`
3. `tools/watchdog.sh` 当前版本对应的已审核副本

状态文件建议使用 `/var/lib/fleet-ops/derp-multi-external-watchdog.json`，权限为
`0600`。推送地址只从目标机已有的 `/root/.fleet-ops/push-url` 读取，绝不写入
仓库、命令行参数、日志或回执。观察器需要 Python 3.11 以上，目标机的解释器
路径必须由现场回读确认，不能假设 `/usr/bin/python3` 已满足版本要求。

## 启用前准入

部署方必须在同一窗口提供以下现场证据：

- 目标节点、维护者和备用恢复责任人已登记
- 目标节点存在可读的推送地址文件，且不回显其内容
- 观察器副本、DERP SSOT 和 `watchdog.sh` 的 SHA-256 与候选源一致
- `--dry-run --json` 在目标节点按当前配置通过 7/7，且连续三次自然采样无失败
- 目标节点的原有 heartbeat watchdog 在启用前后均能运行
- 未改变现有 ACL、DERP map 控制面、Xray、systemd、cron 或防火墙

启用动作只允许设置目标节点的运行环境变量
`DERP_MULTI_ENABLE=1`，不新增调度器。若已有调度入口不能注入该变量，候选
保持未启用，不通过复制第二份 cron 或 systemd 来绕过入口治理。

## 验收合同

启用后至少取得以下回执，才可把状态从候选提升为运行中：

1. 一个自然 watchdog 周期完成，原有 heartbeat 回执仍为成功
2. 多 Region 状态文件生成，顶层 `region_count=7` 且 `failed_regions=[]`
3. 至少连续三个自然周期通过，周期之间不能用手工补采替代
4. 在临时目录对一个 Region 注入失败，确认只产生观察器失败和告警，不阻断原有 heartbeat
5. 推送失败时状态文件仍保留失败结果，并能在下一次成功推送后发恢复通知
6. 观察器运行期间没有任何控制面写入、Region 切换或 derper 重启

## 回退合同

出现连续失败、状态文件不可写、告警通道异常扩大，或原有 heartbeat 受影响时，
维护者应先将 `DERP_MULTI_ENABLE` 恢复为 `0`，保留最后一份状态文件和日志，
再移除观察器副本。回退不得删除历史回执，不得修改 `config/derp_map.toml`，
不得撤销任何 Region，也不得复用已经消耗的控制面授权。

## 未覆盖事项

- 本候选不提供第二个 DERP 控制面或自动故障切换
- 本候选不证明供应商、ASN 或域名故障域已经消除
- 本候选不替代 900/901 同宿主风险和 Tencent/Alibaba 集中度审计
- 本候选不授予任何远端安装、网络放行、ACL 修改或生产启用权限
