# RUNBOOK · Tailscale 直连: MBP(infer-01) ↔ unit-mac-04

> 状态：**根因已定性，软件侧无解，需要单位网关做一条 UDP 端口映射**（2026-12-05 实测）
> 影响：这条链路上带宽极低（0.05–0.09 MB/s），31.87 GiB 级别的大文件传输不可行；
> 已用「在目标机本地下载」绕开（见 §5）。

---

## 1. 现象

```bash
$ tailscale ping --c 3 100.73.85.45
pong from unit-mac-04 (100.73.85.45) via DERP(bjc) in 46ms
pong from unit-mac-04 (100.73.85.45) via DERP(bjc) in 35ms
pong from unit-mac-04 (100.73.85.45) via DERP(bjc) in 39ms
direct connection not established
```

**对照组（同一台 unit-mac-04，同网段的 unit-mac-03）直连正常**：

```bash
$ tailscale ping --c 2 100.93.88.38
pong from unit-mac-03 (100.93.88.38) via 192.168.77.203:41642 in 1ms
```

⇒ **Tailscale 本身没坏**，问题只出在「跨公网 + 对称 NAT」这一组合上。

## 2. 根因（两端 netcheck 实测）

| 项 | MBP(infer-01) | unit-mac-04 |
|---|---|---|
| 出口 IPv4 | 111.193.6.169（家网 192.168.31.202） | 39.144.78.132（单位网 192.168.77.204） |
| UDP | true | true |
| **MappingVariesByDestIP** | **false**（非对称） | **true（对称 NAT）** |
| **PortMapping** | UPnP / NAT-PMP / PCP ✅ | **空 ❌** |
| IPv6 | yes | no |

单位网关 `192.168.77.1` **既不支持 NAT-PMP 也不支持 UPnP**（实测请求超时）⇒
unit-mac-04 拿不到任何端口映射 ⇒ 对称 NAT 下 Tailscale 无法打洞 ⇒ 只能走 DERP 中继。

Tailscale 的打洞逻辑要求「映射可预测」：对同一目标端口，NAT 的映射结果必须稳定。
对称 NAT 按目的 IP/端口随机分配端口 ⇒ 打洞包与响应包的映射对不上 ⇒ 直连必然失败。
**软件侧无法绕过**——这是 NAT 的性质，不是 Tailscale 的缺陷。

## 3. 唯一解法：单位网关加一条 UDP 端口映射

请单位网络管理员在 `192.168.77.1` 上加：

| 项 | 值 |
|---|---|
| 协议 | **UDP**（必须是 UDP；TCP 映射对 Tailscale 无效） |
| 外部（公网）端口 | **41641**（Tailscale 的默认端口，不要改） |
| 内部 IP | **192.168.77.204**（unit-mac-04 的 en0 地址） |
| 内部端口 | **41641** |

**前提条件**：unit-mac-04 的 tailscaled 必须监听 41641（默认即是，本次实测未改过）。
若该机内网地址会变，请同时在 Tailscale 后台把该节点的地址固定，或改用 DHCP 保留。

**加完之后怎么确认**：

```bash
tailscale ping --c 3 100.73.85.45
# 期望看到: pong from unit-mac-04 (100.73.85.45) via 192.168.77.204:41641 in 1ms
# 而不是:  via DERP(bjc) ... / direct connection not established
```

同时 `tailscale netcheck` 在 unit-mac-04 上的 `MappingVariesByDestIP` 应变为 `false`。

> ⚠ 提醒：做端口映射等于把 unit-mac-04 的 Tailscale 端点暴露到公网 UDP 上。
> Tailscale 自身的 WireGuard 认证仍然生效（没有正确密钥也建不起会话），
> 但请确认单位网的出口策略允许这条映射。

## 4. 为什么不是「换个网络接入」就能解决

unit-mac-04 有两块网卡：`en0 = 192.168.77.204`（单位网，默认路由）、`en1 = 192.168.1.75`。
但 **Tailscale 只用默认路由那条（en0）**，`netcheck` 也只测默认出口
⇒ 换 en1 的接入方式不改变 NAT 性质，除非整台机改接到一个非对称 NAT 的网络。

## 5. 已经绕开的用法（不需要等端口映射）

| 需求 | 原路径 | 现路径 | 实测 |
|---|---|---|---|
| 补 2 个断链模型（31.87 GiB） | MBP 下载 → 经 DERP 传过去（≈4.3 天） | **在 unit-mac-04 本地经 hf-mirror 下载** | 20–37 MB/s，≈25 分钟 |

⚠ 关键发现：unit-mac-04 **对 huggingface.co 不通**（http=000），但**对 hf-mirror.com 通**
（http=200）；`pypi.org` / `github.com` 也都通 ⇒ 那不是「整机没出网」，是 huggingface.co 单站不可达。
换镜像源后，31.87 GiB 的下载完全在本机完成，**这条慢链路不再是瓶颈**。

## 6. 带宽实测（留证）

| 路径 | 吞吐 |
|---|---|
| MBP → unit-mac-04（DERP 直连） | 0.052 / 0.092 / 0.082 MB/s（1 MB × 3 次） |
| MBP → unit-mac-03 → unit-mac-04（跳板） | 0.05 MB/s（10 MB 实测 195.6 s） |
| unit-mac-04 → hf-mirror.com（本机） | 20–37 MB/s |
| MBP 局域网直连（不可行） | MBP 192.168.31.202 vs unit-mac-04 192.168.77.204/192.168.1.75 → 不同广播域，ping 全不通 |

## 7. 备选（若网关不可改）

1. **接受 DERP 现状** —— 交互式请求（SSH、面板、tailnet 访问）完全够用；
   大文件一律走「在目标机本地下载 / 本地中转」。
2. **给 unit-mac-04 申请固定公网 IP** —— 彻底摆脱 NAT，直连天然成立。
3. **在单位网内找一台有公网口的常驻机做中继** —— 但 MBP 侧仍是跨公网，
   首跳还是 DERP，收益有限（实测跳板后仍 0.05 MB/s）。
