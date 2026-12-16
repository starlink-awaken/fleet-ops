# Model Fleet 网络规划 — LAN 优先自动选路

> 2026-12-16。起因：u04→NAS 冷备实测 0.4MB/s，排查发现明明同 LAN 却走了 tailnet。
> 目标：根治"同网段却绕 tailnet"的反复踩坑，不靠人肉记得用 `-lan` 别名。

## 1. 现象与根因（实测证据）

| 路径 | 实测 | 结论 |
|---|---|---|
| u04 → NAS 走 tailnet（100.78.228.91） | whisper 464M 传 6.5 分钟仅 150M（**~0.4MB/s**） | 慢，不可用 |
| u04 → NAS 走 LAN（192.168.77.235） | bge-m3 322M 用 **2.92 秒**（**~110MB/s**） | 快 ~275 倍 |
| MBP → NAS LAN | 1.6ms；tailnet 59ms | LAN 更优 |

**根因**：`ssh_config.fleet` 与多处脚本硬编码 tailnet 地址/IP。目标主机同时有 LAN IP 和
tailnet IP 两条路，但调用方静态选了 tailnet，且**没有自动按"来源是否同网段"选路**。

## 2. 网络拓扑实测（2026-12-16）

| 节点 | LAN IP | 网关 | tailnet IP | 备注 |
|---|---|---|---|---|
| unit-mac-01 | 192.168.77.202 | 192.168.77.1 | 100.85.78.34 | 同 LAN |
| unit-mac-02 | 192.168.77.200 | 192.168.77.1 | 100.124.50.75 | 同 LAN |
| unit-mac-03 | 192.168.77.203 | 192.168.77.1 | 100.93.88.38 | 同 LAN |
| unit-mac-04 | 192.168.77.204 | 192.168.77.1 | 100.106.3.109(旧) | 同 LAN |
| unit-nas-01 | 192.168.77.235 | — | 100.78.228.91 | 同 LAN |
| MBP | 192.168.47.67(en0) | 192.168.40.254 | 100.68.80.44 | **en10 可达 192.168.77.x（1.6ms）** |

**结论**：fleet 核心节点（4 台 Mac + NAS）全在 `192.168.77.0/24`。MBP 虽主网卡在
192.168.47.x，但有 en10 能直连 192.168.77.x。**绝大多数互联应走 LAN**；tailnet 仅作
跨网兜底（云主机、外部网络、LAN 故障时）。

## 3. 方案选型

### 3.1 为什么不做独立 DNS 服务
- 问题不在"名字解析"，而在"同一目标的两个 IP 选哪个"。DNS 只能返回一个地址，
  **无法感知来源主机是否在同一网段**——DNS 层解决不了选路问题。
- tailnet 已有 MagicDNS（`*.ts.net`），再叠本地 DNS 会引入 split-horizon 解析冲突，
  管理复杂度上升但收益为零。
- 结论：**不引入独立 DNS**。选路放在 SSH 层和脚本层（能感知来源）。

### 3.2 采用：SSH `Match exec` 自动选路（已实施）
在 `inventory_gen.py` 的主别名生成里，对"reach=tailnet 且登记了 lan_ip"的节点，
主别名改为 LAN 优先 + tailnet 回退：

```
Host unit-nas-01 ...
    User / IdentityFile ...
    Match exec "nc -z -G 1 192.168.77.235 22 >/dev/null 2>&1"
    HostName 192.168.77.235      # 同网段 → LAN（快）
    Match all
    HostName 100.78.228.91       # 跨网段/LAN故障 → tailnet（兜底）
```

要点（实测踩坑）：
- **顺序关键**：条件块必须在前、`Match all` 兜底在后。SSH 是
  **first-obtained-value-wins**——把条件块放默认 HostName 之后不会覆盖（实测）。
- **探测用 `nc -z -G 1 <lan> 22`**（TCP 探测）而非 ping：开销 ~6ms/次可忽略，
  且直接验证 SSH 端口可达（LAN IP 通但 22 关着时应回退 tailnet）。
- `StrictHostKeyChecking accept-new` 对 LAN/tailnet 两地址都自动登记 key。

生成源：`tools/inventory_gen.py` 的 `ssh_config()`。改后 `python3 tools/inventory_gen.py --write`
重新生成 `generated/ssh_config.fleet`（已验证 103 项测试通过）。

### 3.3 脚本层：显式 LAN 优先（已实施于冷备）
传输脚本不要依赖 SSH 别名解析，直接用 LAN IP 或带 `-lan` 别名，例如冷备已改为
`ssh xiamingxing@192.168.77.235`。大流量传输（模型同步、冷备、tar/scp）一律 LAN。

