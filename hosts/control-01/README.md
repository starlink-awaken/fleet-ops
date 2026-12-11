# control-01(mini-home-01)的仓同步 —— 仓库副本

control-01(tailnet `100.64.110.118`, 家庭中枢)是车队里**唯一一台自己持有一份
fleet-ops 仓副本**的机器(中枢 unit-mac-03 也有, 但它的清单同步走另一条窄路径)。

本目录是「这台机怎么跟住仓」的**仓库真源**; control-01 上那份是部署产物。

## 为什么要它(2026-12-11 实测根因, 台账 §0.81)

| 事实 | 证据 |
|---|---|
| control-01 的仓副本停在 `41fedbe`(2026-12-03) | `git rev-parse HEAD` ⇒ `41fedbe` |
| 比 `origin/main` **落后 343 个提交** | `git rev-list --count HEAD..origin/main` ⇒ 343 |
| 它生成的 ssh 别名里 studio-01 还指着**改址前的旧 IP** | `generated/ssh_config.fleet` ⇒ `HostName 100.74.244.58`(现址 `100.85.78.34`) |
| ⇒ ⇒ 「Studio 配置归档备份」连续 6 天空窗 | 备份 rsync 到一个不再存在的地址 ⇒ 超时 ⇒ **没有产物 ⇒ 没有告警** |

⇒ ⇒ 根因不是「忘了跑某个脚本」, 而是**这台机器的仓副本根本没有同步机制**。

## 这份副本包含什么

| 仓库路径 | 落到 control-01 上 | 作用 |
|---|---|---|
| `launchd/com.fleetops.sync-fleet-repo.plist` | `~/Library/LaunchAgents/com.fleetops.sync-fleet-repo.plist` | 仓同步作业(每 30 分钟) |

执行体不在这里 —— 它是**全仓通用**的 `tools/sync-fleet-repo.sh`(仓 = 真源, 任何节点都能用)。

## 同步

```bash
scripts/sync_control01.sh --check    # 只查漂移, 不写任何东西(退出码 1 = 有漂移)
scripts/sync_control01.sh             # 收敛仓副本 + 装 launchd 作业
```

## ⚠ 它绝不覆盖在途改动(唯一重要的性质)

收敛**不走**裸 `git pull` / `git reset --hard` ⇒ ⇒ 走仓内的 `tools/sync-fleet-repo.sh`
⇒ ⇒ 那条同步器对每个脏路径做三方判定:

| 判定 | 含义 | 处置 |
|---|---|---|
| 规则1 | 本地内容 == `origin/main` 同路径 blob | 已在上游 ⇒ 可丢 |
| 规则2 | 本地内容 == 上游**某个祖先提交**的同路径 blob | 只是旧版本复活 ⇒ 可丢 |
| 规则3 | 路径在 `generated/` 下 | 派生产物 ⇒ 可丢(由本机生成器重生成) |
| 其余 | 内容不在上游任何版本里 | **真·在途 ⇒ ⇒ 阻断(退出码 2)⇒ ⇒ 文件逐字节留在原地** |

⇒ ⇒ 真·在途的改动**永远不会被这个作业冲掉**; 它只会明确失败并告诉你是哪些路径。
⇒ ⇒ 写前备份(tar + sha256 + patch + git 分支)由同步器负责 ⇒ ⇒ 可回滚。

## ⚠ 幂等口径

与 `scripts/sync_unit_mac03.sh` 同一套: plist 内容与已装的一致、且作业已加载 ⇒ ⇒
**完全不动**(不重装、不 kickstart)⇒ ⇒ 连跑两次, 第二次一定零副作用。
