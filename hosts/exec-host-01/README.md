# hosts/exec-host-01 —— 单位虚拟化宿主 02 上的控制面代理与三条 SOCKS5 隧道

## 这台机在单位实验网里的角色

exec-host-01(台账 id `exec-host-01` / access_name `unit-hv-02` / alias `um870`,见
`inventory/hosts.toml`)是单位实验网的**控制面出口宿主**。它上面跑三样东西:

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| 它是单位实验网的虚拟化宿主, 也在单位实验网 LAN 上 | `grep -A 20 'id = "exec-host-01"' inventory/hosts.toml` | `role = "hypervisor"`, `zone = "lab"`, `lan_ip = "192.168.77.10"`, `os = "linux"` |
| 它是四台单位实验网 mac 的 Tailscale 控制面代理宿主 | `grep -c 'ts-controlplane-proxy' hosts/exec-host-01/systemd/ts-controlplane-proxy.service` | 代理监听 `192.168.77.10:17890` 与 `127.0.0.1:17890` |
| 它是三条 SSH SOCKS5 隧道的宿主 | `ls hosts/exec-host-01/systemd/ts-proxy-tunnel-*.service` | `sv` / `hk` / `wg-hk` 三条隧道 unit |
| 它是隧道健康守护脚本的宿主 | `grep -n 'TUNNEL_MIN_RESTART_INTERVAL' tools/ts_proxy_watchdog.sh` | watchdog 由本机定时器周期性拉起(脚本在仓库 `tools/ts_proxy_watchdog.sh`) |

⇒ ⇒ 三条隧道全断 = 四台 mac 同时掉出 tailnet, 所以这台机上的任何「重启动作」都不是本地
小事, 它会直接影响对端 VPS 的登录频率与封禁判定。

## 端口表

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| 控制面 HTTP CONNECT 代理入口 | `ss -ltn \| grep 17890` | `LISTEN 192.168.77.10:17890` + `LISTEN 127.0.0.1:17890` |
| SOCKS5 上行: tencent-sv(43.173.115.36) | `ss -ltn \| grep 17891` | `LISTEN 127.0.0.1:17891` |
| SOCKS5 上行: hk-vm(143.203.52.36, 备份) | `ss -ltn \| grep 17892` | `LISTEN 127.0.0.1:17892` |
| SOCKS5 上行: hk-vm over WireGuard(10.200.77.1, 主) | `ss -ltn \| grep 17893` | `LISTEN 127.0.0.1:17893` |

代理侧三条 SOCKS 的**优先级顺序固定为 17893 -> 17891 -> 17892**(主 -> 备 -> 备)。

## unit 与 drop-in 的关系

仓内落了**两类** drop-in, 共 4 个文件(代理直连降级 1 个 + 隧道退避 3 个):

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| 代理 base unit 仍然带禁用直连降级的旧参数 | `grep -n 'no-direct-fallback' hosts/exec-host-01/systemd/ts-controlplane-proxy.service` | base unit 原文未改, 旧参数仍在 |
| 线上真正生效的是代理 drop-in | `grep -n 'ExecStart' hosts/exec-host-01/systemd/dropins/ts-controlplane-proxy.service.d/10-direct-fallback.conf` | drop-in 先用空 `ExecStart=` 清空旧值, 再给出不带该参数的新 ExecStart |
| 三条隧道的退避靠 drop-in 落地 | `grep -rn 'RestartSec' hosts/exec-host-01/systemd/dropins/` | 三个 `10-backoff.conf` 各写 `RestartSec=30` |
| base unit 的旧退避值仍在 | `grep -n 'RestartSec' hosts/exec-host-01/systemd/ts-proxy-tunnel-*.service` | `sv`/`wg-hk` 是 `RestartSec=1`, `hk` 是 `RestartSec=2` |

