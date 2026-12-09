# `derp-bj`（Region `901`：`bj-aly` → `bd-bj`）零中断迁移 Runbook

> **背景与目标**：2026-12-01 实测显示，阿里云北京 `bj-aly`（`39.105.203.11` / `derp-bj.fshwjw.top:8443`）面向家庭、办公网及腾讯云外部发起的 `curl`/OpenSSL TLS 握手稳定触发 20ms SNI TCP RST，Python `ssl` 握手亦呈间歇性异常（已由 [`tools/derp_tls_check.py`](../tools/derp_tls_check.py) 每 5 分钟接入监控）。本手册用于将 Region `901` 零中断迁移至同在北京的百度云节点 `bd-bj`（`120.48.23.127`，Rocky Linux 9.4 `x86_64`，与 `tencent-sh` 同构）。
>
> **严禁倒序**：在 `901` 新节点通过外部 TLS/STUN 实测并稳定满 24 小时之前，**禁止提前撤收 `tencent-light-01`（Region `903`）**（见 [`RUNBOOK-tencent-light-decommission.md`](RUNBOOK-tencent-light-decommission.md)）。

---

## Step 0：目标宿主 `bd-bj` 防火墙与端口放行

2026-12-01 实测基线：`bd-bj`（`120.48.23.127`）为 Rocky Linux 9.4 `x86_64`，内存 `1.9GiB`（可用 `1.5GiB`），`8443`/`3478`/`80` 均未被占用。

1. 登录 **百度智能云控制台 → `bd-bj` 安全组**，放行入站规则：
   - `TCP 8443`（DERP HTTPS / WSS）
   - `UDP 3478`（Tailscale 原生 STUN）
   - `TCP 80`（可选，证书校验 / 重定向）
2. 检查 `bd-bj` 本机防火墙（`nftables` / `iptables` / `firewalld`），如启用本机防火墙则同步放行上述端口：
   ```bash
   ssh control-01 'ssh bd-bj "systemctl is-active firewalld 2>/dev/null || true; nft list ruleset 2>/dev/null | head -n 40"'
   ```

---

## Step 1：从同构宿主机 `tencent-sh` 部署 `/usr/local/bin/derper`

`tencent-sh` 与 `bd-bj` 同为 `x86_64`（`derper` 版本 `1.102.4`），可直接安全拷贝免编译：

```bash
ssh control-01 '
  scp -3 tencent-sh:/usr/local/bin/derper bd-bj:/usr/local/bin/derper &&
  ssh bd-bj "chmod 755 /usr/local/bin/derper && /usr/local/bin/derper --version || ls -lh /usr/local/bin/derper"
'
```

---

## Step 2：并行灰度部署（新域名 `derp-bj2.fshwjw.top`，暂不动 `bj-aly`）

1. 在 Cloudflare 解析新增 **DNS only（灰云）** 记录：
   - 类型 `A` · 名称 `derp-bj2`（`derp-bj2.fshwjw.top`） · 内容 `120.48.23.127`
2. 准备仅含 `fshwjw.top` Zone 编辑权限的 Cloudflare `CF_Token`（通过环境变量临时注入，不落历史与仓库），复用 [`bootstrap-server.sh`](../../../dotfiles/sharedconf/ClashConfig/scripts/bootstrap-server.sh) 的 `derper` 角色在 `bd-bj` 签发 ECC 证书、写入 `--reloadcmd "systemctl restart derper"` 并启动 systemd 服务：
   ```bash
   # 在 MBP/control-01 交互读入 CF_Token（不回显、不留 shell history）
   read -rs CF_Token; export CF_Token
   ssh control-01 "CF_Token='$CF_Token' ssh bd-bj 'bash -s derper derp-bj2.fshwjw.top 8443 3478'" \
     < ~/dotfiles/sharedconf/ClashConfig/scripts/bootstrap-server.sh
   unset CF_Token
   ```
   *(注：部署完成后务必检查 `/root/.acme.sh/derp-bj2.fshwjw.top_ecc/derp-bj2.fshwjw.top.conf` 中 `Le_ReloadCmd` 非空，避免再次出现证书续期后进程仍持有旧内存证书的问题。)*

