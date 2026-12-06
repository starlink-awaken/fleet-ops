# RUNBOOK · Tailscale 直连与带宽: 家网(MBP/192.168.31.x) ↔ 单位网(192.168.77.0/24)

> 状态（2026-12-05 14:20 复测）：
> ① 单位侧链路拓扑已完整测绘 —— **两层 NAT + 无 IPv6 + 对称 NAT**（§2）；
> ② **带宽瓶颈已定位在中继机，不在网关** —— 单位侧 Tailscale 走自建 DERP `901 bjc`（bd-bj / 120.48.23.127），
>    该机公网出口实测 **0.0998 MB/s ≈ 0.8 Mbps**，与 MBP→unit 实测 0.078 MB/s 吻合（§4）；
> ③ ⇒ **改中继一处即可拿 ≈ 5.8×**，不必等网关管理员（轨道 A）；直连仍需网关两层映射（轨道 B）。
>
> **✅ 2026-12-05 15:2x 更新：直连已恢复** —— `tailscale ping unit-mac-04` = `via 39.144.78.132:51478`（**direct，非 DERP**），
> 速率 **4.0 MB/s（拉）/ 5.3 MB/s（推）**，比 DERP 基线 0.075 MB/s **快 53 倍**；面板 unit-mac-03/04 双双 `status=ok / issues=[]`。
> 根因：**unit-mac-04 在 14:02:16 整机重启**（`kern.boottime` 实证），Tailscale 随重启未自启 ⇒ 离线 80 分钟；
> 恢复后 NAT 映射重建，打洞一次成功。**但 NAT 仍对称（`MappingVariesByDestIP=true`），直连是"当前成立"而非"机制上稳定"**
> ⇒ DERP 仍须保持可用（升配 derpMap 变成**防复发的保险**，不再是当前瓶颈）。
> 影响：交互式流量与跨网大文件此刻均正常；大文件仍建议走「在目标机本地下载」（轨道 C）。
> 需求分级与验收清单见 §6；已排除的路径见 §7；待你裁决的 3 件事见 §9。

---

## 1. 现象

```bash
$ tailscale ping --c 3 unit-mac-03
pong from unit-mac-03 (100.93.88.38) via DERP(bjc) in 53ms
direct connection not established
```

**同一台 unit-mac-03，同网段的 unit-mac-04 直连正常（LAN 内 1 ms）**
⇒ **Tailscale 本身没坏**，问题只出在「跨公网 + 硬 NAT」这一组合上。

⚠ **不是一台机的问题**：单位网**整段**都这样（§2 表）。

## 2. 单位侧链路拓扑（2026-12-05 实测，非推测）

```
  unit-mac-04  192.168.77.204 (en0) ─┐
  unit-mac-03  192.168.77.203 (en0) ─┤
  unit-mac-02  192.168.77.200 (en0) ─┼─► 飞鱼星 192.168.77.1   ← NAT #1
  unit-nas-01  192.168.77.x    (en0) ┘   MAC ec:6c:9f:ee:c6:84
                                          │ WAN = 192.168.1.179 (MAC ec:6c:9f:ee:c6:85)
  unit-mac-04  192.168.1.75    (en1) ─┐   │
                                          ▼
                             随身 WiFi 5G  192.168.1.1  ← NAT #2
                             MAC 24:ef:b4:54:10:5c
                             管理页 title「5G后台管理系统」，含 APN 设置项
                                          │
                                          ▼
                             运营商接入 172.21.1.1（私有接入段）
                                          │
                                          ▼
                             公网出口 39.144.78.132（AS56048 中国移动，北京）
```

| 观测项 | 值 | 判据 |
|---|---|---|
| 两台机的公网出口 | **同为 39.144.78.132** | `curl ifconfig.me/ip`（中枢） |
| bd-bj 看到的 SSH 来源 | **同为 39.144.78.132** | `journalctl -u sshd`（中枢推流） |
| 运营商接入段 | `172.21.1.1`（私有段） | traceroute（unit-mac-04 出发） |
| **IPv6** | **无**（两端 ping6 `2400:3200::1` 100% 丢，只有 ULA `fdaf::/64`） | ping6 / ifconfig |
| NAT 类型 | **对称**（`MappingVariesByDestIP=true`，两台皆是） | `tailscale netcheck` |
| 飞鱼星自动映射协议 | PCP 超时 / NAT-PMP refused / UPnP 0 设备 | 三协议逐项实测 |
| 随身 WiFi 自动映射协议 | 未验证（管理口无凭据，只读到有 APN 表单项） | — |
| mifi LAN 上第四台设备 | `192.168.1.168`（MAC ee:46:81:7:65:33），**未识别** | ARP（unit-mac-04） |
| 中枢的第二条上行 | `192.168.41.205/21` → 网关 `192.168.40.254`（ping 4–8 ms，**无 Web 管理口**） | unit-mac-03 en1 |

### 2.1 两层 NAT 的直接后果

外层入站包要抵达 unit-mac-04 的 tailscaled（UDP 41641），必须**两层都通**：