⇒ ⇒ **线上生效的是 drop-in, base unit 仍保留旧的 `--no-direct-fallback` 与旧的退避值。**
读 base unit 会以为「配置已经改过了」, 那是误读; 判据一律用 `systemctl cat <unit>` 与
`systemctl show <unit> -p ExecStart -p RestartSec`。

## 2026-12-08 13:00-14:40 三条隧道全灭: 实测故障链

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| 触发源是我们自己的隧道重启风暴 | `grep -n 'RestartSec' hosts/exec-host-01/systemd/ts-proxy-tunnel-sv.service` | base unit `RestartSec=1` + `StartLimitIntervalSec=0` => 每秒一次 root SSH 登录尝试, 持续数小时 |
| tencent-sv 侧腾讯云云镜据此判定暴力破解并封禁我们出口 IP | `grep -n 'ttl:7260' /usr/local/qcloud/YunJing/log/hids.log`(在 tencent-sv 上) | `13:01:14 task:add rules:[saddr:"39.144.78.132" port:22 ttl:7260] len:1 push:true`, `13:11:23 task:add ... ttl:7260` |
| 封禁落成两条 REJECT, 客户端表现为 Connection refused | `iptables -S YJ-FIREWALL-INPUT \| grep 39.144.78.132`(在 tencent-sv 上) | tcp/22 与 udp/22 各一条 `-j REJECT --reject-with icmp-port-unreachable` |
| hk-vm 侧是另一种表现: 无封禁, 但 SSH 握手超时 | `iptables -S \| grep 39.144.78.132`(在 hk-vm 上) | 命中 0; TCP 22 可连, 握手超时 |
| 代理把隧道全断放大成控制面全灭 | `journalctl -u ts-controlplane-proxy.service \| grep FAIL` | `ERROR [FAIL] ... socks5://127.0.0.1:17893 -> ConnectionRefusedError`(17891/17892 同); e2e `curl --proxy http://127.0.0.1:17890 https://controlplane.tailscale.com/` => `HTTP 000 / CONNECT tunnel failed, response 502` |
| 直连退路本身是好的 | `curl --noproxy '*' https://controlplane.tailscale.com/`(在 exec-host-01 上) | HTTP 302, 耗时 0.57s / 0.86s / 1.16s / 2.68s / 4.03s / 7.36s |
| 数据面当时未断 | `tailscale ping`(四台 mac 之间) | 1-6ms, `BackendState=Running`, `Health=[]` |

⇒ ⇒ 真正的失败面是「隧道断了就彻底没有退路」, 所以修复要同时做两件事: **别再制造重启风暴**
(隧道退避), 以及 **断了还有退路**(代理直连降级)。

## 已落地的修复(线上已生效, 仓内本目录是 SSOT)

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| 三条隧道加退避 drop-in | `systemctl cat ts-proxy-tunnel-sv.service`(在 exec-host-01 上) | drop-in `[Service] RestartSec=30`, 保留自动恢复, 只把每秒重试降为每 30 秒一次 |
| 代理加直连降级 drop-in | `systemctl cat ts-controlplane-proxy.service`(在 exec-host-01 上) | 生效的 ExecStart 不再带禁用直连降级的旧参数; 三条 SOCKS 顺序不变 |
| 修复后三条隧道全部存活 | `systemctl is-active ts-proxy-tunnel-{wg-hk,sv,hk}.service` | 三条均 `active` |
| 修复后三条 SOCKS 全部监听 | `ss -ltn \| grep -E '1789[123]'` | 17891 / 17892 / 17893 三条 `LISTEN` |
| 修复后代理 e2e 连续 3 次成功 | `curl --proxy http://127.0.0.1:17890 https://controlplane.tailscale.com/` | HTTP 302 / 1.57s / 1.61s / 1.43s; 代理日志出现 `INFO [ALLOW] ... via=socks5://127.0.0.1:17893` |
| 修复后四台 mac 正常 | `tailscale status --json`(四台 mac 上) | `BackendState=Running`, `Health=[]` |

tencent-sv 侧的对策(解封 + 白名单)落账在 `hosts/tencent-sv/`。

