# 运维到期日历（人读投影）

> **机器读真源 = `config/expiry.toml`**（daily_report.py 每日直接读取，改 toml 即生效，无需生成）。
> 本文档是给人看的日历投影——新增到期项请改 toml，本文档同步补一行。
>
> **一致性由工具兜底（2026-12-09 起）**：`tools/drift_check.py` 的 `expiry-calendar` 检查项
> 逐条比对本文件与 `config/expiry.toml`——真源里有而这里缺行、日期不符、「事项」列与真源
> `title` 不逐字一致、或这里多出真源没有的行，都会升起 `fleet/drift-expiry-calendar-*` 告警。
> 「事项」列**必须**与 toml 的 `title` 逐字相同（这是机器能判的契约）；「动作」列是人读摘要，
> 完整动作文本以 toml 的 `action` 为准。

## 周期事件

| 时点 | 事项 | 动作 |
|---|---|---|
| 每月 2 日 | bwg3 KiwiVM 月重置 | 同 bwg2（重种 known_hosts + 同步 ssh config，drift_check 会提示）；⚠ KiwiVM 面板凭据名与实体映射（BWG1/BWG2 VEID）待 W0 核实 |
| 每月 23 日 | bwg2 KiwiVM 月重置 | 重置后重种 known_hosts + 同步 ssh config（drift_check 会提示） |

## 一次性到期

| 日期 | 事项 | 动作 | 日报预警 |
|---|---|---|---|
| 2027-12-15 | tencent-light-01 轻量机到期 | DERP 职责已于 2026-12-03 撤收完毕（derper 停、cron 清、ACL 903 移除、DNS derp-light 删、凭据/证书 shred）。⚠ **2026-12-09 订正：用户口报已续费一年**，到期日由 2026-12-15 顺延至此，退租同步顺延；同日实测实例 TCP 22 仍 OPEN ⇒ 空实例在到期前仍在线计费。⚠ 待裁决：作冷备（DERP 倒备候选／看门狗第四宿主／跳板）还是提前退租 | 提前 14 天 🟡，剩 7 天 🔴 。✅ **2026-12-21 订正**：重装 Rocky Linux 9.4 后已重新纳管为 DERP Region 906，TCP 8443/UDP 3478、HTTPS /derp/probe 与外部 STUN 验收通过。|
| 2027-09-22 | tencent-sv / tencent-sh 实例到期 | 续费或迁移。sv 是四职机器（代理主力＋跳板＋看门狗＋v6 点），到期前按 NETWORK-ARCHITECTURE §6 #5 预案分流 | 提前 30 天 🟡，剩 7 天 🔴 |
| 2026-12-23 | 5G CPE 欠费到期(两张 ICCID) | 到期当天两张 ICCID 一起查 10086（CMCC `898604600126D0003461` + CUCC `89860626570000067949`）＋ 问覆盖变更/限速/封停 ＋ 查天线馈线 ＋ 换台 5G 终端插同一张卡复测。当前靠路由器改路顶住（中枢出口已恢复）⇒ 欠费到 12-23 为止 | 剩 3 天起进日报 🔴（days_warn=3 ⇒ 🟡 档不会出现） |
| 2033-12-28 | fshwjw.top 域名注册到期 | 续费即可。域名是 DERP 全家的共同单点，NETWORK-ARCHITECTURE.md §7 红① | 提前 60 天 🟡，剩 7 天 🔴 |

## 已核实健康（不告警）

- LE 证书 ×2（derp.fshwjw.top／derp-bj2.fshwjw.top）：acme.sh 自动续，notAfter 基线已记
  - ⚠ 2026-12-09 订正：derp-light 证书已随 2026-12-03 撤收作废（原表写 ×3 含 derp-light）

## 待补全（W0 审计项）

| 事项 | 现状 |
|---|---|
| github token 存放位置 | UNKNOWN——凭据盘点项（非到期事件，不进本表的日期行） |

> ⚠ 2026-12-09 订正：本节原列的「fshwjw.top 域名注册到期 UNKNOWN」「tencent-sv / tencent-sh 实例到期
> UNKNOWN」「bwg3 reset_day UNKNOWN」三项**已于本表补全**（2026-11-09 whois 实查 / 2026-11-09 控制台口报 /
> 2026-12-09 真源已有 `bwg3-monthly-reset` day=2），故从「待补全」移出。

## 相关运维节奏（非到期，备查）

- conf 快照 cron：MBP 02:17 / mini 02:27（2026-11-08 复活，曾静默消失 5 天）
- studio-pull-backup：mini 每日 03:30
- um870 vzdump：每日双 job（同盘假冗余，真异机仅 MBP 镜像 RPO 24h）
- 撤收/迁移类大动作：等 V6.0 W1+ 五层存储统一设计