```
公网 UDP 41641 ──► [随身 WiFi 映射] ──► 飞鱼星 WAN 192.168.1.179 ──► [飞鱼星映射] ──► 192.168.77.204:41641
```

且 **回包路径必须对称**（源地址/端口一致），否则 WireGuard 端点校验失败。
⇒ 只在飞鱼星上配一条映射**不够**；飞鱼星 WAN 还会把源地址改成 192.168.1.179。

**更省的单层方案**：unit-mac-04 自己有第二块网卡 `en1 = 192.168.1.75`，**直连随身 WiFi**。
若把它的默认路由改走 `192.168.1.1`，则只需在随身 WiFi 上做**一条**映射
（公网 UDP 41641 → 192.168.1.75:41641），回包路径天然对称（源仍是 192.168.1.75，SNAT 成公网:41641）。
单位内网互访不受影响（那走 en0 直连，不经默认路由）。

## 3. 为什么直连打不通（两端 netcheck + 网关三协议逐项实测）

| 项 | 家网侧（MBP / 192.168.31.202） | 单位侧（unit-mac-03 / unit-mac-04） |
|---|---|---|
| 出口 IPv4 | 111.193.6.169 | 39.144.78.132 |
| **IPv6** | **有**（`2408:8207:5430:...`） | **无** |
| UDP | true | true |
| **MappingVariesByDestIP** | false（非对称） | **true（硬 NAT）** |
| **PortMapping** | UPnP / NAT-PMP / PCP ✅ | **空 ❌** |
| 网关 PCP(5351/udp) | **有响应（16 字节）** ✅ | **超时 ❌** |
| 网关 NAT-PMP(5351/tcp) | 超时 | **ConnectionRefused ❌** |
| 网关 UPnP(SSDP 1900) | — | **发现 0 个设备 ❌** |

**打洞为何必须"两侧端口都稳定"**：Tailscale 的 disco 靠"我观测到的你的公网 IP:端口"回打。
硬 NAT 按目的分配端口 ⇒ 观测到的端口不是 tailscaled 真正在用的端口 ⇒ 回打打空。
家网侧 PCP 把这个端口钉死了，单位侧没有 ⇒ 一侧稳定不够，**两侧都要**。

**设备的真实监听端口（配映射时别踩这个坑）**：

| 主机 | Tailscale 形态 | 版本 | **本地 UDP 监听端口** |
|---|---|---|---|
| unit-mac-04 | App Store / 系统扩展版 | 1.104.7 | **41641**（`netstat` 实测 `udp4 *.41641`） |
| unit-mac-03 | standalone `tailscaled --port 41642` | 1.104.5 | **41642**（不是 41641！） |

## 4. 带宽瓶颈的真实位置：**中继机，不是网关**（2026-12-05 14:05–14:20 实测）

单位侧 `tailscale netcheck` 显示最近 DERP = **`bjc`（Region 901）**；自建 DERP 区域与宿主对应关系：

| RegionID | Code | 宿主 | 域名 / IP | 出口实测（MBP 侧拉 25 MB） |
|---|---|---|---|---:|
| **901** | **bjc** | **bd-bj（百度云北京）** | `120.48.23.127` | **0.0998 MB/s（0.8 Mbps）** ← 单位侧正在用 |
| 900 | shanghai | tencent-sh（腾讯云上海） | `derp.fshwjw.top` → 43.142.115.242 | **0.452 MB/s（3.6 Mbps）** |

⇒ **bd-bj 的公网出口被限在约 1 Mbps**，而 MBP→unit-mac-04 实测 **0.078 MB/s** ≈ bd-bj 出口上限
⇒ **这一跳就是天花板**，与单位网关的 NAT 行为无关（NAT 只影响"能不能直连"，不影响"经中继能跑多快"）。
⇒ derper 进程本身健康（`systemctl is-active derper` = active，8443 在听，日志能看到单位侧
`39.144.78.132:41029` 的客户端连接）——**不是故障，是带宽配额**。

**⇒ 轨道 A 只需要把 `901` 指向一台出口更大的机器（或直接并到 `900`），无需碰单位网关。**

### 4.1 自建 DERP 宿主出口带宽排名（2026-12-05 14:15–14:25，MBP 侧拉 5–25 MB）

| 宿主 | 区域 / 角色 | 出口实测 | 相对现状 | 部署状态 |
|---|---|---:|---:|---|
| **bwg3**（BandwagonHost CN2 AI，LA） | 未挂 DERP | **1.000 MB/s（8 Mbps）** | **12.8×** | derper 未装；需新部署 + 证书 |
| **tencent-sh**（腾讯云上海） | **DERP 900 = `derp.fshwjw.top`** | **0.452 MB/s（3.6 Mbps）** | **5.8×** | derper 已在跑，证书/看门狗齐备 |
| **bj-aly**（阿里云北京） | 原 DERP 901（`derp-bj.fshwjw.top`，2026-12-03 停） | 0.417 MB/s（3.3 Mbps） | 5.2× | derper 二进制在，**service inactive/disabled**；⚠ 当年因「外部 TLS 携带 SNI 被 RST」迁走，别轻易复活 |
| hk-vm | Reality 节点 | 0.278 MB/s（2.2 Mbps） | 3.6× | 未挂 DERP |
| **bd-bj**（百度云北京） | **DERP 901 = `bjc`（单位侧在用）** | **0.0998 MB/s（0.8 Mbps）** | 1×（现状） | 正常运行 |
| tencent-sv | Reality 主力/跳板/看门狗 | 0.050 MB/s（0.4 Mbps） | 0.5× | 别选 |

