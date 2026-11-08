# 运维到期日历（人读投影）

> **机器读真源 = `config/expiry.toml`**（daily_report.py 每日直接读取，改 toml 即生效，无需生成）。
> 本文档是给人看的日历投影——新增到期项请改 toml，本文档同步补一行。

## 周期事件

| 时点 | 事项 | 动作 |
|---|---|---|
| 每月 23 日 | bwg2 KiwiVM 重置 | 重种 known_hosts + 同步 ssh config（drift_check 会提示）；日报前一日+当日提醒 |

## 一次性到期

| 日期 | 事项 | 动作 | 日报预警 |
|---|---|---|---|
| 2026-12-15 | tencent-light-01 轻量机到期 | 撤收清单见 hosts.toml notes：derp-light（DNS+ACL 903+看门狗）+ vantages 移除 + **CF dns_cf key 回收**（token `0fe2d249…` 与 bj-aly 同一把，回收后该 token 仅剩 1 处）+ ntfy token 副本回收。**看门狗降级无忧**：2026-11-09 起 bd-bj 上岗第三宿主，撤收后仍剩 sv+bd-bj 双宿主 | 12-01 起 🟡，剩 7 天 🔴 |

## 已核实健康（不告警）

- LE 证书 ×3（derp / derp-bj / derp-light）：acme.sh 自动续，2026-11-08 核实全部有效

## 待补全（W0 审计项）

| 事项 | 现状 |
|---|---|
| fshwjw.top 域名注册到期 | UNKNOWN——注册商处查，补进 `config/expiry.toml` 后自动进日报 |
| tencent-sv / tencent-sh 实例到期 | UNKNOWN——云控制台查 |
| bwg3 reset_day | UNKNOWN（bwg2 是 23 日，bwg3 待查 KiwiVM 面板） |
| github token 存放位置 | UNKNOWN——凭据盘点项 |

## 相关运维节奏（非到期，备查）

- conf 快照 cron：MBP 02:17 / mini 02:27（2026-11-08 复活，曾静默消失 5 天）
- studio-pull-backup：mini 每日 03:30
- um870 vzdump：每日双 job（同盘假冗余，真异机仅 MBP 镜像 RPO 24h）
- 撤收/迁移类大动作：等 V6.0 W1+ 五层存储统一设计
