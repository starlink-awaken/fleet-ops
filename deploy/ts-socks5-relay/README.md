# 控制面 SOCKS5 经云 VPS 中转（ts-socks5-relay）

> **⚠ 拓扑状态（2026-12-31 更新）**：本文描述的 SOCKS5 中转拓扑已于 2026-12-30 退役（依赖节点已切到 `192.168.77.10:17890` HTTP 控制面代理，`ts-relay-tunnel.service` 已 stop+disable）。现行权威拓扑与回滚步骤见 `docs/OPS-HANDBOOK.md` §15；下文仅作历史设计与回滚参考保留。

## 目的与适用边界

`unit-ops-01`、`unit-net-01`、`genesis-obs-01` 三台办公 Linux 宿主的 tailscaled（1.106.6）通过 SOCKS5 经云 VPS（`cloud-vps-01`，公网 IP `43.173.115.36`）访问 Tailscale 控制面与 DERP TCP 回退，避免控制面地图长轮询挂起导致 Admin `connectedToControl` 间歇掉线、VIP 被误标 `offline`。

背景实测（2026-12-25）：
- 办公网关（`192.168.77.1`，出口 `61.148.245.169`）每 ~90–150s 重置外部长期 TCP 流。直连时 Linux `tailscaled` 地图流挂起 2 分钟无 keepalive 触发 `mapresponse-timeout`。
- HTTP 代理（`HTTP_PROXY` / `HTTPS_PROXY`）在 Linux 1.106.6 上触发 `controlhttp` `proxyconnect` 的 `dnscache: unexpected hostname ... doesn't match expected "controlplane.tailscale.com"` 解析器错配。
- 改用 `ALL_PROXY=socks5://...`（SOCKS5 拨号不经 HTTP `proxyconnect` 代码路径）后规避该 bug。隧道被网关掐断时 OpenSSH 立即退出、systemd 5s 内重拉，tailscaled 地图流收到明确 EOF 在秒级完成重连，实测多节点持续 `connectedToControl=True`、`Health=[]`。
- **关键约束：DERP 必须直连、不能进 VPS SOCKS5 隧道**。`NO_PROXY` 里必须包含 `config/derp_map.toml` 全部自建 DERP IPv4 及 `fshwjw.top`（仅控制面走 SOCKS5）。若 DERP TCP 也走 SOCKS5，绕行云 VPS（`ops-01` 到 VPS RTT ~335ms）会把 DERP 延迟拉到 0.8–3 秒并拖慢 `ops-01` 上的 `doc-backup` SSH 隧道至 3–10s；排除 DERP 后实测 DERP 直连 19–20ms、`tailscale ping` 29–45ms、`doc-backup` 后端 `110–160ms`。看护脚本 `ts_socks5_tunnel_check.py` 会把该 `NO_PROXY` 缺失判为异常。

## 文件与线上路径对应

| 仓内文件 | 线上路径（机器） | 说明 |
|---|---|---|
| `ts-relay-tunnel.service` | `unit-ops-01:/etc/systemd/system/ts-relay-tunnel.service` | 开机自启的 SSH `-D` SOCKS5 隧道；同时监听 `127.0.0.1:11080` 和 LAN `192.168.77.31:11080` |
| `unit-ops-01.30-socks5-control.conf` | `unit-ops-01:/etc/systemd/system/tailscaled.service.d/30-socks5-control.conf` | `ops-01` 走本机回环 `127.0.0.1:11080`，并 `After=ts-relay-tunnel.service` 防启动竞争 |
| `unit-net-01.30-socks5-control.conf` | `unit-net-01:/etc/systemd/system/tailscaled.service.d/30-socks5-control.conf` | `net-01` 经办公 LAN 连 `ops-01` 的 `192.168.77.31:11080` |
| `genesis-obs-01.30-socks5-control.conf` | `genesis-obs-01:/etc/systemd/system/tailscaled.service.d/30-socks5-control.conf` | `obs-01` 经办公 LAN 连 `ops-01` 的 `192.168.77.31:11080` |