**⇒ 推荐 A1b（成本最低、收益 5.8×、零部署）**：把 `derpMap.Regions."901"` 的节点
从 `120.48.23.127` 改成 `derp.fshwjw.top`（8443 / STUN 3478）——**与 900 同一台 tencent-sh**。
单位侧 netcheck 里 901 与 900 延迟都会变成 ~98 ms、任选其一，落到同一台机 ⇒ 0.45 MB/s。
**为保住双宿冗余**：把 bd-bj 保留为新区域 `902`（节点填 `120.48.23.127`），三区落在两台物理机上。

**⇒ A1c（极限带宽 12.8×）**：把 `901` 指到 `bwg3`（需先部署 derper + 证书 + 看门狗）。
代价：单位侧到 bwg3 是 LA 链路，RTT 明显高于北京/上海；Tailscale 按**延迟**选 DERP，
901 变成 ~180 ms 后单位会自动改挂 900（0.45 MB/s）⇒ **不迁 900 的话，单位侧拿不到 bwg3 的带宽**。

### 4.2 可直接复制的 derpMap 改法（控制台 Access Controls → Edit file）

> **本节的目标值已落仓**:`config/derp_map.toml` 是唯一的期望值声明,
> 改完控制台后跑 `uv run --script tools/derp_map_check.py` 核对(退出码 0 = 一致,
> 1 = 漂移并列出字段级差异)。下面这段 JSON 仍是"直接复制的成品", 但改完必须跑上面那条命令。

**当前原文**（客户端 `tailscale debug derp-map` 实读，2026-12-05）：

```json
"901": {
  "RegionID": 901, "RegionCode": "bjc", "RegionName": "Beijing",
  "Nodes": [
    { "Name": "bj", "RegionID": 901,
      "HostName": "120.48.23.127",
      "CertName": "sha256-raw:1b06763939ae1115429bca7f1eb55cf1a7c9c962dea37e4fb6ef78805b4d7593",
      "IPv4": "120.48.23.127", "STUNPort": 3478, "DERPPort": 8443 }
  ]
}
```

**改成（901 指向 tencent-sh）** —— 只动 HostName 与 CertName 两处，**必须换掉 CertName 指纹**，
否则仍按 bd-bj 的证书指纹校验、握手必失败：

```json
"901": {
  "RegionID": 901, "RegionCode": "bjc", "RegionName": "Beijing",
  "Nodes": [
    { "Name": "bj", "RegionID": 901,
      "HostName": "derp.fshwjw.top",
      "CertName": "sha256-raw:bd17d60d3b1243450f2b497f6a46fdd2f2c8f534aec76fdbb590b538450458b3",
      "STUNPort": 3478, "DERPPort": 8443 }
  ]
}
```

> tencent-sh derper 实测：`derper -hostname derp.fshwjw.top -a :8443 -stun-port 3478 -certmode manual -certdir /etc/derper`，
> 证书 CN=derp.fshwjw.top，`notAfter=Feb 21 09:49:20 2027`，raw SHA256=`bd17d60d…58b3`，
> 外部带 SNI 拨测 `https://derp.fshwjw.top:8443/` = **200**（0.177 s）。
> 嫌指纹麻烦也可以**整段删掉 `CertName` 字段**，客户端会走正常证书链校验。

**可选：把 bd-bj 留成冷备区域 `902`**（保住双宿，bd-bj 进程不动）：

```json
"902": {
  "RegionID": 902, "RegionCode": "bjc2", "RegionName": "Beijing-Cold",
  "Nodes": [
    { "Name": "bj2", "RegionID": 902,
      "HostName": "120.48.23.127",
      "CertName": "sha256-raw:1b06763939ae1115429bca7f1eb55cf1a7c9c962dea37e4fb6ef78805b4d7593",
      "IPv4": "120.48.23.127", "STUNPort": 3478, "DERPPort": 8443 }
  ]
}
```

**改完立刻验这四条**：

```bash
tailscale debug derp-map | grep -A8 '"901"'                 # 期望 HostName=derp.fshwjw.top、CertName=bd17d60d…
ssh unit-mac-03 '/Users/xiamingxing/.local/bin/tailscale netcheck | head -8'   # 期望 bjc 延迟与 shanghai 拉平(~60ms)
ssh unit-mac-03 'dd if=/dev/zero bs=1M count=8 2>/dev/null' | wc -c     # 期望 ~0.4 MB/s(改前 0.075)
tailscale status | grep -E 'unit-mac-0[34]'                # 期望 relay 标签落到 tencent-sh 那台
```

**回滚**：把 `901` 的 `HostName` 改回 `120.48.23.127`、`CertName` 换回 `1b067639…` 即恢复原状。

