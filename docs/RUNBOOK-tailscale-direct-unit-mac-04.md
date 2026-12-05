# RUNBOOK · Tailscale 直连: 家网(MBP/192.168.31.x) ↔ 单位网(192.168.77.0/24)

> 状态：**软件侧已穷举排除，唯一变量是单位网关 `192.168.77.1` 的硬 NAT + 无任何自动端口映射协议**（2026-12-05 13:29 复测）
> 影响：这条链路上带宽 0.05–0.09 MB/s、延迟 58 ms；交互式流量（SSH / 面板 / oMLX 推理）完全可用，
> 大文件一律走「在目标机本地下载 / 本地处理」（见 §6）。
> 需求分级与验收清单见 §4；已排除的路径见 §5。

---

## 1. 现象

```bash
$ tailscale ping --c 3 unit-mac-04
pong from unit-mac-04 (100.73.85.45) via DERP(bjc) in 58ms
pong from unit-mac-04 (100.73.85.45) via DERP(bjc) in 59ms
pong from unit-mac-04 (100.73.85.45) via DERP(bjc) in 59ms
direct connection not established
```

**同一台 unit-mac-04，同网段的 unit-mac-03 直连正常（LAN 内 1 ms）**
⇒ **Tailscale 本身没坏**，问题只出在「跨公网 + 硬 NAT」这一组合上。

⚠ **不是一台机的问题**：单位网**整段**都这样（§2 表）。

## 2. 根因（两端 netcheck + 网关三协议逐项实测）

| 项 | 家网侧（MBP / 192.168.31.202） | 单位侧（unit-mac-03 / unit-mac-04） |
|---|---|---|
| 出口 IPv4 | 111.193.6.169 | 39.144.78.132（单位网关的公网 IP） |
| UDP | true | true |
| **MappingVariesByDestIP** | false（非对称） | **true（硬 NAT）** |
| **PortMapping** | UPnP / NAT-PMP / PCP ✅ | **空 ❌** |
| 网关 PCP(5351/udp) | **有响应（16 字节）** ✅ | **超时 ❌** |
| 网关 NAT-PMP(5351/tcp) | 超时 | **ConnectionRefused ❌** |
| 网关 UPnP(SSDP 1900) | — | **发现 0 个设备 ❌** |

⇒ **家网侧已经是好的**（PCP 可用 ⇒ 端口映射稳定），**只差单位侧**。
⇒ 单位网关 `192.168.77.1` **三种自动映射协议一个都不支持** ⇒ Tailscale 无法自建映射
⇒ 硬 NAT 下公网端口随机（unit-mac-03 = 24153、unit-mac-04 = 24134）⇒ 双方打洞对不上 ⇒ 只能 DERP。

**打洞为何必须"两侧端口都稳定"**：Tailscale 的 disco 靠"我观测到的你的公网 IP:端口"回打。
硬 NAT 按目的分配端口 ⇒ 观测到的端口不是 tailscaled 真正在用的端口 ⇒ 回打打空。
家网侧 PCP 把这个端口钉死了，单位侧没有 ⇒ 一侧稳定不够，**两侧都要**。

## 3. 设备的真实监听端口（配映射时别踩这个坑）

| 主机 | Tailscale 形态 | 版本 | **本地 UDP 监听端口** |
|---|---|---|---|
| unit-mac-04 | App Store / 系统扩展版 | 1.104.7 | **41641**（`netstat` 实测 `udp4 *.41641`） |
| unit-mac-03 | standalone `tailscaled --port 41642` | 1.104.5 | **41642**（不是 41641！） |

⇒ 静态映射的**内部端口必须写各自真实监听的端口**：unit-mac-04 → `41641`；
unit-mac-03 → `41642`。

## 4. 需要单位网络管理员做什么（三级，按省事程度）

单位网关 `192.168.77.1` 有 Web 管理界面（80 / 443，登录页，证书 `Default Company Ltd` 自签），
⇒ 管理员**可以**手工建静态映射。下面按推荐顺序：

### 甲（首选）—— 开启 UPnP / NAT-PMP / PCP 任一

在网关上打开任一自动端口映射协议 ⇒ **单位网所有节点自动打洞**，将来加机零维护、零后续申请。
（实测三种现在都没开/不支持。）

### 乙（次选）—— 一条端口段映射覆盖整段

| 项 | 值 |
|---|---|
| 协议 | **UDP**（TCP 映射对 Tailscale 无效） |
| 外部端口段 | **41641 – 41660**（一台机一个端口，单位网关整段共用一个公网 IP，外部端口不能重复） |
| 内部 | `192.168.77.0/24` 内对应主机 |
| 内部端口 | 各机真实监听端口（见 §3） |

⇒ 单位网 20 台节点一次到位。

### 丙（最小可执行）—— 单机静态映射

| 目标 | 外部 | 内部 IP | 内部端口 | 说明 |
|---|---|---|---|---|
| 只要 oMLX 集群直连 | UDP **41641** | 192.168.77.204 | **41641** | unit-mac-04 |
| 要整条舰队链路直连 | UDP **41641** | 192.168.77.203 | **41642** | unit-mac-03（中枢）；直连后采集/心跳/面板后端整体受益 |

