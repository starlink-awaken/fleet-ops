# genesis-obs-01

Genesis 观测服务主实例（Prometheus / Grafana / Alertmanager / Loki / alert-sink）。
宿主机：285h-01 上的 PVE **LXC 100**；tailnet 名 `genesis-obs-01`，IP `100.108.26.53`。

## 拓扑

- systemd 托管各服务；tailscaled 由 PVE LXC 内的 systemd 管理。
- 容器内无独立 SSH；管理走 `ssh root@100.101.117.120`（285h-01）后 `pct exec 100 -- ...`。
- 观测服务 VIP（`genesis-*`）由该节点广告。

## Tailscale 控制面代理（必须）

容器内 tailscaled 需要站点唯一控制面代理 `http://192.168.77.10:17890`
（exec-host-01），通过 drop-in 注入：

`/etc/systemd/system/tailscaled.service.d/10-controlplane-proxy.conf`

**重建或迁移 LXC 后必须重跑**（在 285h-01 上以 root）：

```bash
bash tools/apply-genesis-obs-tailscale-proxy.sh 100
```

脚本位于 `fleet-ops/tools/apply-genesis-obs-tailscale-proxy.sh`，幂等：
会备份旧 drop-in、写入新 drop-in、`daemon-reload`、重启 tailscaled，
并等待 `BackendState == Running`。

## 验证

```bash
ssh root@100.101.117.120 'pct exec 100 -- tailscale status --json' | head
curl --noproxy '*' -sS -o /dev/null -w '%{http_code}\n' http://genesis-grafana:3000/api/health
```

2026-12-15 记录：迁移后容器内 tailscaled 缺少代理导致节点离线、VIP 全超时；
已注入 drop-in 并固化为上述脚本。
