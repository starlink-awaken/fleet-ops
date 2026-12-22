# Region 906 恢复清单

本清单只描述已验收的恢复边界，不包含私钥、API token 或其他凭据。

## 主机身份

- 主机 `tencent-light-01`
- 地址 `82.156.154.76`
- SSH host key `SHA256:RPrrJ7baZG+nA8tuUwqjjQlrYw+agg/UWoZ96KSiwAY`
- 系统 Rocky Linux 9.4
- DERP 二进制 SHA-256 `41f99f41550096984143837e5acbf41d3e9083fe8d84d212cf664020b8909aca`
- 证书 SHA-256 `f7ce816cf223569a904a9874c2c7a995106e00efd14ca7a991447106e43faa05`

## 服务恢复路径

1. 确认 `derper.service`、`firewalld` 和 SSH 入口仍可用。
2. 确认 `/usr/local/bin/derper`、`/usr/local/bin/derp-watchdog.sh`、`/usr/local/bin/ts_stun.py` 和 `/etc/derper/` 文件存在。
3. 确认 `/etc/systemd/system/derper.service` 的 `-a :8443`、`-stun-port 3478` 和 `-certmode manual` 未漂移。
4. 执行本地 HTTPS `/generate_204`、`/derp/probe` 和 STUN 验收。
5. 再执行 Fleet Ops `derp_map_check` 与 `derp_tls_check`，确认当前八个在册 Region 900、901、903、904、905、906、907、908 均通过。

## 控制面回退

- 应用前快照
  `~/.local/share/fleet-ops/.secrets/acl-backup/acl-before-906-20261221T124308Z.json`
- 回退必须使用完整策略文档和 `If-Match` 当前 ETag。
- 回退后必须确认 Region 906 已消失，其他七个在册 Region、tagOwners、grants、ssh、nodeAttrs、autoApprovers 和 tests 未被误删。
- 回退后重新运行控制面读回、`derp_map_check` 和 TLS 检查。

## SSH 安全收口

- 2026-12-21 已在 `/etc/ssh/sshd_config.d/00-fleet-keyonly.conf` 收口为公钥认证。
- 生效读回为 `PasswordAuthentication no`、`KbdInteractiveAuthentication no`、`AuthenticationMethods publickey`，`sshd` active/enabled。
- 公钥新会话验收通过；禁用公钥的密码-only 会话返回 255。
- 回退备份为 `/etc/ssh/sshd_config.bak-fleet-20261221T132306Z` 和 `sshd_config.d.bak-fleet-20261221T132306Z.tar.gz`。

## 运行安全边界

- 不删除或覆盖原 SSH 公钥入口。
- 不把证书私钥复制进仓库或普通备份目录。
- 不直接关闭防火墙后再排障，先保留 SSH 入口并记录当前端口面。
- 外部探针已接入 `bd-bj` 既有 `*/5` 看门狗，复用原有调度，不新增第二套 cron；探针状态落在 `/var/lib/fleet-ops/`。

## 单位代理恢复路径

- `exec-host-01` 的 `ts-controlplane-proxy.service` 已保持 active，监听 `127.0.0.1:17890` 与 `192.168.77.10:17890`。
- 运行副本 `/usr/local/bin/ts_controlplane_proxy.py` SHA-256 为 `52696b302b495931bb89d61e3af2ba7c82cfd3b69a43032e50b323657b1b8228`，已把 Region 906 纳入直连允许层和 Fleet DERP 允许层。
- 原副本已保留为 `/usr/local/bin/ts_controlplane_proxy.py.bak-20261221T1331Zb`，SHA-256 为 `6ea6e347564dd8c14787cd538bef8f2bcb14cb20494e97cf7710c2a0e112f9fe`。
- 通过 `unit-mac-03 -> exec-host-01` 的端到端验收为 `controlplane=302`、`DERP906 /derp/probe=200`。代理日志同时记录了对 `82.156.154.76:8443` 的 `ALLOW`。
- 代理当前仍允许既有控制面和登记的 DERP 端点，未扩大为任意互联网代理。SSH 来源范围暂未收窄，因为尚未取得稳定、可验证的管理源地址集合。

## 未闭合风险

- `derp_fault_domain_audit.py --json` 当前为 `REVIEW_REQUIRED`，原因是 Region 900 与 901 都解析到 `derp.fshwjw.top:8443`，实际宿主均为 `tencent-sh`，且 Tencent Cloud 与 Alibaba Cloud 内仍存在供应商/ASN 集中度。
- Region 903、904、905、906、907、908 已分别落在六个独立公网主机上。当前八端点可用性检查以现场观察器结果为准。900/901 的同宿主关系仍需后续获得第二个可验证的上海/北京故障域后，才适合调整控制面映射。

## 2026-12-22 现状订正

本卡保留 906 首次准入时的历史回退证据。当前 DERP 期望值以 `config/derp_map.toml` 为准，已包含八个 Region。Region 905、907、908 的准入和三点外部验收不改变本卡的 906 回退合同。全 Region 观察器已在仓内通过合同测试和本机 dry-run，仍未部署到任何 VPS，也未替换既有看门狗。

## 2026-12-22 21:29 CST 追加订正

上段继续保留为 906 准入窗口的历史记录。当前 `config/derp_map.toml` 和 live
`tailscale debug derp-map` 均以 7 个现役 Region 为准，Region 908 已退役并不再纳入
观察器分母。该订正不改变 906 的回退合同，也不触发 ACL、主机防火墙或看门狗变更。