## 前置依赖（密钥与账号不入库）

1. **云 VPS `43.173.115.36`**：
   - 专用用户 `tsrelay`（登录 shell `/usr/sbin/nologin`）；
   - `~tsrelay/.ssh/authorized_keys` 内对应公钥行以 `restrict,port-forwarding` 开头（仅允许 TCP 端口转发，禁 shell/pty/exec），注释 `ts-relay-ops01`。
2. **`unit-ops-01` root 专用密钥**：`/root/.ssh/id_ed25519_ts_relay`（仅存在该机 root 家目录，权限 600；对应公钥注释 `ts-relay-ops01`），`/root/.ssh/known_hosts` 含 VPS `43.173.115.36` 的 `ed25519` 主机公钥。
3. **MTU 黑洞缓解（三台 Linux 均已持久化）**：`/etc/sysctl.d/99-tailscale-pmtu.conf` 内容为 `net.ipv4.tcp_mtu_probing=1`。
4. **网络可达**：`net-01` 与 `obs-01` 通过 LAN 访问 `192.168.77.31:11080`（LAN 流量不走 Tailnet ACL，且三台 tailscaled 的 `NO_PROXY` 均不含 `controlplane.tailscale.com` 但含内网/CGNAT 网段；SOCKS5 目标是控制面域名，代理本身在 LAN 上直连可达）。

## 只读巡检

`tools/ts_socks5_tunnel_check.py` 对三台依赖节点的 tailscaled 状态、`ALL_PROXY` 生效值、SOCKS5 端到端 `200` 以及 `ops-01` 隧道 systemd 状态/监听端口做只读检查（单测断言远端脚本无任何重启/写入命令），并行执行且带文件锁防重叠。

- 手动执行：`python3 tools/ts_socks5_tunnel_check.py`（`--json` 输出 JSON）。
- 定时巡检（已在操作机 `mobile-mac-01` crontab 部署 `*/5` 分钟，`--quiet --notify` 模式）：
  - 本地留痕：健康时零输出；异常时追加写入 `~/.local/log/schedulers/ts-socks5-check.log`，最新报告与每台连续失败计数写 `~/.local/state/fleet-ops/ts-socks5-check-latest.json`。
  - 告警推送（`--notify`，默认关闭、仅 cron 开启）：**连续 2 次失败**才通过 `tools/notify.py send` 发 `warn`（`--check ts-socks5:relay`，复用 `notify.py` 自带去重冷却），过滤隧道秒级重连抖动；从失败恢复健康后自动发 `notify.py resolve` 清除告警，未曾失败的健康节点不调用 `notify.py`。
  - 安全边界：不自动重启服务、不修改任何远端配置；`notify.py` 自身调用失败只写入报告 `notify_errors`，不改变检查退出码。

## 安装与回滚

> 操作 `ops-01` / `net-01` / `obs-01` 的 tailscaled 时，建议经 LAN 跳板（如 `ssh -J xiamingxing@100.124.50.75 ops@192.168.77.31`）登录，避免重启 tailscaled 断开自身的 Tailnet SSH 会话。

```bash
# 安装到 ops-01（以 ops-01 本机执行示例）：
sudo cp ts-relay-tunnel.service /etc/systemd/system/ts-relay-tunnel.service
sudo cp unit-ops-01.30-socks5-control.conf /etc/systemd/system/tailscaled.service.d/30-socks5-control.conf
sudo systemctl daemon-reload
sudo systemctl enable --now ts-relay-tunnel.service
sudo systemctl restart tailscaled

# 单独回滚某台 tailscaled 的代理配置（恢复纯直连）：
sudo rm -f /etc/systemd/system/tailscaled.service.d/30-socks5-control.conf
sudo systemctl daemon-reload
sudo systemctl restart tailscaled

# 彻底停用隧道与 VPS 账号授权：
# 1) ops-01 上执行：
sudo systemctl disable --now ts-relay-tunnel.service
# 2) 云 VPS 上执行（锁定转发账号，不影响其他服务）：
sudo usermod -L tsrelay
```
