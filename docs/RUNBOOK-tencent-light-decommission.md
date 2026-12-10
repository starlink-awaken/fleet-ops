# `tencent-light-01` 零中断撤收 Runbook

> ✅ **2026-12-03 执行回执**: 机器侧撤收已全部完成(derper 停/cron 清/凭据证书删/mini 看门狗切双推/ACL 903 移除); ✅ 2026-12-04 CF 侧补齐: DNS derp-light 已删、dns_cf 令牌已轮换(dns_cf-acme-fleet-20261204, zone 级 fshwjw.top·仅 DNS Edit, 分发 tencent-sh/bd-bj)、旧令牌与孤儿 work-agent-acme-fshwjw 均已在 CF 撤销、bj-aly 旧副本回收。 ⚠ 勘误: 本文原写「902 上海」, 实际 derp-map 上海=900(已订正)。
>
> ⚠ **2026-12-09 订正（本文标题原为「2026-12-15 到期」）**: 用户口报实例**已续费一年** ⇒ ⇒ 到期日由 `2026-12-15` 顺延至 **`2027-12-15`**，退租同步顺延（真源已改 `config/expiry.toml`，人读投影已改 `docs/OPERATIONS-CALENDAR.md`）。同日实测 `82.156.154.76:22` **TCP OPEN** ⇒ 实例仍在线。撤收已完成项（derper 停／cron 清／ACL 903 移除／DNS 删／凭据 shred）**不变**，但空实例在到期前仍在线计费 ⇒ ⚠ **待裁决：作冷备（DERP 倒备候选／看门狗第四宿主／跳板）还是提前退租**。本文以下 Step 0–Step 4 作为**已执行动作的留档**保留，不再是待执行清单。

> **目标（已达成，2026-12-03/04）**：安全摘除 `derp-light.fshwjw.top`（Tailscale RegionID `903`）与第三外部看门狗，保持 Tailnet 中继（`901` 北京 / `900` 上海）与双外部看门狗（`tencent-sv` + `bd-bj`）持续在线，无告警中断、无孤儿凭据、无残留报错。⚠ 原定触发条件「2026-12-15 实例到期」已随续费顺延至 `2027-12-15`。

---

## Step 0：前置双活验收（动手前必查）

> **⚠️ 阻断门槛（2026-12-01 实测追加）**：`derp-bj.fshwjw.top:8443`（`bj-aly` / Region `901`）当前在所有外部链路（家宽、MBP、腾讯云上海）携带域名 SNI 时均触发 20ms TCP RST，**现已由 `tools/derp_tls_check.py` 每 5 分钟拨测告警**。在 `901` 修复或迁离阿里云北京、确认 `derp-bj` TLS/SNI 恢复健康之前，**禁止提前撤收 `tencent-light-01`（Region `903`）**，避免全网退化为 `derp.fshwjw.top`（`900`）单点中继。

在 MBP 或 `control-01` 验证保留的冗余链路均健康：

```bash
# 1. 验证其余两台外部看门狗 (tencent-sv & bd-bj) 心跳新鲜 (< 600s) 且 cron 在跑
ssh control-01 '
  for w in tencent-sv bd-bj; do
    echo "=== $w ==="
    ssh -o BatchMode=yes -o ConnectTimeout=5 "$w" "crontab -l | grep fleet-ops; ls -l ~/.fleet-ops/hb/fleet-collect.json"
  done
'

# 2. 验证 901 / 900 两座保留 DERP 中继健康 (probes.d/derp_tcp.sh)
curl -I --max-time 4 https://derp.fshwjw.top:8443/
curl -I --max-time 4 https://derp-bj.fshwjw.top:8443/
```

---

## Step 1：Tailscale 控制面摘除 DERP-903

1. 登录 [Tailscale Admin Console → Access Controls (ACL)](https://login.tailscale.com/admin/acls)。
2. 删除 `derpMap.Regions."903"`（`derp-light.fshwjw.top`）整段并保存。
3. 在客户端运行验证，确认不再选中 Region `903` 且 `901`/`900` 延迟正常：
   ```bash
   tailscale netcheck
   ```

---

## Step 2：停用 `control-01` 心跳推送并停服 `tencent-light-01`

1. 修改 `control-01` 本地看门狗列表（移出 `tencent-light-01`，保留双宿主冗余）：
   ```bash
   ssh control-01 'printf "%s\n" "tencent-sv,bd-bj" > ~/.config/fleet-ops/watchdog && cat ~/.config/fleet-ops/watchdog'
   ```
2. 登录 `tencent-light-01` 停用 `derper` 并移除 `fleet-ops` / `acme.sh` / `derp-watchdog` 三条 cron（保留腾讯云原生 `stargate` 行直至到期销毁）：
   ```bash
   ssh control-01 'ssh tencent-light-01 "
     systemctl disable --now derper || true
     crontab -l | grep -vE \"fleet-ops|acme\.sh|derp-watchdog\" | crontab -
     crontab -l
   "'
   ```

---

## Step 3：擦除本机凭据与清理 DNS / Token

1. 清理 `tencent-light-01` 上存放的通知与证书凭据：
   ```bash
   ssh control-01 'ssh tencent-light-01 "
     rm -f ~/.fleet-ops/push-url ~/.fleet-ops/ntfy-topic ~/.acme.sh/account.conf
   "'
   ```
2. 在域名解析控制台删除 **`derp-light.fshwjw.top`** DNS 记录。
3. **凭据轮换（按需）**：若需完全作废 `tencent-light-01` 曾持有过的 Cloudflare `dns_cf` API Token，在 Cloudflare 轮换新 Token 后，同步更新其余 3 处保留副本（`bj-aly`、`tencent-sh`、`aly`）。

---

## Step 4：仓内台账退场与校验

确认远端彻底停用后，按顺序更新 [`fleet-ops`](../README.md) 仓库：

1. [`probes.d/derp_tcp.sh`](../probes.d/derp_tcp.sh)：移除 `derp_light_fail=$(probe derp-light.fshwjw.top)`。
2. [`config/metrics.toml`](../config/metrics.toml) & [`config/thresholds.toml`](../config/thresholds.toml)：移除 `[metrics.derp_light_fail]` 与 `[derp_light_fail]`。
3. [`config/schedule.toml`](../config/schedule.toml)：移除注释中对 `tencent-light-01` 的引用。
4. [`config/expiry.toml`](../config/expiry.toml)：移除或归档 `tencent-light-expiry` 条目并更新 `derp-le-certs` 备注。
5. [`inventory/hosts.toml`](../inventory/hosts.toml) (`tencent-light-01`) 与 [`tests/test_naming.py`](../tests/test_naming.py)：移除下线主机或标为退役。
6. 更新同步两机仓库后运行全量校验：
   ```bash
   make gen && make check && make test
   uv run --script tools/notify.py resolve --host tencent-light-01 --check reach
   uv run --script tools/collect.py
   ```