---

## Step 3：三网外部验收与 Tailscale `derpMap` 切换

> ⚠⚠ **本 Step 已被 2026-12-09 的反向切换取代** —— Step 2 当初把 `derpMap.Regions."901"` 指向
> `derp-bj2.fshwjw.top`(bd-bj / 120.48.23.127); 2026-12-09 因该机出口只有 0.0998 MB/s
> (撞 0.8 Mbps 上限), 已把 901 **改指 `derp.fshwjw.top`**(tencent-sh 宿主 43.142.115.242,
> 与 region 900 同机), 控制台已实际改完, 仓内五处已同批同步。
> ⇒ ⇒ **回滚方向也反过来了**: 现在要退回 bd-bj, 是把 901 的 `HostName` 改回
> `derp-bj2.fshwjw.top` 并把 `CertName` 改回 `sha256-raw:1b0676…d7593` + 写上
> `IPv4: 120.48.23.127`(bd-bj 的 derper 仍在跑, 8443 实测 OPEN)。
> 详见台账 §0.28。

1. 从家里 `control-01`、单位 MBP、`tencent-sh` 同时验证 `derp-bj2.fshwjw.top` 无 SNI RST 与 STUN 正常：
   ```bash
   # Python TLS + 证书校验
   python3 -c 'import socket,ssl; ctx=ssl.create_default_context(); s=socket.create_connection(("derp-bj2.fshwjw.top",8443),5); ss=ctx.wrap_socket(s,server_hostname="derp-bj2.fshwjw.top"); print("OK", ss.getpeercert()["notAfter"])'
   # curl 验证是否不再触发阿里云 SNI RST（应返回 HTTP 200）
   curl -sS -o /dev/null -w "http=%{http_code} t=%{time_total}s\n" --max-time 4 https://derp-bj2.fshwjw.top:8443/
   # STUN 校验
   python3 ~/dotfiles/sharedconf/ClashConfig/scripts/ts_stun.py derp-bj2.fshwjw.top
   ```
2. 登录 [Tailscale Admin Console → Access Controls (ACL)](https://login.tailscale.com/admin/acls)，将 `derpMap.Regions."901"` 的节点替换为 `derp-bj2.fshwjw.top`（端口 `8443` / STUN `3478`）并保存。
3. 在 `control-01` 与实验网节点运行 `tailscale netcheck` 及 `tailscale debug derp-map`，确认 Region `901` 延迟稳定且已有客户端迁移挂载到 `bd-bj`（`ss -tnp state established '( sport = :8443 )'`）。

---

## Step 4：观察 24 小时后退场 `bj-aly` 与台账收口（含回滚）

- **快速回滚**：若 `901` 切至 `bd-bj` 后发现丢包或连接异常，仅需在 Tailscale Admin Console 将 Region `901` `HostName` 改回 `derp-bj.fshwjw.top`（`bj-aly` 仍保持运行，秒级回退）。
- **观察满 24 小时确认稳定后**：
  1. 在 `bj-aly` 停用 `derper` 并移除 `acme.sh` 中 `derp-bj.fshwjw.top` 续期任务；
  2. 更新 [`probes.d/derp_tcp.sh`](../probes.d/derp_tcp.sh)、[`tools/derp_tls_check.py`](../tools/derp_tls_check.py)（将 `bj-aly`/`derp-bj.fshwjw.top` 改为 `bd-bj`/`derp-bj2.fshwjw.top`）、[`config/expiry.toml`](../config/expiry.toml) 与 [`docs/NETWORK-ARCHITECTURE.md`](NETWORK-ARCHITECTURE.md)；
  3. 在双机运行 `make gen && make check && make test`，并验证 [`tools/derp_tls_check.py`](../tools/derp_tls_check.py) `--notify --json` 全绿后，再解锁 `tencent-light-01` 撤收。
