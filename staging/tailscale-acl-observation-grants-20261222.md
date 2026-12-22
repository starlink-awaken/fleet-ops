# ACL 提案：放行 unit-ops-01 访问观测服务 VIP（2026-12-22）

> 状态：**提案（P）**，未在 Tailscale 管理台应用。控制面写操作须 owner 授权后执行。
> 依据：`config/tailscale-acl-applied-20261221.json` 与 unit-ops-02(LXC 100) netmap 实测。

## 一、问题（C）

从 `unit-ops-01`（100.111.221.105，tag:ops）探测观测服务 VIP 时，6 个端口全部超时：

| VIP | 端口 | 服务 | unit-ops-01 实测 | MBP 实测 |
|---|---|---|---|---|
| 100.96.80.6 | 9090 | genesis-prometheus | TimeoutError | 200/401 |
| 100.107.228.14 | 3000 | genesis-grafana | TimeoutError | 200 |
| 100.75.140.191 | 9093 | genesis-alertmanager | TimeoutError | 401 |
| 100.122.55.191 | 3100 | genesis-loki | TimeoutError | 404 |
| 100.93.186.188 | 9099 | genesis-alert-sink | TimeoutError | 404 |
| 100.108.26.53 | 22 | unit-ops-02 节点本身 | **OPEN** | — |

节点本身 TCP 22 通 ⇒ 不是节点离线/链路问题，是**服务 VIP 的 ACL 端口过滤**。

## 二、根因（C）

unit-ops-02 的 netmap `PacketFilterRules[5]` 放行源组访问 5 个观测端口，源 IP 列表含
`100.106.3.109`(unit-mac-04)、`100.120.125.119`(fleet-svc-b) 等，**不含 `100.111.221.105`(unit-ops-01)**。

对应 ACL 快照 `config/tailscale-acl-applied-20261221.json` 的 5 条 grant（索引 55/56/57/58/60）：

```json
{"src": ["autogroup:admin", "tag:hub", "host:mbp-node", "host:unit-mac-04-node", "tag:genesis-svc"],
 "dst": ["svc:genesis-prometheus"], "ip": ["tcp:9090"]}
```

`unit-ops-01` 的 tags = `['tag:ops']`，不在上述 src 中 ⇒ SYN 被静默丢弃（Operation timed out，无 RST）。

## 三、精确修改（最小权限）

在以下 5 条 grant 的 `src` 数组末尾**追加** `host:unit-ops-01-node`（ACL hosts 已定义该别名 = 100.111.221.105）：

| grant 索引 | dst | ip |
|---|---|---|
| 55 | `svc:genesis-prometheus` | `tcp:9090` |
| 56 | `svc:genesis-grafana` | `tcp:3000` |
| 57 | `svc:genesis-alertmanager` | `tcp:9093` |
| 58 | `svc:genesis-loki` | `tcp:3100` |
| 60 | `svc:genesis-alert-sink` | `tcp:9099` |

不新增 grant、不改 dst/ip、不扩大到整个 tag:ops 组——只放行这一台运维节点。

## 四、验证（应用后）

```bash
# 从 unit-ops-01（经 LAN 跳板）
for p in "100.96.80.6 9090" "100.107.228.14 3000" "100.75.140.191 9093" \
         "100.122.55.191 3100" "100.93.186.188 9099"; do
  set -- $p; nc -z -W 3 "$1" "$2" && echo "$1:$2 OPEN" || echo "$1:$2 CLOSED"
done
```

预期：5/5 OPEN；同时 `anycast_http_probe.py` 在 unit-ops-01 上从 14/20 恢复到 20/20。

## 五、回滚

从上述 5 条 grant 的 `src` 中移除 `host:unit-ops-01-node` 并重新应用即可。

## 六、备注

- 本修改只影响 ACL 策略源清单，**不自动生效**；须 owner 在 Tailscale 管理台应用后才会下发 netmap。
- 应用后各节点 netmap 刷新可能需要数分钟；若 unit-ops-01 仍不通，核对 `PacketFilterRules[5]` 的 src 是否含 100.111.221.105。
- 这是 selfcheck 台账 §九「观测受限 36/60」中一条可消除的观测盲区。

## 七、应用回执（2026-12-22，C）

owner 授权后已应用到 Tailscale 控制面：

- `POST /api/v2/tailnet/-/acl` → `200`；随后 `GET` 回读对比本次 POST 前后：79 条 grant 中**仅 5 处变化**，每处只在 `src` 末尾追加 `host:unit-ops-01-node`（索引 55/56/57/58/60），dst/ip 与 grant 总数均未变。
- 应用后 ACL 全量快照落盘 `config/tailscale-acl-applied-20261222.json`（与 `20261221` 快照相比还含他轨期间已生效的 derpMap/autoApprovers/ssh 及 9 条其他 grant 变更，均非本提案所改，未触碰）。
- 从 `unit-ops-01`（经 `fleet-svc-b` LAN 跳板）实测 5 个观测 VIP：`100.96.80.6:9090 OPEN`、`100.107.228.14:3000 OPEN`、`100.75.140.191:9093 OPEN`、`100.122.55.191:3100 OPEN`、`100.93.186.188:9099 OPEN`（5/5）。
- `unit-ops-01` 上 `anycast_http_probe.py --check` 由 14/20 恢复到 **20/20**（首轮 `svc:omlx-studio-01` 瞬时抖动，复测 20/20 全 alive）。
- 回滚仍按第五节：从这 5 条 grant 的 `src` 移除 `host:unit-ops-01-node` 后重新应用。

## 2026-12-22 21:31 CST 追加复核

本机通过 Tailnet SSH 进入 `unit-ops-01` 重新复核，5 个观测 VIP 均为 TCP `OPEN`。
使用 `curl --resolve` 保留 Tailscale Service Host 路由后，HTTP 结果为：
Prometheus `401`、Grafana `302`、Alertmanager `401`、Loki `404`、alert-sink `404`。
这些状态均来自后端应用，证明网络和 ACL 路径已恢复。

`unit-ops-01` 直接解析 `*.starling-lungfish.ts.net` 失败，但这属于 DNS 接线问题，
不构成新增 ACL 需求。该提案的 5 条 grant 已生效，后续不得重复提交；当前状态应视为
`APPLIED_AND_RECHECKED`。

## DNS 后续项

`unit-ops-01` 的只读回读显示 `Tailscale DNS: disabled`，系统 resolver 使用
`192.168.77.1`，MagicDNS 虽已在 tailnet 开启，但本机没有接收 Tailscale DNS resolver。
因此 FQDN 解析失败的根因在节点 DNS 接线，不在 ACL。候选修复为在该节点执行
`tailscale set --accept-dns=true`，这属于节点 DNS 配置变更，需要单独维护窗口和回退确认，
本轮未执行。

## 2026-12-22 21:36 CST DNS 修复回执

已在 `unit-ops-01` 使用节点既有 `ops` 维护入口执行：

```bash
sudo tailscale set --accept-dns=true
```

回读显示 `Tailscale DNS: enabled`，`tailscale0` 已使用
`100.100.100.100` 和 `fd7a:115c:a1e0::53`，5 个 `*.starling-lungfish.ts.net`
服务域名均已解析。按 FQDN 访问结果保持为 Prometheus `401`、Grafana `302`、
Alertmanager `401`、Loki `404`、alert-sink `404`。

最终结论：服务 grants 已生效，DNS 已修复，当前不需要继续修改 ACL。回退命令为：

```bash
sudo tailscale set --accept-dns=false
```
