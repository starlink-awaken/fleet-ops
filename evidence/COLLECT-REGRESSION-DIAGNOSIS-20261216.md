# 他轨采集器 49 项测试失败 — 根因诊断（2026-12-16）

> 只读诊断，未做任何修复（属他轨）。结论级别：C（已确认，git 逐行证据）。

## 结论（一句话）
49 个失败全部源于提交 **`4ede145`「fix(config): 拉回中枢独有的 thresholds/collect 改动」**：
它用中枢侧的**旧版** `tools/collect.py` + `config/thresholds.toml` 覆盖了本地较新版本，
删除了 400 行（含 tailnet/relay/omlx/FLEET_EGRESS 等全部新功能），
而针对这些功能的测试（12-05~12-11 引入）仍留在仓库 ⇒ 代码与测试版本错配。

## 证据链

### 1. 回退规模（4ede145）
- `tools/collect.py`：**2846 → 2446 行**（删 400 行，`git show --stat` 显示 430 行改动）。
- `config/thresholds.toml`：同步被改。

### 2. 被删的正是测试引用的功能（`git show 4ede145 -- tools/collect.py`）
删除的函数/常量（改前有 10 处定义、当前 0 处）：
```
TAILSCALE_SOCKET_CANDIDATES / _tailscale_socket / _run_tailscale_ping / tailnet_node_alive
_vps_observer_tailnet_address / _run_vps_observer_tailnet / _vps_unreachable_reason
reach_alert_what / _is_relay_unreachable / _omlx_ceiling_verdict / _partial_probe_result
VPS_TAILNET_CONNECT_TIMEOUT / VPS_TAILNET_DEADLINE / TAILSCALE_PING_* 常量
```
这些正是 `test_collect_relay_unreachable.py`（24 失败）、`test_collect_vps_tailnet_fallback.py`
（12 失败）里 `AttributeError: module 'collect' has no attribute ...` 引用的对象。

### 3. 逐类失败 → 4ede145 对应关系
| 失败类 | 数量 | 错误样例 | 4ede145 中的对应删除 |
|---|---|---|---|
| relay_unreachable | 24 | `no attribute 'reach_alert_what'` / `tailnet_node_alive` / `_run_tailscale_ping` / `_tailscale_socket` / `KeyError: 'relay_blocked'` | 删 182 行 tailnet 段 + reach_alert_what/_is_relay_unreachable |
| vps_tailnet_fallback | 12 | `'down' != 'up'`、budget 常量断言 | 删 VPS_TAILNET_CONNECT_TIMEOUT/DEADLINE + _vps_unreachable_reason |
| omlx_ceiling | 5 | `60 != 35`、`70 not less than 42`、`None != 80.0` | thresholds.toml 删 `[omlx_machine_ceiling_gb] expect=80.0`、warn 35→60/crit 42→70 |
| collect_probe | 2 | `['-s','--'] != ['--','skip_cpu_sample']` | 删 `skip_cpu_sample` 参数与 args.append |
| derp_tcp / ssh_contract | 2 | `FLEET_EGRESS=1 not found`、`partial output` | 删 FLEET_EGRESS 逻辑 / _partial_probe_result |
| zone_outage / check_coverage / lmstudio_guard / world_observatory | 4 | 文案/标记/字段断言 | zone_outage_message 删 relay_blocked 文案等；world_observatory 为独立 mailbox 数据字段问题（见下） |

### 4. 时间线（测试早于回退，且功能曾合入主线）
- 测试引入：test_collect_relay_unreachable `546a06f` 12-11；vps_tailnet_fallback `10bdbf3` 12-10；
  omlx_ceiling `913c5b1` 12-10；probe `b6b2484` 12-05。
- 功能合入主线：`54b11f6`/`6c6a8c2`（relay-unreachable）、`d727179`（vps-tailnet-budget）、
  `22c633f`（probe-timeout-truth）等 merge。
- 回退引入：`4ede145` 12-16，晚于上述全部 ⇒ 是回归点。

### 5. 唯一非同源项
`test_world_observatory_agy.py::test_real_genesis_mailbox_reconciliation_and_fresh_process_recovery`
失败于 mailbox 里两个历史消息 JSON 字段类型不符（`to`/`task_id`/`base_revision` 应为 string、
`evidence_refs` 应为 array）——这是**测试数据/历史消息格式**问题，与 collect.py 无关，
属另一类他轨债务（世界观察台 mailbox 校验）。

## 修复方向（未执行，供他轨属主决策）
1. **首选**：把 `4ede145` 删除的功能从 `4ede145^`（父提交，2846 行版）逐函数合并回当前
   `collect.py`/`thresholds.toml`，恢复与测试的一致性。注意 4ede145 想保留的中枢独有改动
   （`swap_residue.relief_pct=50`/`relief_min_headroom_mb=256`）要一并保留，不能整文件反向覆盖。
2. 逐个跑 `test_collect_relay_unreachable.py` / `test_collect_vps_tailnet_fallback.py` /
   `test_collect_omlx_ceiling.py` / `test_collect_probe.py` 验证。
3. `world_observatory` 的 mailbox 字段问题单独处理（修数据或修校验器口径）。
4. 本次模型舰队工作未触碰上述任何文件（`collect.py`/`thresholds.toml`/`tests/`），
   49 失败与模型舰队改动无因果关系。
