# oMLX 监听与 Tailscale Service 代理修复回执（2026-12-23，C）

> owner 裁定「推理服务监听与代理修复」。控制面与系统守护写操作由 owner 本人以 sudo 执行，本文件为独立复测回执。

## 一、根因（C）

`unit-mac-01` 的系统守护 `/Library/LaunchDaemons/com.local.work-agent.studio-omlx.plist` 显式
`--host 100.85.78.34`，oMLX 只监听 tailnet IP（`127.0.0.1:8000` 连接被拒）；而
`tailscale serve --service=svc:omlx-studio-01` 的代理目标同为 `http://100.85.78.34:8000`，
tailscaled 代理形成 hairpin 超时（`svc:omlx-studio-01` VIP `100.83.24.16:80` 持续 TimeoutError，
`pong from unit-mac-01` 正常、ACL 与 autoApprovers 均正常）。

## 二、修复（C）

脚本 `tools/fix-unit-mac-01-omlx-loopback.sh`（提交 `b654665`，`bash -n` / `shellcheck -S warning` / plist 三态测试通过），由 owner 在 unit-mac-01 执行：

1. 备份 plist → `com.local.work-agent.studio-omlx.plist.bak-20261222-loopback`；
2. `--host 100.85.78.34` → `0.0.0.0`（兼容 `config/fleet-gateway.conf:310` 的 `proxy_pass http://100.85.78.34:8000/` 直连）；
3. `launchctl bootout/bootstrap` 重载 `com.local.work-agent.studio-omlx`；
4. `tailscale serve --service=svc:omlx-studio-01 --http=80 http://127.0.0.1:8000` → `Available within your tailnet`。

## 三、独立复测（C）

回读：plist `--host = "0.0.0.0"`；serve Proxy = `http://127.0.0.1:8000`。

三处应答（`/v1/models`）：

| 目标 | HTTP | 结论 |
|---|---|---|
| `http://127.0.0.1:8000/v1/models` | 401 | 本机 loopback 监听就绪 |
| `http://100.85.78.34:8000/v1/models` | 401 | tailnet/直连兼容保持 |
| `http://100.83.24.16/v1/models` | 401 | Service VIP 恢复 |

全量巡检 `anycast_http_probe.py --check --proxy-check 192.168.77.10:17890`：
`rc=0`、`[ok] 20 个 VIP 全部有响应`、`vips=20 alive=20`、`proxy_endpoints=6 forbidden=0`。

## 四、同日时间门控闭合（C）

`~/.local/log/schedulers/refresh-vip-ip-map.log` 首次定时触发记录：
`2026-12-23 06:20:03 refresh-vip-map rc=0`，生成 20 个 VIP 映射、分发 6/6 节点（fleet-svc-b、unit-ops-01、unit-net-01、unit-hv-01、unit-hv-03、genesis-obs-01）。

## 五、回滚

见 `tools/fix-unit-mac-01-omlx-loopback.sh` 末尾输出：恢复 plist 备份、重载守护、serve Proxy 改回 `http://100.85.78.34:8000`。