### 4.3 云侧提带宽（比改 derpMap 更省事，且保留双宿冗余）

bd-bj 的 0.8 Mbps 是**云侧公网带宽包**在限速，**不是实例规格、也不是本地整形**：
实测 `tc qdisc show dev eth0` = `mq` + `fq_codel`（无任何本地 rate 限制），
`ethtool eth0` Speed = Unknown（虚拟网卡），eth0 = `192.168.16.2/20` 私网 + EIP `120.48.23.127` 做 NAT。
⇒ 只能从百度云控制台扩 EIP 带宽。

**操作路径（官方）**：产品服务 → 弹性公网IP EIP → 实例列表 → `120.48.23.127` → 操作栏「调整带宽」
（或 BCC 实例详情页 → 调整带宽）→ 设定带宽 → 确认订单 → 支付。
**官方明确：仅变更带宽配置不重启实例、在线生效**（只有改 CPU/内存才自动重启）⇒ 不影响 derper/跳板/看门狗。

⚠ **升之前先看这个 EIP 的「计费方式」**：
- **按需按流量计费**的 EIP，峰值带宽被限在低位（常见 1 Mbps 量级），
  此时单纯「调大带宽数值」可能无效，**必须切成按带宽计费（固定带宽包）**；
- **包年包月** EIP：使用期内只支持**升**带宽，一次性扣费，不支持降。

**目标值**：5 Mbps ≈ 0.45–0.6 MB/s（与 tencent-sh 相当）；10 Mbps ≈ 0.9–1.1 MB/s（≈ 真直连水平）。
**线路类型不要动**：增强型 BGP（北京在支持地域，100–5000 Mbps，带宽费更便宜）**创建时确定、不可更改**，
为这次提速去换 EIP 线路类型不划算——只调带宽数值。

**各档位换算**（有效值按实测比例外推 ≈ 名义 × 0.8，SSH/TCP+加密开销后；升完必须实测复核）：

| 名义带宽 | 有效 | 相对现状 0.075 MB/s | 传 1 GB | 传 31.87 GiB |
|---:|---:|---:|---:|---:|
| 1 Mbps（现状） | 0.100 MB/s | 1× | 2.8 h | 95 h |
| 2 Mbps | 0.200 MB/s | 2.7× | 1.4 h | 47 h |
| 5 Mbps | 0.500 MB/s | 6.7× | 34 min | 19 h |
| **10 Mbps** | **1.000 MB/s** | **13×** | **17 min** | **9.5 h** |
| *单位 5G 上行天花板* | *1.07 MB/s* | — | — | — |
| *目标机本地拉（不经中继）* | *6.54 MB/s* | *87×* | *2.6 min* | *87 min* |

⇒ **10 Mbps 是中继侧的天花板**：再往上加带宽没有意义（中继带宽超过单位 5G 上行就不成为瓶颈），
真要再快只能走直连（轨道 B）或把大文件交给「目标机本地拉」（轨道 C）。
⇒ **2 Mbps 只是「不难受」，不是「够用」**：交互式流量本来就不缺（0.075 已够），
2 Mbps 带来的是体感，跨网传大文件依然要 1.4 h/GB，模型仍需走本地拉。

**验收**（升完在 MBP 上跑，与 §8 基线同口径）：

```bash
s=$(date +%s); ssh bd-bj 'dd if=/dev/zero bs=1M count=25 2>/dev/null' | wc -c; e=$(date +%s); echo "$((e-s))s"
ssh unit-mac-03 'dd if=/dev/zero bs=1M count=8 2>/dev/null' | wc -c     # tailnet 侧，基线 0.075 MB/s
```

### 4.4 IPv6 这条路：百度云支持，但对本链路不生效（2026-12-05 实测）

**产品侧支持**（官方文档）：EIP 有 IPv6 类型（"弹性公网 IPv6 是弹性公网 IP 的 IPv6 类型"），
BCC 绑定步骤 = VPC 分配 IPv6 网段（系统给 /56）→ 子网分配 /64 → 创建弹性公网 IPv6 EIP →
BCC 网卡页分配 IPv6 IP 并绑定 → **重启实例或 `dhclient -6`**；
同一 VPC 内「弹性公网 IPv6」与「IPv6 网关」不可并存；BCC API 亦有 `POST /v2/instance/addIpv6`（带 reboot）。

**但对本链路不生效，两条实测理由**：
1. **bd-bj 现在完全没有 IPv6**：只有 `fe80::f820:20ff:fe35:d14d/64` 链路本地，无全局地址、无 v6 路由，
   `ping6 2400:3200::1` → `Network is unreachable`。
2. **加了也不解决带宽**：DERP 中继里「中继 → 单位」那一腿走单位侧地址，而**随身 WiFi 不给 LAN 下发 IPv6**
   （unit-mac-04 的 en1 只有链路本地、en0 只有飞鱼星发的 ULA）⇒ 这一腿仍是 IPv4，
   仍被 bd-bj 的 0.8 Mbps 出口卡死。IPv6 最多救「中继 → MBP」那一腿（MBP 有 `2408:8207:5430:…` GUA），即**上传方向**。

