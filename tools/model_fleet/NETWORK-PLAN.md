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
- [ ] 本机 SSH config 污染治理（work-agent Include 的 Host * 兜底 + known_hosts 陈旧记录）
- [ ] generated/ssh_config.fleet 分发到各机（已改生成源，下次 sync 自动生效）
- [ ] 冷备全量完成后的最终校验（按大小而非文件数，排除 AppleDouble `._` 文件）
