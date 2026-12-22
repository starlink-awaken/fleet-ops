# Tailscale ACL 只读复核

本复核基于 2026-12-21 13:13 UTC 从控制面 `GET /api/v2/tailnet/-/acl` 读回的完整策略。没有写入控制面。

## 现场读数

- live policy SHA-256 `728cd58e57cef3d870ddd572c2b4592a6a7b4f1cafbdd515d536bcf773c4d525`
- grants `79`
- SSH 规则 `3`
- 服务目标 grants `34`
- `autoApprovers.services` `21`
- tag owners `11`
- 精确重复 grant `0`
- `derpMap` Regions `900、901、903、904、906`

## 已确认的安全形态

- 没有发现 `autogroup:admin → *` 且 `ip: *` 的全网 wildcard grant。
- Region 906 已存在于 live 控制面，且与 Fleet Ops 的 DERP SSOT 一致。
- 目前只有一条裸 Tailnet IP 目标规则
  `tag:hv → 100.102.71.17:22`。
  这条规则是 17893 控制面代理迁移所需的最小放行，但应继续评估是否改为稳定服务身份。
- 精确重复规则为零，但这不代表有效权限没有重叠。

## 待治理项

1. 34 条服务 grants 中存在 `tag:hub` 与 `tag:hub + tag:ops + host:mbp-node` 并存的访问面，需要按服务属主逐项确认，而不是机械删除。
2. 21 个服务自动批准项需要补齐具名维护者、备用恢复者和回退责任。当前不能从服务名推断属主。
3. 3 条 SSH 规则仍覆盖多个角色和 root/nonroot 用户，建议形成角色到端口的矩阵后再收紧。
4. 任何下一轮写入都必须先重新 GET live policy、保存完整快照、生成候选 diff、调用 validate，再用当前 ETag 条件 POST。

## 当前结论

策略没有发现可直接判定为灾难性的 wildcard，Region 906 已正确接入。下一轮 ACL 优化应以服务责任确认和消费者矩阵为前置条件，当前不自动删除重叠 grants，也不把 `UNKNOWN` 属主猜成具名责任人。

## 2026-12-22 现状订正

本复核的 live policy 快照时间是 2026-12-21，文中的 DERP 分母为当时的五个
Region，不能作为今天控制面状态的完整读回。当前 Fleet Ops SSOT 已登记
900、901、903、904、905、906、907、908 八个 Region，且仓内 map、allowlist
和 TLS/STUN 现场检查均已通过。此订正没有重新读取或写入 Tailscale 控制面，
因此不宣称 2026-12-22 的 live policy hash、ETag 或 grants 数量。任何 ACL
写入仍须按本卡原定流程重新 GET、保存快照、validate、ETag 条件提交并回读。

## 2026-12-22 21:29 CST 追加订正

当前 live `tailscale debug derp-map` 仅含 Region `900、901、903、904、905、906、907`。
Region 908 已从控制面和 `config/derp_map.toml` 移除，`39.105.203.11:8443` 当前连接拒绝。
DERP 端点由 `derpMap` 管理，现阶段不需要新增或删除 grants。文件开头引用的
`config/tailscale-acl-applied-20261221.json` 是历史快照，不能作为当前 ACL 的完整读回。
后续若要改服务 grants，仍需重新 GET live policy、保存 ETag、validate、条件提交并回读。