**⇒ 真正值得试的 IPv6 直连在单位侧**：若随身 WiFi 能开 IPv6 PDN（看 APN 支持），
unit-mac-04 拿到 GUA IPv6 ⇒ Tailscale 走 IPv6 直连，**既不要端口映射也不要中继**，比轨道 B 干净。
需 mifi 后台权限 + APN 实测验证（未验证项，不要当既成事实）。




### 4.5 直连恢复实录（2026-12-05 14:02 → 15:23）

| 时刻 | 事件 | 证据 |
|---|---|---|
| 13:58 | unit-mac-04 netcheck 正常，MBP↔04 走 DERP(901/bd-bj) 0.075 MB/s | netcheck / 8MB 拉取实测 |
| **14:02:16** | **unit-mac-04 整机重启** | `sysctl kern.boottime` = Sat Dec 5 14:02:16 2026 |
| 14:02:22 | 中继侧见该节点 DERP 会话 read timeout | `journalctl -u derper`（bd-bj） |
| 14:02–15:1x | 机器活着、局域网正常（中枢 ping 0.8 ms、22 端口开），但 **Tailscale 未随之自启** ⇒ 离线 80 分钟 | 中枢 LAN 探测 + `tailscale status`（online=False, CurAddr 空） |
| 15:1x | Tailscale 被拉起 ⇒ **打洞一次成功，路径变 direct** | `tailscale status`：direct 39.144.78.132:51478 |
| 15:23 | 复测：拉 8 MB **4.000 MB/s**；推 16 MB **5.333 MB/s**；oMLX `/v1/models` **HTTP 200 / 0.22 s**；面板 unit-mac-03/04 双绿 | 同口径对照基线 0.075 MB/s ⇒ **53×** |
| 15:23–15:31 | 直连稳定性抽检 **6/6 全 direct**（46–55 ms），tx 61k→237k 持续增长 | 每 100 s 一次 `status`+`ping` |
| **15:32** | **unit-mac-04 掉回中继**（其余单位节点仍 direct） | `tailscale status` |
| 15:34 | bd-bj derper 见该节点新连接随即 `readFrameHeader … connection timed out`（同一 client tag `[3Nyta]`） | `journalctl -u derper` |
| **15:35** | **整机从单位局域网失联**：中枢 ping 5 次 0 回报、22 端口不再开（ARP 表仍有 MAC `bc:89:c1:d8:c4:ba`）；中枢自身 up 1 day、load 1.85 ⇒ **站点网络与 5G 正常，是这台机自己的问题** | 中枢 LAN 探测 |

### 4.5.1 结论更新（15:35）

1. **单位网的直连是整体成立的**：`unit-mac-01 / unit-mac-02 / unit-mac-03 / unit-net-01` 现在全部 **direct**
   （39.144.78.132:50000/50001/50002），家网↔单位网速率 **4.000 MB/s**。
   ⇒ **此前讨论的 derpMap 改法 / EIP 升配，当前已无必要**（瓶颈被 NAT 映射重建自行消解，53× 且零花费）。
   这两条降级为**备用中继的防复发保险**，按需再做。
2. **unit-mac-04 是唯一例外，且 90 分钟内二次故障**：15:18:58 起直连 → 15:32 掉回中继 → 15:34 中继会话超时 →
   15:35 **整机从局域网失联**。结合 15:23 采到的 `load averages: 9.97 7.73 4.36`，
   ⇒ 这不是网络问题，是**该机的主机健康问题**（疑似 oMLX 推理负载把机器压垮 → 崩溃/重启循环）。
   ⇒ 处置：**现场重启 + 查崩溃原因（oMLX 任务/内存/交换）**，而不是继续调网络参数。

**⚠ 根因链（15:18 补证闭合）**：整机重启后 **App Store 版 Tailscale 依赖图形登录会话**——
`who` 显示 console 登录时刻 = **Dec 5 15:18**，而 Tailscale 进程启动时刻 = **Sat Dec 5 15:18:58**（登录后 58 秒）；
系统扩展本身是 `[activated enabled]`，机器上**没有** standalone `tailscaled`。
⇒ 完整因果链：**14:02:16 重启 → 无人登录图形界面 → 用户态 Tailscale 不启动 → 离线 76 分钟 →
15:18 有人登录桌面 → 15:18:58 Tailscale 起来 → 重新 disco → 打洞一次成功 → 直连 + 4.0 MB/s**。
⇒ **结构性缺陷：unit-mac-04 每次重启/断电，只要没人登录图形界面，它就会失联**，这个坑会重复踩。

