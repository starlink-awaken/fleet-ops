# Tencent-Light DERP Region 906

- 主机 `tencent-light-01` / `82.156.154.76`
- 系统 Rocky Linux 9.4 / x86_64 / 2 vCPU / 2 GiB
- DERP TCP `8443`
- STUN UDP `3478`
- 控制面 Region `906` / `tencent-light` / `Tencent-Light`
- 证书模式 IP 自签，`sha256-raw:f7ce816cf223569a904a9874c2c7a995106e00efd14ca7a991447106e43faa05`
- 二进制 SHA-256 `41f99f41550096984143837e5acbf41d3e9083fe8d84d212cf664020b8909aca`
- 看门狗 `/usr/local/bin/derp-watchdog.sh`，每 5 分钟执行，使用 `DERP_DOMAIN=82.156.154.76`、`DERP_PORT=8443`
- 服务 `derper.service` 已启用，主机 `firewalld` 已启用

## 验收

- 主机本地 HTTPS `/generate_204` 返回 204
- 主机本地 STUN 返回 `ok`
- 公网 HTTPS `/generate_204` 返回 204
- 公网 `/derp/probe` 返回 200
- `tencent-sv` 和 `hk-vm` 两个独立出口的 STUN 返回 `ok`
- Fleet Ops 五区域 `derp_map_check` 通过
- Fleet Ops 五区域 TLS 检查 `ok_count=5 / failed_count=0`
- 控制面 ETag 条件更新已回读 Region 906

## 回滚

控制面回滚使用部署前快照
`~/.local/share/fleet-ops/.secrets/acl-backup/acl-before-906-20261221T124308Z.json`。

主机侧回滚时停止并禁用 `derper.service`，移除 906 端口规则和 DERP 文件，保留重装后的 SSH 入口与证据。回滚前应先保留当前服务日志和控制面读回。

详细恢复边界见 [`RECOVERY-MANIFEST.md`](RECOVERY-MANIFEST.md)。

## 2026-12-22 现状订正

本卡的“Fleet Ops 五区域”验收文字属于 2026-12-21 Region 906 准入窗口的历史记录，
不代表当前全局分母。当前 `config/derp_map.toml` 已登记并通过配置校验的 Region 为
900、901、903、904、905、906、907、908 共八个。906 仍是现役 DERP，905、907、908
的准入不改变本卡的主机回滚边界。全 Region 外部观察器已通过仓内合同测试和本机 8/8
HTTPS+STUN dry-run，但尚未部署到任何 VPS。
