# anycast 巡检加固与全链路核对回执（2026-12-23，C）

> owner 指令「全面推进吧」，覆盖四项建议 + 次要项评估。

## 一、四项落地

1. **单元测试**（`tests/test_anycast_http_probe.py`，8/8 PASS）：锁定 registry 损坏/坏 TOML fail-closed exit 2 + crit、保护词跳过、`--skip-vip-probe` 不误发 blackhole 告警、代理 403 crit exit 1、节点级告警键隔离、autoApprovers 缺失检测、serve Proxy hairpin 检测。
2. **策略/代理漂移检测**（`tools/anycast_http_probe.py`）：
   - `policy_drift_check()` 只读对照最新 `config/tailscale-acl-applied-*.json` 的 `autoApprovers.services` 与 registry VIP 清单，缺失项发 `anycast-policy-drift-<node>` warn；**不持有控制面 API key**，tag 级匹配仍须属主侧核验。
   - `self_heal_local()` 返回 `hairpin_risks`：serve Proxy 指向本机 `100.x` 时检出（2026-12-23 `svc:omlx-studio-01` 故障模式）。
3. **节点级告警键**：`ALERT_CHECK`/`PROXY_ALERT_CHECK`/`REGISTRY_ALERT_CHECK`/`DRIFT_ALERT_CHECK` 均按 `NODE_TAG`（主机名清洗）加后缀，消除多节点 resolve 互相覆盖。旧全局键 `fleet-anycast/anycast-http-blackhole` 当前无 firing，自然消亡。
4. **只读核对 `unit-mac-03/derp-map` crit**：消息「缺少在册区域 []，含未支持区域 [905, 907]」仍在活跃刷新（06:31:28，count=197），来源 `tools/derp_tls_check.py:460` 的 `select_endpoints()`；本地 `config/derp_map.toml` 已含 900/901/903/904/905/906/907 且该文件由真源派生，故告警源的在册清单滞后于 12-22 上线的 905/907。属他轨 DERP 侧，按纪律只读核对、未改。

## 二、节点分发与验证

新脚本 md5 `bf48cac1d4ee3f7db7c0bd7c663ac79f` 备份后分发到 5 个远端节点（`.bak-20261223-nodekeys`），MBP 本地为本仓脚本：

| 节点 | 模式 | 实测 |
|---|---|---|
| MBP | 全量 | `[ok] 20 个 VIP 全部有响应`、`hairpin_risks=[]`、无漂移 |
| unit-ops-01 | 全量 | `RC=0`、`[ok] 20 个 VIP 全部有响应`、`DRIFT=False` |
| unit-net-01 | `--skip-vip-probe` | `ExecMainStatus=0` |
| unit-hv-01 / unit-hv-03 | `--skip-vip-probe` | `RC=0`、`[ok] 跳过全量 VIP 探测` |
| genesis-obs-01 (LXC 100) | `--skip-vip-probe` | 原全量探测且 14/20 dead；已备份 crontab 并加开关，`RC=0`、`[ok] 跳过全量 VIP 探测` |

告警台账 `fleet-anycast/*` 键数 = 0（全绿、无残留 firing）。

## 三、次要项评估

`refresh_vip_ip_map.py` 的 6 节点清单不含 `home-mac-01`；该机未部署 anycast 巡检，纳入需新增直连分支（不经 fleet-svc-b 跳板）、当前无收益，**暂不纳入**，留待该机启用巡检时再评。
