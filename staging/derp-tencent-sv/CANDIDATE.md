# Tencent-SV DERP Region 905 准入记录

- **主机** `tencent-sv` / `43.173.115.36`
- **已纳管 Region** `905` / `tencent-sv` / `Tencent-SV`
- **数据面** `TCP 9443`
- **STUN** `UDP 3478`
- **故障域** `tencent-sv`，不与 `tencent-sh`、`bd-bj`、`bwg3`、`hk-vm` 共用
- **网络归属** ASN `132203`（Tencent Building），与现役 900/901/906 的 AS45090 不同，但供应商仍为 Tencent Cloud
- **derper** `/usr/local/bin/derper`，SHA-256 `41f99f41550096984143837e5acbf41d3e9083fe8d84d212cf664020b8909aca`
- **证书** `/etc/derper/43.173.115.36.crt`，SHA-256 指纹 `42ca0373e60e39acff8f8f2781c138469115bbdacb75a3f65aa78ac66cfbfcb6`
- **看门狗** `/usr/local/bin/derp-watchdog.sh`，使用 `DERP_PORT=9443` 和 IP 自签证书
- **现有 8443** 由 Xray 使用，未修改
- **回滚备份** `/root/derp-tencent-sv-prechange-20261221T104858Z`

## 当前状态

主机侧已经完成 derper、systemd、cron、firewalld 和证书部署。只读 SSH 回读确认 `derper.service=active`，监听面为 `TCP 8443`（Xray）、`TCP 9443`（derper）、`UDP 3478`（derper）。腾讯云安全组随后放行了 TCP 9443 与 UDP 3478，完成三点外部验收后，仓内和 Tailscale 控制面均已纳入 Region 905。

公网从中枢、hk-vm、bwg3 的 `43.173.115.36:9443` 均已返回 HTTP 200，证书指纹与主机回读一致，UDP 3478 均返回 STUN Binding Success。当前结论是 **主机、云侧安全组和跨故障域访问均已通过**，本地事实源已加入 Region 905。

2026-12-22 准入复核：本机、`hk-vm`、`bwg3` 三个观测点均对 `9443/derp/probe` 返回 HTTP 200，证书 SHA-256 指纹均为 `42ca0373e60e39ac...cfcb6`，UDP 3478 均返回 `0101` Binding Success。对端 SSH 回读显示 `derper.service=active`，`9443/tcp` 与 `3478/udp` 正在监听，`8443/tcp` 属于 Xray。无需重装或重启 derper。

## 准入条件

1. 在腾讯云该实例的安全组入站规则放行 `TCP 9443` 和 `UDP 3478`，来源按 DERP 需要选择公网或受控范围。
2. ✅ 重新执行外部 `/derp/probe`、TLS 指纹和 STUN 三项探测，三点全部通过，已把本卡提升为 `config/derp_map.toml` 的 Region 905。
3. ✅ 使用控制面 JSON editor 的校验与保存，将 Region 905 写入 derpMap；`tailscale debug derp-map` 已读回 905，八区域 TLS 检查器和逐点 HTTPS/STUN 复核全部通过。

## 回滚

```sh
systemctl disable --now derper.service
rm -f /etc/cron.d/derp-watchdog
rm -f /etc/systemd/system/derper.service /usr/local/bin/derp-watchdog.sh /usr/local/bin/ts_stun.py
rm -f /etc/derper/43.173.115.36.crt /etc/derper/43.173.115.36.key
systemctl daemon-reload
```

回滚不触碰 `/usr/local/bin/xray`、`/usr/local/etc/xray/reality.json` 或现有 8443 监听。
