# Tencent-SV DERP 候选卡

- **主机** `tencent-sv` / `43.173.115.36`
- **候选 Region** `905` / `tencent-sv` / `Tencent-SV`
- **数据面** `TCP 9443`
- **STUN** `UDP 3478`
- **故障域** `tencent-sv`，不与 `tencent-sh`、`bd-bj`、`bwg3`、`hk-vm` 共用
- **derper** `/usr/local/bin/derper`，SHA-256 `41f99f41550096984143837e5acbf41d3e9083fe8d84d212cf664020b8909aca`
- **证书** `/etc/derper/43.173.115.36.crt`，SHA-256 指纹 `42ca0373e60e39acff8f8f2781c138469115bbdacb75a3f65aa78ac66cfbfcb6`
- **看门狗** `/usr/local/bin/derp-watchdog.sh`，使用 `DERP_PORT=9443` 和 IP 自签证书
- **现有 8443** 由 Xray 使用，未修改
- **回滚备份** `/root/derp-tencent-sv-prechange-20261221T104858Z`

## 当前状态

主机侧已经完成 derper、systemd、cron、firewalld 和证书部署。回环验收为 HTTP 200，监听面为 `TCP 8443`（Xray）、`TCP 9443`（derper）、`UDP 3478`（derper）。

公网从中枢、hk-vm、bwg3 的 `43.173.115.36:9443` 均超时，而主机 firewalld 已显示 `9443/tcp 3478/udp`。当前结论是 **云侧安全组或上游网络规则尚未放行**，不是 derper 进程故障。Tailscale 控制面暂不加入 Region 905，避免把不可达端点发布为在役中继。

## 准入条件

1. 在腾讯云该实例的安全组入站规则放行 `TCP 9443` 和 `UDP 3478`，来源按 DERP 需要选择公网或受控范围。
2. 重新执行外部 `/derp/probe`、TLS 指纹和 STUN 三项探测，全部通过后再把本卡提升为 `config/derp_map.toml` 的 Region 905。
3. 使用控制面 API 的 validate + If-Match 更新，将 Region 905 写入 derpMap，随后用 `tailscale debug derp-map` 和六区域 TLS 检查器复核。

## 回滚

```sh
systemctl disable --now derper.service
rm -f /etc/cron.d/derp-watchdog
rm -f /etc/systemd/system/derper.service /usr/local/bin/derp-watchdog.sh /usr/local/bin/ts_stun.py
rm -f /etc/derper/43.173.115.36.crt /etc/derper/43.173.115.36.key
systemctl daemon-reload
```

回滚不触碰 `/usr/local/bin/xray`、`/usr/local/etc/xray/reality.json` 或现有 8443 监听。