**⚠ 为什么说"脆弱"**：`netcheck` 仍报 `MappingVariesByDestIP=true`（对称 NAT）、`PortMapping` 空、无 IPv6。
直连成立是因为**当前这组 NAT 映射对两端恰好一致**；上游一次重拨/NAT 表刷新就可能退回 DERP。
⇒ **DERP 侧仍应把带宽补上**（升配 EIP 或改 derpMap），作为"下一次退回中继时不至于 0.075 MB/s"的保险。
⇒ **另一条必修项（已订正，见 §4.6）**：中枢/采集器 SSH 报 `Permission denied` 的**真实原因不是授权策略**——
读 authorized_keys 原文确认：中枢公钥（`SHA256:BFxp0lh…`，注释 `fleet-ops-M6`）与 MBP 公钥（`SHA256:OEfesj1…`）
**都在文件里且无 `from=` 限制**（此前用 awk 打印时把 `$3` 误读成 `from=`，结论作废）。
最可能是 **sshd 静默忽略了该文件**：`~/.ssh` / `authorized_keys` 权限或属主不合规，或开机脚本重写时写坏。
⇒ 现场 `chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys && chown xiamingxing ~/.ssh/authorized_keys`
即可让采集（走 LAN，不依赖 Tailscale）与带外同时恢复。

### 4.6 防复发：让 unit-mac-04 的 Tailscale 常驻（不依赖图形登录）

现状：unit-mac-04 用 **App Store 版**（用户态 App + 网络扩展 `io.tailscale.ipn.macsys.network-extension` 1.104.7），
**没有** standalone `tailscaled`；而同 fleet 的 unit-mac-03 走的是 root 下的 launchd daemon
（`/opt/homebrew/bin/tailscaled --state=/var/lib/tailscale/tailscaled.state --socket=/var/run/tailscale.brew.sock --port 41642`），
**重启即起、不依赖 GUI**。⇒ 两条修法：

| # | 方案 | 做法 | 代价 |
|---|---|---|---|
| 甲（**推荐，与 fleet 对齐**） | **换 standalone tailscaled** | 装 homebrew/pkgs 版 tailscaled → 以 root daemon 常驻（照 unit-mac-03 的 `--state/--socket/--port` 参数）→ 迁状态或用 auth key 重新 `tailscale up` → 停用/卸载 App Store 版（两者会争 utun 与扩展） | 需一次维护窗口；注意**端口要与现有一致**（unit-mac-04 现为 41641，unit-mac-03 为 41642） |
| 乙 | **开图形界面自动登录** | System Settings → Users & Groups → 自动登录 | 存口令；FileVault 环境下需另做开机解锁，否则重启后仍进不了系统 |
| 丙 | LaunchDaemon 包装 App Store 版 | —— | **不建议**：App Store 版设计上就是用户态，套 daemon 不解决依赖 GUI 的问题 |

配套（两项都待你点头）：
- **带外通道 / 采集通道（⚠ 2026-12-05 15:52 订正）**：读 unit-mac-04 的 `~/.ssh/authorized_keys` 原文后确认——
  **中枢的公钥（`SHA256:BFxp0lh…`，注释 `fleet-ops-M6`）与 MBP 的公钥（`SHA256:OEfesj1…`）都在文件里、且都没有 `from=` 限制**
  （此前用 awk 打印时把 `$3` 误读成 `from=`，已订正）。
  ⇒ 中枢/采集器 SSH 报 `Permission denied` **不是授权策略问题**，最可能是 **sshd 静默忽略了该文件**：
  `~/.ssh` 或 `~/.ssh/authorized_keys` 的权限/属主不合规（sshd 要求属主为本人、其它人不可写），
  或开机脚本重写该文件时写坏了权限。
  ⇒ 现场 10 秒修复：`chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys && chown xiamingxing ~/.ssh/authorized_keys`，
    然后中枢 `ssh 192.168.77.204 hostname` 应立即可用（**不必新增任何公钥行**）。
- **端口**：换 standalone 时保留 **41641**，别和 unit-mac-03 的 41642 混。

## 5. 三条处置轨道

### 轨道 A —— 中继侧（**不碰网关，我方可控，推荐先做**）

**A1（正解）**：把 tailnet `derpMap` 的 Region `901` 从 `120.48.23.127` 改指到高带宽宿主
（候选排名与推荐见 §4.1；**首选 `derp.fshwjw.top`（tencent-sh，0.452 MB/s，零部署）**）。

**执行次序（沿用 2026-12-03 那次 901 迁移的纪律，严禁倒序）**：
1. 目标机就位 derper + 证书 + 看门狗 → 外部 TLS/STUN 拨测通过（`tools/derp_tls_check.py` 同款）；
2. 改 `derpMap.Regions."901"` 的节点 → 保存；
3. 在 `control-01` 与单位侧节点跑 `tailscale netcheck`，确认 `901` 延迟与迁移正常；
4. 稳定 24 h 后再撤 bd-bj 的 derper（保留 `900` 兜底）。

**A2（过桥，勿长期用）**：临时停 bd-bj 的 derper，让客户端回落到 `900`（0.452 MB/s，≈ 5.8×）。
代价：DERP 退化为单点 + `derp_tls_check` 告警会响。**只作为 A1 上线前的临时加速**。

> ⚠ 改 `derpMap` 需 Tailscale Admin Console 权限（或 API token）——**这是唯一需要你授权的动作**。

### 轨道 B —— 网关侧（需要单位网络管理员凭据）