## 部署与回滚

仓内副本 → 线上生效值, 一律按「备份 -> 落盘 -> 校验 -> daemon-reload -> restart」的顺序走:

```bash
cd <fleet-ops 仓根>

# 1) 备份旧文件(回滚用; .bak-<时间戳> 不会被自动清理, 自己看着收)
sudo cp -a /etc/systemd/system/ts-controlplane-proxy.service \
           /etc/systemd/system/ts-controlplane-proxy.service.bak-$(date +%Y%m%d-%H%M%S)
sudo cp -a /etc/systemd/system/ts-proxy-tunnel-sv.service.d/10-backoff.conf \
           /etc/systemd/system/ts-proxy-tunnel-sv.service.d/10-backoff.conf.bak-$(date +%Y%m%d-%H%M%S)

# 2) 落盘(unit 用 0644, drop-in 目录不存在就先建)
sudo install -m 0644 hosts/exec-host-01/systemd/ts-controlplane-proxy.service \
     /etc/systemd/system/ts-controlplane-proxy.service
sudo install -m 0644 hosts/exec-host-01/systemd/dropins/ts-controlplane-proxy.service.d/10-direct-fallback.conf \
     /etc/systemd/system/ts-controlplane-proxy.service.d/10-direct-fallback.conf

# 3) 校验(源与目标的 sha256 应当一致)
sha256sum hosts/exec-host-01/systemd/ts-controlplane-proxy.service \
          /etc/systemd/system/ts-controlplane-proxy.service

# 4) 生效
sudo systemctl daemon-reload
sudo systemctl restart ts-controlplane-proxy.service
sudo systemctl restart ts-proxy-tunnel-sv.service ts-proxy-tunnel-hk.service ts-proxy-tunnel-wg-hk.service

# 5) 自检
systemctl is-active ts-controlplane-proxy.service ts-proxy-tunnel-sv.service \
                        ts-proxy-tunnel-hk.service ts-proxy-tunnel-wg-hk.service
systemctl show ts-proxy-tunnel-sv.service -p RestartSec --value   # 期望 30
systemctl show ts-controlplane-proxy.service -p ExecStart --value  # 期望: 不带禁用直连降级的旧参数
ss -ltn | grep -E '1789[0123]'
```

一条命令版本(幂等, 会先备份再落盘, 并打印 sha256 与 is-active):

```bash
sudo hosts/exec-host-01/install.sh            # 部署
sudo hosts/exec-host-01/install.sh --check    # 只读: 只打印将要落盘的内容
```

⇒ ⇒ 落盘统一走 `install -m <mode>`: **可执行文件用 `install -m 0755`, 配置文件(unit / drop-in)
用 `install -m 0644`**。本机上属于 0755 的只有白名单脚本那一类, 例如
`install -m 0755 hosts/tencent-sv/bin/fleet-ssh-allowlist.sh /usr/local/sbin/fleet-ssh-allowlist.sh`;
unit 与 drop-in 是 systemd 读的配置文件, 落成 0644 即可(写成 0755 不会让 systemd 更容易读,
只会多给一个可执行位)。

回滚:

```bash
sudo cp -a /etc/systemd/system/ts-controlplane-proxy.service.bak-<时间戳> \
           /etc/systemd/system/ts-controlplane-proxy.service
sudo rm -f /etc/systemd/system/ts-proxy-tunnel-sv.service.d/10-backoff.conf   # 删掉 drop-in 即回到 base unit
sudo systemctl daemon-reload
sudo systemctl restart ts-controlplane-proxy.service ts-proxy-tunnel-sv.service
```

⇒ ⇒ 回滚 = 把 base unit / drop-in 还原 + daemon-reload + restart; drop-in 是加法式的, 删掉
drop-in 就等于回到 base unit 的行为。

## ⚠ 遗留项