> ⚠ 做端口映射等于把该节点的 Tailscale 端点暴露到公网 UDP 上。Tailscale 的 WireGuard 认证仍然生效
> （没有正确密钥建不起会话），但请确认单位网的出口策略允许这条映射。
>
> ⚠ 若目标机内网地址会变，请同时用 DHCP 保留固定地址。

### 丁（兜底，不等网关）—— 接受 DERP

交互式请求（SSH、面板、tailnet 访问、oMLX 推理）实测够用：
DERP 58 ms；oMLX 端到端真实回答（MBP → tailscale serve → :4000 → mlx_lm）**1.14 s**。
大文件一律走「在目标机本地下载 / 本地处理」。

## 5. 已排除的路径（别再重复排查）

| 假设 | 实测结果 | 判据 |
|---|---|---|
| 网关支持 PCP | **超时**（192.168.77.1:5351/udp 6 s 无响应） | ❌ |
| 网关支持 NAT-PMP | **ConnectionRefused**（不是超时，是明确拒绝） | ❌ |
| 网关支持 UPnP | **SSDP 发现 0 个设备** | ❌ |
| unit-mac-04 走第二块网卡 en1 就能绕开 | en1 = 192.168.1.75 / 网关 192.168.1.1；该网关 NAT-PMP refused、PCP 超时；**MBP → 192.168.1.75 全 timeout** | ❌ |
| 家网 ↔ 单位网 有 LAN 直连 | 双向 TCP 全 timeout（MBP→192.168.77.203/204；中枢→192.168.31.202/184） | ❌ |
| 经 unit-mac-03 跳板能提速 | 首跳仍是 DERP，实测仍 0.05 MB/s | ❌ |
| 「单位侧能到家网」所以能直连 | `tailscale status` 里那条 `direct 192.168.31.184:41642` 是**陈旧 endpoint 记录**；实测 `tailscale ping` 对 home-mac-01 同样是 DERP | ❌ |

## 6. 验收清单（映射加好后逐条跑）

```bash
# ① 单位侧：硬 NAT 特征应消失
ssh unit-mac-04 '/Applications/Tailscale.app/Contents/MacOS/Tailscale netcheck | grep -E "MappingVariesByDestIP|PortMapping"'
#    期望: MappingVariesByDestIP: false   PortMapping: 有映射

# ② 家网侧：应看到直连端点, 而不是 DERP
tailscale ping --c 3 unit-mac-04
#    期望: pong from unit-mac-04 (...) via 39.144.78.132:41641 in 1ms
#    而不是: via DERP(bjc) ... / direct connection not established

# ③ 带宽复测(映射前 0.05–0.09 MB/s)
tailscale nc -z 100.73.85.45 41641   # 或用 1 MB × 3 的吞吐脚本
#    期望: 跳到局域网级

# ④ 面板/推理端到端仍正常
curl -s --noproxy '*' --max-time 60 http://unit-mac-04.starling-lungfish.ts.net:4000/v1/models
```

**回滚**：删掉映射即可，Tailscale 会自动回退 DERP，无残留状态。

## 7. 带宽实测（2026-12-05 13:40–13:55 复测，用于算清"加映射能换回多少"）

| 路径 | 方向 | 吞吐 | 含义 |
|---|---|---:|---|
| MBP → 公网 VPS(bd-bj) | 家网**上行** | **1.27 MB/s** | 家网推流上限 |
| MBP ← hf-mirror | 家网**下行** | **0.727 MB/s** | 家网拉流上限 |
| 公网 VPS(bd-bj) → MBP | VPS **出口** | **0.092 MB/s** | ⚠ bd-bj 出口被限速约 1 Mbps |
| unit-mac-04 → hf-mirror | 单位侧下行 | **6.54 MB/s** | 单位侧很快 |
| 中枢 → 公网 VPS(bd-bj) | 单位侧上行 | **1.14 MB/s** | 单位侧推流上限 |
| **MBP → unit-mac-04(DERP)** | 家网→单位 | **0.078 MB/s**（10 MB 实测 129 s） | ← 现状，**瓶颈在中继那一跳** |
| MBP ↔ unit-mac-03(DERP) | — | 40–70 ms 延迟，同样无直连 | 整段同病 |

**⇒ 加一条 UDP 映射（走直连）后的理论吞吐**：
- 推（家网→单位）：min(家网上行 1.27, 单位侧下行 6.54) ≈ **1.2 MB/s** ⇒ **≈ 16 倍**
- 拉（单位→家网）：min(单位侧上行 1.14, 家网下行 0.727) ≈ **0.7 MB/s** ⇒ **≈ 8 倍**
- 延迟：58 ms → 1 ms

**⇒ 别走"借公网 VPS 中转"这条路**：中转机若选 bd-bj，其出口被限到 ~1 Mbps
（实测 0.092 MB/s），比直连还差；除非另选一台出口不限速的 VPS。

**⇒ 大文件的正解仍然是「让目标机从公网源直接拉」**：unit-mac-04 实测 6.54 MB/s，
31.87 GiB 约 80 分钟（上次用 hf-mirror + 并发分块实测 25 分钟）。

**关键旁证**：unit-mac-04 对 `huggingface.co` 不通（http=000），但对 `hf-mirror.com` 通（http=200），
`pypi.org` / `github.com` 也都通 ⇒ 那不是「整机没出网」，是 huggingface.co 单站不可达。
换镜像源后 31.87 GiB 的下载完全在本机完成，**这条慢链路不再是瓶颈**。