**B0（前置判定，不可跳过）**：在随身 WiFi 后台看**拨号/拨号成功后的 IP**：
- 若显示 **39.144.78.132（公网）** ⇒ 无运营商 CGNAT，端口映射可行 ⇒ 走 B1/B2；
- 若显示 **10.x / 100.64.x / 172.x（私有）** ⇒ **运营商 CGNAT**，端口映射**无意义** ⇒ 只能走 B3（换 APN/换上行）。

**B1（单层，推荐）**：让 unit-mac-04 默认路由走 `en1`（192.168.1.1），然后在随身 WiFi 上配
`公网 UDP 41641 → 192.168.1.75:41641`。回包对称、无需改飞鱼星。

**B2（双层，通用）**：两层都要配，且飞鱼星 WAN 务必设为**固定 IP**（不要 DHCP 飘）：

| 层 | 设备 | 外部 | 内部 IP | 内部端口 |
|---|---|---|---|---|
| 外 | 随身 WiFi 192.168.1.1 | 公网 UDP **41641** | 192.168.1.179（飞鱼星 WAN） | 41641 |
| 内 | 飞鱼星 192.168.77.1 | UDP 41641（来自 192.168.1.179） | 192.168.77.204 | **41641**（unit-mac-04） |
| 内 | 飞鱼星 192.168.77.1 | UDP 41642 | 192.168.77.203 | **41642**（unit-mac-03，中枢） |

**B3（换上游 / 换 APN）**：随身 WiFi 后台有 **APN 设置项**（已确认表单存在）。
若 B0 判定为 CGNAT：换能给公网 IP 的 APN（cmnet / 专网类），或把飞鱼星的默认上行从"随身 WiFi"切到
**CPE** 或 **单位 WiFi**（这两条目前未启用；中枢 `192.168.40.254` 那条上行可能就是其中之一，
值得先查清它是不是给公网 IP + 非对称 NAT —— **若是，单位侧可能根本不用做映射**）。

> ⚠ 端口映射会把该节点的 Tailscale 端点暴露到公网 UDP 上。WireGuard 认证仍然生效
> （没有正确密钥建不起会话），但请确认单位网的出口策略允许这条映射。
> ⚠ 若目标机内网地址会变，请同时用 DHCP 保留固定地址。

### 轨道 C —— 工程绕过（**现在就可用，不等任何人**）

大文件一律走「让目标机从公网源直接拉」：unit-mac-04 实测 6.54 MB/s，
31.87 GiB 约 80 分钟（上次用 hf-mirror + 并发分块实测 25 分钟）。
**关键旁证**：unit-mac-04 对 `huggingface.co` 不通（http=000），但对 `hf-mirror.com` 通（http=200），
`pypi.org` / `github.com` 也都通 ⇒ 那不是「整机没出网」，是 huggingface.co 单站不可达。

## 6. 验收清单

```bash
# ① 中继侧（轨道 A 生效）：单位侧 netcheck 的 DERP 归属与延迟
ssh unit-mac-03 '/Users/xiamingxing/.local/bin/tailscale netcheck | head -8'
#    期望：901/bjc 仍最近但底层宿主已换；或客户端自动改挂 900

# ② 带宽复测（轨道 A 前 0.078 MB/s，轨道 A 后目标 ≈ 0.4 MB/s）
ssh unit-mac-03 'dd if=/dev/zero bs=1m count=15 2>/dev/null | ssh root@120.48.23.127 "cat > /dev/null"'   # 单点上下行
# 或直接在单位侧对 MBP 的 tailnet IP 做吞吐脚本

# ③ 直连（轨道 B 生效）：单位侧硬 NAT 特征应消失
ssh unit-mac-04 '/Applications/Tailscale.app/Contents/MacOS/Tailscale netcheck | grep -E "MappingVariesByDestIP|PortMapping"'
#    期望: MappingVariesByDestIP: false   PortMapping: 有映射

# ④ 家网侧应看到直连端点
tailscale ping --c 3 unit-mac-04
#    期望: pong from unit-mac-04 (...) via 39.144.78.132:41641 in 1ms

# ⑤ 面板/推理端到端仍正常
curl -s --noproxy '*' --max-time 60 http://unit-mac-04.starling-lungfish.ts.net:4000/v1/models
```

**回滚**：轨道 A 改回 `derpMap` 即回退；轨道 B 删掉映射即可，Tailscale 会自动回退 DERP，无残留状态。

## 7. 已排除的路径（别再重复排查）