| # | 遗留 | 说明 |
|---|---|---|
| 1 | hk-vm 的 sshd drop 是**推断**, 不是已证实的原文 | 该机 TCP 22 可连但 SSH 握手超时, 判定为 sshd 被高频连接压进 drop 状态(未显式设置 MaxStartups, 用默认 10:30:100); ⚠ 但该机没有 `/var/log/secure`, journald 也无 sshd 条目, **取不到原始计数日志** ⇒ 这一条只能是推断, 不能当原文引用 |
| 2 | 10:20 那一轮的代理 stall 代码级根因仍未定位 | 本次只做了「补直连降级」这一层兜底, 代理为什么会在进程存活、日志静默的情况下 stall 至今没有定位 ⇒ 兜底不等于修复 |
| 3 | 云镜的封禁阈值不可见 | 我们只知道自己被封了(两次 ttl:7260), 不知道「多少次 SSH 失败会触发」⇒ ⇒ 只能靠降低自己的重试频率来规避, 不能精确控制 |
| 4 | 代理直连降级会绕过 SOCKS 的海外 DNS 解析 | 走直连时域名由本地 resolver 解析, 拿到的是国内 A 记录; 走 SOCKS 时由境外 VPS 解析 ⇒ ⇒ 直连降级是「可用性优先」的取舍, 换来的是控制面可达, 放弃的是「DNS 也从境外解析」这个属性; 若本地 DNS 被污染, 直连退路会一起被污染(本次实测 `getent` 与 `dig @8.8.8.8` 给出的 A 记录一致, 未见污染) |
| 5 | watchdog timer 的 unit 原文未随本目录落账 | 本目录只落了 4 个 base unit + 4 个 drop-in; watchdog 定时器(unit 名与 `OnCalendar`/`OnUnitActiveSec`)本次不在交付范围 ⇒ 仓内尚无它的副本 |
| 6 | watchdog 的「active 时长」判据用墙钟 | `tools/ts_proxy_watchdog.sh` 用 `ActiveEnterTimestamp`(本机 localtime)与 `date +%s` 求差; NTP 跳变会让 active 时长算错(向后跳 ⇒ 保守地不重启, 向前跳 ⇒ 可能提前满足 120 秒门槛) |
| 7 | watchdog v4 的「启动窗口保护」对**被 systemd 反复重启**的 unit 是盲区 | `ts-proxy-tunnel-wg-hk` 被 `RestartSec=30` drop-in 每 30s 重启一次 ⇒ 每次都「active < 120s」⇒ watchdog 永远跳过它 ⇒ 2026-12-19 06:37–06:55 实测 `consecutive_failures` 25→32 而 watchdog 一次没动手。判据需补 flapping 检测(按 restart 计数/累计存活时间), 否则这类隧道对 watchdog 不可见 |

## 2026-12-19 06:37 watchdog v4 部署记录（出口恢复后）

| 项 | 值 |
|---|---|
| 目标 | `/usr/local/bin/ts_proxy_watchdog.sh`（旧版 23503 字节 / 12-10） |
| 新版 | 仓内 v4 真源，29180 字节，sha256 `a75c493d54979c1afb6be1b41c04bbd2415ded476e3eb82e8b16c50d8a3813dd`（两端逐字节比对一致） |
| 调度 | `ts-proxy-watchdog.timer`（enabled，每 2~3 分钟拉起 `ts-proxy-watchdog.service`）⇒ 每轮 `ExecMainStatus=0` |
| 实跑读数 | ① 出口闸放行：`INFO 站点出口可达 (http://223.5.5.5/ HTTP 404)`；② 判据分层：`socks5:17893 端口未监听 ⇒ unit active 但服务没起`（curl_rc=7）vs `socks5:17892 端口在听但探针失败 ⇒ 疑似半开 SSH 会话`（curl_rc=97/28）；③ 不叠加重启：`交回 systemd 自己的 Restart=always + RestartSec=30 恢复, watchdog 不叠加重启`；④ 自愈记录：06:52:38 `RECOVERED ts-proxy-tunnel-hk.service (socks5:17892 HTTP 302)`、06:55:07 `RECOVERED ts-controlplane-proxy.service (e2e HTTP 302)` |
| 遗留 | `ts-proxy-tunnel-wg-hk`（17893）仍不通 ⇒ **不是 watchdog 的问题**：它 SSH 的是 WireGuard 底层地址 `10.200.77.1`，而该 WG 会话**从未握手成功**（站点侧 `latest-handshakes=0`、358KB 发 / 0 收；hk-vm 侧看到的对端 endpoint 仍是旧 WAN `223.71.21.102:42483`、最后握手在 2 天 6 小时前）⇒ 站点出站 UDP 51820 这条路不通。到同一台 VPS 的**直连 SSH 隧道(17892)正常** ⇒ 冗余完好，控制面代理已 e2e 302 |


