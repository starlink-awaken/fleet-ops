# hosts/vps-observer —— 云端 VPS 固定观察器脚本

## 这是什么

云端 VPS（`inventory/hosts.toml` 里 `zone=cloud` 且 `role=vps` 的 8 台）的安全面**不走通用探针**，
走的是"固定观察者"通道：

```
中枢 unit-mac-03 ──专用密钥 + forced command──▶ VPS 上的 fleet-vps-observer 账号
                                                    │
                                          fleet-vps-probe-v1   (汇总脚本)
                                                    │
                                          read-security        (安全角只读取面)
                                                    │
                                    key=value 行 ──▶ 中枢 parse_vps_observer()
```

为什么走独立通道：这 8 台是公网机器，探测不能用采集账号的中枢权限，必须用最小权限的专用观察者账号。

## 现场位置

| 文件 | 远端路径 |
|---|---|
| `fleet-vps-probe-v1` | `/usr/local/libexec/work-agent-vps-observer/fleet-vps-probe-v1` |
| `read-security` | `/usr/local/libexec/work-agent-vps-observer/read-security` |

**2026-12-05 之前这两个文件只在机器上，仓库里没有副本** ⇒ 改一次口径要在 8 台机器上手改，
且没有任何记录能证明"改了什么、改全了没"。现在仓 = 真源，机器上是部署产物。

## 产出的字段

| 字段 | 含义 | 消费方 |
|---|---|---|
| `pwauth=0\|1` | sshd 密码认证是否开启 | `parse_vps_observer` → `breaches()` 的 `pwauth` 检查 |
| `f2b=up\|down` | Fail2ban 是否在跑 | `breaches()` 的 `f2b` 检查 |
| `sshbrute_today=N` | 今日失败登录累计 | **趋势指标**，不再告警 |
| `sshbrute_10m=N` | 近 10 分钟失败登录数 | **告警源**（`config/thresholds.toml` 的 `[sshbrute_10m]`） |

> ⚠ 字段是**严格白名单**：中枢 `parse_vps_observer()` 里
> `allowed = required | (I9_OPTIONAL - {"respire_ready"}) | VPS_SECURITY_FIELDS`，
> 多一个没登记的字段 ⇒ 抛 `ValueError` ⇒ 该 VPS 的**整份观测被判废**（不是"忽略这个字段"）。
> ⇒ **改观察者产出的字段，必须同时改中枢的白名单**，且顺序是：先中枢，后观察者。

## 部署

```bash
scripts/sync_vps_observer.sh --check     # 只比对漂移，不写任何东西（退出码 1 = 有漂移）
scripts/sync_vps_observer.sh --apply      # 部署 read-security（先备份 .bak-<时间戳>，装完当场自检）
scripts/sync_vps_observer.sh --apply --host bd-bj
```

主机清单来自 `inventory/hosts.toml`，不在脚本里另抄一份。

## ⚠⚠⚥ 前置条件：云端 VPS 必须能解析【中枢的 home DERP】

观察者通道走的是 **tailnet**，而 tailnet 的中继路径要求**双向**：

- 正向腿：中枢 → 对端 home DERP（`tailscale ping` 走的就是这条 ⇒ ⇒ **ping 通**）
- 反向腿：对端 → 中枢 home DERP（中枢的家 = region 901 `bjc` = `derp.fshwjw.top:8443`）

⇒⇒ **ping 通但 TCP(22) 不通**，就是这个前置条件没满足的**指纹**（不是中继抖动，也不是机器宕机）。

⚠⚠⚥ 阿里云 ECS 特别容易踩：它的内网 DNS 是 `100.100.100.100` —— 落在 `100.64.0.0/10` 里，
而 Tailscale 把整段 `100.64.0.0/10` 路由到 `tailscale0` ⇒⇒ 那台机器**所有公网域名**都解析不了
（实测 `aly` / `bj-aly`：`dig @223.5.5.5` 正常，但系统解析器一个都用不上）⇒⇒ tailscaled 连不上
`derp.fshwjw.top` ⇒⇒ 反向腿断 ⇒⇒ 观察者 SSH 探针超时。

⇒⇒ 修法：在那台机器的 `/etc/hosts` 钉一行 `43.142.115.242 derp.fshwjw.top`（只影响这一个名字，
不动解析器、不动路由 ⇒⇒ 影响面 = 一行 hosts 记录）。

```bash
scripts/sync_derp_dns_pin.sh --check      # 只查不写：谁解析不了、谁的钉子过期了
scripts/sync_derp_dns_pin.sh --apply       # 装钉子（备份 /etc/hosts + 幂等 + 只动那一行）
```

⇒⇒ 主机名**从 `config/derp_map.toml` 派生**（不另抄名单），IP 在**本机**用公网 DNS 解析
（不写死）⇒⇒ DERP 换 IP 时钉子会漂移并被 `--check` 抓到。
⇒⇒ 新接入的云 VPS 由 `tools/onboard-cloud-vps-tailscale.sh` **当场**装好。

## 现场差异（2026-12-05 实测）

- `read-security` 的 `sshd -T` **必须带 `-C` 连接测试参数**：带 `Match User` 段的配置
  （实测 `aly`）会直接报 `'Match User' in configuration but 'user' not in connection test
  specification`，读不到 `passwordauthentication` ⇒ `pwauth` 整行不输出。
- `lastb -a -s "-10 minutes"` 的相对时间窗在 7/7 台可解析的 VPS 上都可用
  （实测底噪：bd-bj 26~44 / 10min，tencent-sh 0~1，tencent-sv 3，hk-vm 3，aly 2，bj-aly 0，bwg3 0）。
- `bwg2`（`status=optional`）当前不可达，脚本按"非在役"跳过，不算漂移。
- `tencent-light-01` 不在本仓 `inventory/hosts.toml` 的云端清单里（中枢采集器仍按固定观察者
  通道采它），所以本脚本不覆盖它。