| 假设 | 实测结果 | 判据 |
|---|---|---|
| 网关支持 PCP | **超时**（192.168.77.1:5351/udp 6 s 无响应） | ❌ |
| 网关支持 NAT-PMP | **ConnectionRefused**（不是超时，是明确拒绝） | ❌ |
| 网关支持 UPnP | **SSDP 发现 0 个设备** | ❌ |
| 单位侧能用 IPv6 直连 | **两端都没有公网 IPv6**（只有 ULA），ping6 全丢 | ❌ |
| unit-mac-04 走第二块网卡 en1 就能绕开 | en1 = 192.168.1.75 确实直连随身 WiFi，但**默认路由仍走飞鱼星**，不改路由则回包路径不对称 ⇒ 须配合轨道 B1 | ⚠ 半成立 |
| 家网 ↔ 单位网 有 LAN 直连 | 双向 TCP 全 timeout（MBP→192.168.77.203/204；中枢→192.168.31.202/184） | ❌ |
| 经 unit-mac-03 跳板能提速 | 首跳仍是 DERP，实测仍 0.05–0.08 MB/s | ❌ |
| 「单位侧能到家网」所以能直连 | `tailscale status` 里那条 `direct 192.168.31.184:41642` 是**陈旧 endpoint 记录**；实测 `tailscale ping` 对 home-mac-01 同样是 DERP | ❌ |
| derper 是不是坏了 | `active` + 8443 在听 + 日志见单位侧连接 ⇒ 是**带宽配额**不是故障 | ❌ |

## 8. 带宽实测台账（2026-12-05 14:05–14:20）

| 路径 | 方向 | 吞吐 | 含义 |
|---|---|---:|---|
| MBP → tencent-sh | 家网**上行** | **6.25 MB/s** | 家网推流上限（比上轮 1.27 高很多） |
| MBP → tencent-sh | 家网下行 | 0.452 MB/s | ⚠ tencent-sh 出口上限 3.6 Mbps |
| MBP → bd-bj | 家网下行 | **0.0998 MB/s** | ⚠ **bd-bj 出口上限 0.8 Mbps ← 现状天花板** |
| MBP → bwg3 / hk-vm / tencent-sv | 家网下行 | 1.000 / 0.278 / 0.050 MB/s | 中继候选排名见 §4.1 |
| 中枢 → bd-bj | 单位侧**上行** | **1.07 MB/s**（15 MB/14 s） | 单位 5G 推流上限 |
| unit-mac-04 → hf-mirror | 单位侧下行 | **6.54 MB/s** | 单位侧拉流很快 |
| **MBP → unit-mac-04(DERP)** | 家网→单位 | **0.078 MB/s** | ← 现状，与 bd-bj 出口吻合 |
| MBP ↔ unit-mac-03(DERP) | — | 40–70 ms 延迟，同样无直连 | 整段同病 |

**理论上限对照**：
- 轨道 A（换中继到 3.6 Mbps 机）：≈ **0.45 MB/s** ⇒ 现状的 **≈ 5.8 倍**
- 轨道 B（真直连）：推 min(家网上行 6.25, 单位下行 6.54) ≈ **1.0 MB/s**；拉 min(单位上行 1.07, 家网下行) ≈ **0.7 MB/s**
  ⇒ 现状的 **≈ 9–13 倍**，延迟 58 ms → 1 ms
- 轨道 C（本地拉）：**6.54 MB/s**，与链路无关

## 9. 事故与待决（2026-12-05）

### 9.1 unit-mac-04 于 14:02 前后从 tailnet 掉线（**已于 15:1x 恢复**，详见 §4.5）

| 事实 | 判据 |
|---|---|
| 机器本身活着：LAN 内 ping 0.5 ms、22 端口开 | 中枢 → 192.168.77.204 |
| tailnet 侧 `offline, last seen 11m`，计数已重置（tx 1404 rx 0） | `tailscale status`（MBP） |
| derper 侧 14:02:22 见该节点连接 `read tcp ...->39.144.78.132:41029: connection timed out` | `journalctl -u derper`（bd-bj） |
| 中枢 / unit-mac-02 / unit-nas-01 均无法登入它 | 三跳 `ssh 192.168.77.204` 全 `Permission denied` |
| ~~推断~~：`authorized_keys` 带 `from=` 限制只放行 tailnet 段 | ❌ **已订正**：15:25 进机读原文，两把公钥都在且无 `from=`；真因疑为 sshd 因权限/属主不合规而忽略该文件（§4.6） |

⇒ **已恢复**：Tailscale 被拉起后打洞成功，路径转 direct、速率 4.0–5.3 MB/s（§4.5）。
⇒ 由此**订正运维规范**：单位侧节点的 `authorized_keys` 要保证
`~/.ssh` = 700、`authorized_keys` = 600、属主为本人（否则 sshd 静默忽略 ⇒ 带外与采集双盲）；
必要时再补 `from="192.168.77.0/24"`（LAN 兜底）。

### 9.2 需要你裁决的 3 件事

1. **轨道 A 的 `derpMap` 变更授权**（Tailscale Admin Console / API）——
   改 `derpMap.Regions."901"` 的节点为 `derp.fshwjw.top`（推荐 A1b，见 §4.1），
   并把 bd-bj 保留为 `902` 保住双宿冗余。**不改这条，单位侧带宽就卡在 0.8 Mbps。**
2. **单位网络管理员凭据**（飞鱼星 + 随身 WiFi 后台）——用于 B0 判定 CGNAT 与 B1/B2 配映射。
   仓库纪律仍是「不登录不猜口令」，**未获授权前只做只读探测**。
3. **飞鱼星另外两条上行（CPE / 单位 WiFi）哪条能给公网 IP** —— 若能，轨道 B 可能整个省掉。