## 2026-12-21 17:0x–17:5x 底座迁移：17893 的 WireGuard 底座 → Tailscale/DERP（已上线）

> ⚠ **本段是追加式**，与上文「2026-12-19 06:37 watchdog v4 部署记录」的**遗留**行冲突之处**以本段为准**：17893 现在**通了**，因为它的底座已换。
> 📎 完整取证链见 `docs/INCIDENT-2026-12-18-unit-site-network-outage.md` §5.9 十四；台账见 `docs/PLAN-2026-12-05-unit-site-reliability.md` §0.88。

| 项 | 值 |
|---|---|
| 底座（改前） | WireGuard：`ssh -NT -D 127.0.0.1:17893 root@10.200.77.1`（hk-vm 的 `wg-tsproxy` 地址）⇒ ⚠ **该链路只发不收**（`0 B received`），SOCKS 监听器**从未 bind 成功**，unit 却报 `active`（假绿） |
| 底座（改后） | Tailscale：`ssh -NT -D 127.0.0.1:17893 root@100.102.71.17`（cloud-vps-02 的 tailnet IP），依赖 `tailscaled.service`（原先是 `wg-quick@wg-tsproxy.service`） |
| 为什么换 | ① WG 用**随机临时源端口**且站点 CPE 无对应映射 ⇒ 回包被丢；② Tailscale 用 **PCP 申请端口映射**（`netcheck` 报 `PortMapping: UPnP, NAT-PMP, PCP`）⇒ 入站可达。⚠ 与 §0.87 的「endpoint 被钉死」说法不同 —— 实测 WireGuard 的 roaming 正常，endpoint 会自动更新 |
| ACL 前置 | tailnet ACL 需放通 `{"src":["tag:hv"],"dst":["100.102.71.17"],"ip":["tcp:22"]}` —— Tailscale 的**节点可见性严格跟随 ACL**（没有放行关系就互相看不见），所以这一条同时解决「看不见」与「连不上」 |
| 实测读数 | `17893` **恢复 LISTEN**；经 17893 访问 `controlplane.tailscale.com` = **http=302**；经代理 17890 = **http=302**；watchdog **rc=0 零告警**；`tailscale ping 100.102.71.17` = `pong via 143.203.52.36:41641 ~166 ms`；TCP 22 `open` |
| 未变 | 端口 `17893`、密钥 `/etc/tailscale-proxy/id_ed25519`、`ServerAliveInterval=30/CountMax=6`、base unit 的 `RestartSec=1`（退避 30 秒仍由 drop-in 承担）、代理上游顺序 `17893 → 17891 → 17892` —— 全部**保持原样** |
| ⚠ 命名债 | unit 名仍是 `ts-proxy-tunnel-wg-hk`（底座已不是 WG）—— 为不打断 watchdog 的 `17893:ts-proxy-tunnel-wg-hk.service` 配对与 `generated/ports.json` 登记 ⇒ **改名需与并发轨道一起做** |
| 回滚 | 线上旧件备份：`/etc/systemd/system/ts-proxy-tunnel-wg-hk.service.bak-20261221-175438` |
