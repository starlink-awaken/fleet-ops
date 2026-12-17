# unit-ops-01 fleet-ops-health 热修证据（2026-12-17）

## 背景
- `ops-origin-unit-ops-01`（100.111.221.105:18080，`/healthz`）在 hub 侧被判真 DOWN。
- hub（100.93.88.38）探测返回空回复/000；net-01（100.127.82.84）探测 200。

## 根因（已证实）
- `fleet-ops-health.service` 的 tailnet 实例只放行 `FLEET_PEER=100.127.82.84`。
- 应用层 `RestrictedServer.verify_request` 按单 peer 精确匹配，拒绝 hub 来源 IP，导致连接被关闭。

## 现场变更（unit-ops-01，本机热修，已获授权）
- 备份：`/usr/local/libexec/work-agent/fleet-ops-health.py.bak-20261217`
- 补丁：`fleet-ops-health.py.patch`（支持逗号分隔多 peer）
- drop-in：`/etc/systemd/system/fleet-ops-health.service.d/60-network-node-peer.conf`
  - `Environment=FLEET_BIND=100.111.221.105 FLEET_PEER=100.127.82.84,100.93.88.38`
- 动作：`python3 -m py_compile` 通过；`systemctl daemon-reload && systemctl restart fleet-ops-health.service`；其余两实例也重启加载补丁脚本。

## 哈希（现场取证）
- patched: `97c6eb8f964ab35d0fbd6333ab798c1616c09121f7b4f4a2669b9e4c6d3c2217  /usr/local/libexec/work-agent/fleet-ops-health.py`
- backup:  `de042ff570e7cd2a165a6737b7b09613c22b9124e0e83b962a8c3a7f853bf3f6  /usr/local/libexec/work-agent/fleet-ops-health.py.bak-20261217`

## 验证
- hub -> `http://100.111.221.105:18080/healthz` = 200，`{"status":"up","source":"unit-mac-03","age_seconds":139}`
- hub `ops_selfcheck`：OK（真 DOWN 0；观测受限 25 为 ACL 视角限制）
- 三实例 active：`fleet-ops-health.service` / `fleet-ops-health-lan.service` / `work-agent-lan-standby-origin.service`

## 边界/回滚
- 仅 tailnet 实例放宽 peer 到 hub；LAN/standby 实例 peer 未改。
- 回滚：恢复 `.bak-20261217` 并还原 drop-in，再重启对应 service。
- 注意：该脚本为节点现场文件，fleet-ops 仓库内无同名源码副本；本目录仅存证据与补丁。