## 4. 已知隐患（本机 SSH config 污染，待专项处理）

本机（MBP）`~/.ssh/config` 有多个 `work-agent-*.conf` Include，其中存在 `Host *` 兜底，
导致 `ssh -G unit-mac-01/02/04` 等别名统一解析到 `100.64.110.118`（mini/control-01），
且 LAN IP 的 known_hosts 记录陈旧（IP 复用 + 算法变更 → host key 冲突警告）。

影响：从本机 SSH 探测的结果不可信（会连到错误主机）。其他机器（如 unit-mac-03）
config 干净、别名解析正确。**本机 SSH config 治理是独立待办，勿与本次 LAN 选路混淆。**

临时规避：需绕过本机 config 时用 `-F /dev/null` 直连 IP + 指定 IdentityFile。

## 5. 落地清单

- [x] 根因确认（tailnet 0.4MB/s vs LAN 110MB/s）
- [x] 网络拓扑实测（4 Mac + NAS 同 LAN，MBP en10 可达）
- [x] SSH 主别名改 LAN 优先 + tailnet 回退（inventory_gen.py + 重新生成 + 测试通过）
- [x] 冷备脚本改 LAN，重启后 20+/27 模型、NAS 296G（持续跑）
- [x] DNS 方案评估（不采用，理由见 3.1）
- [x] 冷备全量完成后的最终校验（27/27 按大小 OK，源 560422MB vs NAS 560425MB，MISMATCH=0；
      已清理 AppleDouble `._*`）——2026-12-16T08:54:40Z DONE
- [x] SSH 别名批量解析错误根治（2026-12-16）——**根因不是 §4 的 work-agent Include，而是
      generated/ssh_config.fleet 自身的 OpenSSH 语义 bug**，详见 §6。修复后本机所有 fleet
      别名解析正确（unit-nas-01→192.168.77.235 等），实测 `ssh unit-nas-01` LAN 登录 OK。
- [ ] §4 的 work-agent Include `Host *` 兜底 + known_hosts 陈旧记录：实测**并非**别名错误的
      根因（隔离测试 `ssh -F generated -G` 单独复现了错误），暂不改本机 SSH 基础设施，
      保留为低优先级卫生项。

## 6. OpenSSH "Host 块内 Match 条件泄漏" bug（2026-12-16 实测根因）

**现象**：修复 LAN 选路生成器后，`ssh -G` 检查发现**所有** fleet 别名（含无关的
unit-mac-01/03、unit-nas-01）统一解析到 `100.64.110.118`（mini/control-01 的 tailnet IP）。
隔离测试 `ssh -F generated/ssh_config.fleet -G <别名>` 单独复现 → 确定问题在 generated 文件本身。

**最小复现**（决定性证据）：
```
Host foo
    Match exec "nc -z ..."      # 命中
    HostName 192.168.77.235
Host bar
    HostName 10.0.0.2
# ssh -G bar → hostname 192.168.77.235（被 foo 的 Match 抢先），而非 10.0.0.2
```

**根因**：OpenSSH 中 `Host` 块内一旦出现 `Match`，该 `Match` 的条件**不再受 Host 限制**，
作用于其后所有别名；叠加 first-obtained-value-wins，首个块的 `Match all` + HostName
泄漏到全部别名。旧写法 `Host a b` + `Match exec` + `Match all` + `HostName tailnet` 全中招。

**修复**（`tools/inventory_gen.py` 的 `block()`，已上线并通过 112 别名全量 `ssh -G` 验证）：
- 公共关键字（User/IdentityFile/...）留 `Host` 块；HostName 移入顶层 `Match host <name>` 块。
- `Match host` 只接受**单个** pattern（空格分隔会在第二个被当 Match 属性报错）⇒ 每个别名
  各生成一对 `Match host <name> exec "..."`（LAN）/ `Match host <name>`（tailnet 兜底）块。
- 验证：`--check` 同步 OK；112 别名 `ssh -G` 无解析错误、无跨别名泄漏；关键节点
  unit-mac-01/02/03/04、unit-nas-01 均解析到 LAN IP；改动相关测试 78 passed。
- 注意：全套 tests 有 48 个失败项，均为 `test_collect_*`/`test_probes_*`/可观测性采集器
  他轨既有问题，与本次 SSH 改动无关（改动相关子集 78 passed / 99 subtests passed）。
