# ACL 应用回执：svc:doc-backup autoApprovers 订正（2026-12-22，C）

> 状态：**已应用**（owner 授权「改为 tag:ops」）。控制面写操作已按最小权限执行并验证。

## 一、问题（C）

12-22 迁移 `svc:doc-backup` 至 `unit-ops-01` 后，ACL grant[70] 已放行 `tag:ops` 作为源，但
`autoApprovers.services["svc:doc-backup"]` 仍为 `["tag:hub"]`；`unit-ops-01` 的 tags 只有
`['tag:ops']`，故控制面不批准其 service proxy：

- `unit-ops-01`：`doc-backup-tunnel.service` active、本地 `127.0.0.1:18500` = 200、`tailscale serve status --json` 含 `svc:doc-backup`（Proxy → `http://127.0.0.1:18500`）；
- 控制面：`tailscale ping 100.67.97.56` → `no matching peer`，`curl http://100.67.97.56/` → 000。

## 二、精确修改

`POST /api/v2/tailnet/-/acl` → `200`；回读对比 POST 前后：

- 仅 `autoApprovers` 变化：`svc:doc-backup` `["tag:hub"]` → `["tag:ops"]`；
- `grants` 完全一致（79 条未变）。

与同批迁至 `unit-ops-01` 的其他 7 个服务（`svc:hawkui-fleet`、`svc:ops-console`、
`svc:world-observatory`、`svc:genesis-metrics-exporter`、`svc:services-api`、`svc:fleet-hub`、
`svc:model-fleet`）口径一致。

## 三、生效动作与验证（C）

控制面不会追溯批准修改前已提交、处于 pending 的 serve 申请，故在 `unit-ops-01` 上执行：

1. `sudo -n systemctl restart tailscaled`（重启后 `active`；此前同节点已做过同类操作并恢复）；
2. `sudo -n tailscale serve --service=svc:doc-backup --http=80 http://127.0.0.1:18500` →
   `Available within your tailnet`（不再提示 `approval from an admin is required`）。

验证：`tailscale ping 100.67.97.56` → `pong from unit-ops-01 (100.111.221.105)`；
`curl http://100.67.97.56/` → `200`；全量巡检中 `svc:doc-backup` 恢复 alive。

## 四、回滚

将 `autoApprovers.services["svc:doc-backup"]` 改回 `["tag:hub"]` 并重新应用 ACL；
如需立即切回旧后端，可另按 registry note 中 `fleet-svc-a` 的 disabled 热备 unit 恢复。
