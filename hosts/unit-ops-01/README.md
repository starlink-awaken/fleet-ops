# hosts/unit-ops-01 —— 单位基础设施机, 以及**已退役的旧控制面代理实例**

## 这台机在单位实验网里的角色

unit-ops-01(台账 id `infra-ops-01` / access_name `unit-ops-01`,见 `inventory/hosts.toml`)
是单位实验网的基础设施机(`role = "infra-ops"`,`lan_ip = "192.168.77.31"`,`os = "linux"`)。

⚠⚠⚥ **它上面曾经跑着第二个「控制面代理」实例, 2026-12-10 已退役** ⇒⇒ 本节存在的意义
就是**别再往 `.31` 指**(它曾经是半数站点机的代理地址, 详见 `docs/PLAN-2026-12-05-unit-site-reliability.md`
的 §0.65 / §0.66)。

## 旧代理实例: 为什么它是个**黑洞**, 为什么必须退役

| 事实 | 命令 / 位置 | 结果 |
|---|---|---|
| ⚠⚠⚥ 它监听 `192.168.77.31:17890`, 但**没有任何上游** | 旧 unit 文件 `ExecStart=… --bind 192.168.77.31 --bind 127.0.0.1 --port 17890 --upstream 127.0.0.1:17891 --upstream 127.0.0.1:17893 --no-direct-fallback` | 实测 `ss -lntp` ⇒ **只有 17890 在听**;`17891`/`17893`(隧道上行)在该机**不存在** ⇒⇒ 于是它**代理不出任何东西** |
| ⚠⚠⚥ 实测: 它是**纯黑洞** | 从 MBP `curl -x http://192.168.77.31:17890 --max-time 10 https://controlplane.tailscale.com/` | **000**(对照现役 `.10` = **302**);`https://integrate.api.nvidia.com/v1/models` 也是 000(现役 `.10` = 200) |
| ⚠⚠⚥ 而且它是**旧构建**, 白名单**拒绝公共 DERP** | 现场文件 sha = `0baf105f…`(Dec 3)vs 仓内当前 `a1fc1fd6…`;日志 `[DENY] req='CONNECT derp4f.tailscale.com:443'` | ⇒⇒ 没有「白名单第三层/第四层」、没有 DNS 缓存、没有 fd 自抬 ⇒⇒ 即使有上游也不该再用 |
| ⇒⇒ 后果 | 站点机群一半的 drop-in 指着 `.31` | ⇒⇒ tailscaled 连控制面**连不上**(黑洞)⇒⇒ `bot-05/06/07/08` 等**集体掉出 tailnet**(LastSeen 停在 18:26)⇒⇒ ⇒ 这就是「站点尾巴集体熄火」的**具体那一下** |
| ⚠⚠⚥ 本机自己的 tailscaled 也指着它 | 旧 drop-in: `HTTP_PROXY=http://127.0.0.1:17890` + NO_PROXY 带 DERP | ⇒⇒ `unit-ops-01` 自己也是离线节点(`LastSeen 2026-12-10T10:26:04Z`) |

## 现状(2026-12-10 处置之后)

| 事实 | 结果 |
|---|---|
| ✅ 旧代理实例**退役**(第二次, 22:33 完成) | `systemctl stop + **mask** ts-controlplane-proxy`(masked ⇒ 手动 start 也会被拒)+ **看门狗 timer 一并停用** ⇒⇒ `127.0.0.1:17890` / `192.168.77.31:17890` **端口已关** ⇒⇒ 顺手**收掉一个暴露面**。⚠⚠⚥ **第一次处置(只 stop+disable)在 22:22 被看门狗复活过** ⇒⇒ 完整处置顺序与验收见下方「第二次退役」 |
| ✅ 本机 tailscaled **改指现役代理** | drop-in 换成仓内 `tools/enable-unit-tailscale-proxy.sh` 的标准形态:`HTTP_PROXY/HTTPS_PROXY=http://192.168.77.10:17890`,NO_PROXY 只留 本地/局域网/tailnet/MagicDNS(**不含 DERP** ⇒ §0.60 的坑不复发)⇒⇒ 脚本自检 `Online=True, Health=[]` ⇒⇒ **unit-ops-01 回到 tailnet** |
| ✅ 备份 | `/etc/systemd/system/tailscaled.service.d/10-controlplane-proxy.conf.bak-<ts>`(回滚 = 复原 + `systemctl daemon-reload && systemctl restart tailscaled`) |
| ✅ 站点代理 **SSOT 只有一个** | **`exec-host-01` = `192.168.77.10:17890`**(见 `hosts/exec-host-01/README.md`);⚠ **`192.168.77.31:17890` 已退役, 不许再指向它** |

## ⚠⚠⚥ 2026-12-10 22:2x: 它**复活**过一次 —— 第一次退役没做干净

上面「现状」那一段是**第一次**处置的结果(22:0x 前)。**22:22 实测发现: 端口又开了**,
`ts-controlplane-proxy` 又是 `active`。⇒⇒ **第一次退役漏掉了看门狗**, 而看门狗才是元凶。

| 事实 | 命令 / 位置 | 结果 |
|---|---|---|
| ⚠⚠⚥ 复活者 = 本机的**看门狗 timer** | `systemctl list-timers` ⇒ `ts-proxy-watchdog.timer`(每 2 分钟)⇒ `/usr/local/bin/ts_proxy_watchdog.sh` | 脚本第一段就是「`ts-controlplane-proxy.service` 不 active 就 `systemctl restart`」⇒⇒ **我们停掉代理 = 看门狗把它拉回来** ⇒⇒ 停一个被看门狗盯着的服务, 等于什么都没做 |
| ⚠⚠⚥ 部署的是**旧版 v1** | 现场脚本头一行「(v2)」都没写; 仓内真源 `tools/ts_proxy_watchdog.sh` 已是 **v3**(`sha 3817848002c3…`,与 `.10` 上部署的**同一份**) | ⇒⇒ `.31` 上这份是**陈旧副本**, 早于 v2 的退避与 v3 的 WG 停滞检测 |
| ⚠⚠⚥ 上游为什么「不存在」——机制坐实 | `journalctl -u ts-proxy-tunnel-wg-hk` ⇒ `ssh: connect to host 10.200.77.1 port 22: Connection timed out` | 隧道 unit 显示 `active (running)` 是**假的**: SSH 一直连不上(站点无 WAN ⇒ WG 对端不可达)⇒⇒ `17891`/`17893` **从来没监听过** ⇒⇒ 代理声明的上游**从来没存在过** ⇒⇒ 纯黑洞(实测经它一律 000) |

⇒⇒ **教训(已写进仓内真源)**: 「停掉一个被看门狗盯着的服务」**不是退役**。
退役必须是**声明式**的: 留机器可读的标记, 看门狗自己认账。

## 第二次退役(2026-12-10 22:2x–22:33, 真机执行)

**顺序是关键**: 先停看门狗, 再停代理 —— 否则代理会被当场拉回来。

| 步骤 | 命令 | 结果 |
|---|---|---|
| 1️⃣ 先断复活源 | `systemctl disable --now ts-proxy-watchdog.timer` + `stop ts-proxy-watchdog.service` | ⇒⇒ `inactive` + `disabled`(timer 的 wants 链接已摘) |
| 2️⃣ 停两条隧道 | `systemctl disable --now ts-proxy-tunnel-sv.service ts-proxy-tunnel-wg-hk.service` | ⇒⇒ 两条都是**死循环**(每 2 分钟 SSH 超时重试)⇒⇒ 停掉后日志不再刷 |
| 3️⃣ 停 WG 底层 | `systemctl stop wg-quick@wg-tsproxy.service` | ⇒⇒ 该 WG 只服务 `wg-hk` 那条隧道(`AllowedIPs=10.200.77.1/32`,**零全局路由影响**);停掉后无消费者 |
| 4️⃣ 停 + **mask** 代理 | `systemctl stop ts-controlplane-proxy.service`;`mv …service → …service.retired-20261210`;`systemctl mask ts-controlplane-proxy.service` | ⇒⇒ `is-enabled` = **`masked`**;`systemctl start` 直接报 `Unit … is masked` ⇒⇒ **任何人都不能再把它拉起来**(mask 比 disable 强: disable 只是不随开机起, 手动 start 照样起) |
| 5️⃣ 归档 drop-in | `mv …service.d → …service.d.retired-20261210` | 该 drop-in 里用 `ExecStart=` **覆写**了黑洞配置(`--bind 192.168.77.31 --upstream 127.0.0.1:17891 --upstream 127.0.0.1:17893 --no-direct-fallback`)⇒⇒ 归档后, 将来即使 unmask 也不会被静默改回黑洞形态 |
| 6️⃣ 放**退役标记** | `/etc/ts-controlplane-proxy.retired` | ⇒⇒ 仓内真源 `tools/ts_proxy_watchdog.sh` v4 起认这个标记 ⇒⇒ 见到标记就**什么都不做并正常退出** ⇒⇒ 以后误开 timer 也复活不了 |

### 第二次退役的验收(实测, 2026-12-10 22:33)

| 验收项 | 实测 |
|---|---|
| `1789x` 端口 | `ss -ltn` ⇒ **0 个监听**(对照: 现役 `.10` 有 2 个) |
| `ts-controlplane-proxy` | `is-enabled` = **masked**,`is-active` = `inactive` |
| `ts-proxy-watchdog.timer` | `disabled` + `inactive` |
| 从中枢侧打 `.31:17890` | **000 / 连接被拒**(不再是「开着但黑洞」⇒⇒ 现在是**明确的拒绝**, 不会让人误以为还能用) |
| 对照: 现役 `.10:17890` | 经它 `https://controlplane.tailscale.com/key` = **200** |
| `.31` 自己的 tailnet | `BackendState = Running`,`TailscaleIPs = 100.111.221.105` ⇒⇒ **退役代理没有伤到它自己**(它的 tailscaled 走 `.10`) |
| 全网扫描 | 从中枢扫 16 台站点机 ⇒⇒ **只有 `exec-host-01(.10)` 在跑代理**, 其余全部 `inactive` + `0 监听` ⇒⇒ `.31` 是**唯一**的黑洞, 已清 |

### 回滚(万一要恢复 .31 的代理)

```bash
# ⚠ 只在「.31 重新拿到 WAN」之后才有意义: 它的上游是经 WG 底层的 SOCKS 隧道,
#   而那两条隧道指向 hk-vm / tencent-sv —— 没有 WAN 就永远建不起来。
sudo -n systemctl unmask ts-controlplane-proxy.service
sudo -n mv /etc/systemd/system/ts-controlplane-proxy.service.retired-20261210 \
          /etc/systemd/system/ts-controlplane-proxy.service
sudo -n mv /etc/systemd/system/ts-controlplane-proxy.service.d.retired-20261210 \
          /etc/systemd/system/ts-controlplane-proxy.service.d
sudo -n rm -f /etc/ts-controlplane-proxy.retired      # 放行看门狗
sudo -n systemctl daemon-reload
sudo -n systemctl start ts-controlplane-proxy.service
```


| 事实 | 值 |
|---|---|
| 站点的 tailscaled 控制面代理 | **`http://192.168.77.10:17890`**(= exec-host-01) |
| 谁在用 | `bot-01~08` / `unit-hv-03` / `unit-vm-01/02` / `unit-ops-01` 等站点 Linux 机的 `/etc/systemd/system/tailscaled.service.d/10-controlplane-proxy.conf` |
| 怎么统一 | `sudo bash tools/enable-unit-tailscale-proxy.sh`(幂等;自带 `Online=True && Health=[]` 自检) |
| ⚠⚠⚥ **macOS 节点要用另一份脚本** | `sudo bash tools/enable-macos-tailscale-proxy.sh`(写 LaunchDaemon plist 的 `EnvironmentVariables`;备份在 `/var/backups/fleet-ops/`)⇒⇒ **两边的 NO_PROXY 都必须不含 DERP 端点** |

## 遗留

| ⚠ | 事项 |
|---|---|
| ⚠ | 旧 unit 文件与 drop-in **已归档**(不是删除): `ts-controlplane-proxy.service.retired-20261210` / `ts-controlplane-proxy.service.d.retired-20261210` ⇒⇒ 留证 + 可回滚;⚠ **要彻底清干净**就是把这两份 `mv` 掉(仓库里 `hosts/unit-ops-01/README.md` 记着路径) |
| ⚠⚠⚥ | **站点的代理 SSOT 只有 `exec-host-01(.10:17890)`** ⇒⇒ `192.168.77.31:17890` **已退役**(masked)⇒⇒ **任何机器/脚本/文档都不许再指向它**;⚠ 若哪天看到 `.31` 的端口又开着,那是**异常**(看门狗被误开或标记被删)⇒⇒ 查 `/etc/ts-controlplane-proxy.retired` 是否还在 |
| ⚠ | `unit-vm-01/02` 的 tailscaled **没有身份文件**(`/var/lib/tailscale/` 里无 `tailscaled.state`)⇒⇒ 需要 `tailscale up` 授权键;⚠ 且从 VM 里到两个代理地址都 timeout ⇒⇒ VM→代理的路径还要单独查 |

## 2026-12-21：本机承担六条中枢服务 ⇒ 补 node 级 serve + 观察台 Host 白名单

de-mac 迁移收口后，本机（unit-ops-01 / 100.111.221.105 / tag:ops）是
**六条中枢服务的唯一在役宿主**（6 个 systemd 单元 running，单元名自述 「migrated from Mac」；
127.0.0.1 上 3000/18633/18634/18636/18637/18690 全 LISTEN）。台账见
docs/INCIDENT-2026-12-18-unit-site-network-outage.md §5.9 十七 / 十八。

### 一、node 级 serve（本机，2026-12-21 21:46–21:50 实测加）

本机原先**只有 svc: VIP 入口、没有 node 级 serve** ⇒ VIP 绑在**独立 100.x 地址**上，
不等于节点 IP ⇒ 站点网关（unit-net-01）用 IP:port + Host 访问必然连不上。
⇒ 补 5 条 node 级 serve（tailscale serve --yes --bg --http=<port> http://127.0.0.1:<port>）：

| serve 口 | 后端 | 用途 |
|---|---|---|
| 18634 | 127.0.0.1:18634 | ops-console |
| 18636 | 127.0.0.1:18636 | services-api |
| 18637 | 127.0.0.1:18637 | fleet-hub |
| 3000 | 127.0.0.1:3000 | hawkui |
| 18633 | 127.0.0.1:18633 | world-observatory |

实测：tailscale serve status --json 的 TCP map 由 {18400} 变为
{18400,18633,18634,18636,18637,3000}（既有 18400=ntfy **未受影响**）；
ss -lntp 见 100.111.221.105%tailscale0:<port> 全部 LISTEN（tailscaled 代听）。
⚠ 回滚：tailscale serve --http=<port> off（逐条）。

### 二、观察台 --allow-host 补节点 FQDN（drop-in，2026-12-21 21:52 实测加）

观察台应用有**自己的 Host 白名单**（world_observatory/server.py 的 _host_allowed()：
只认 127.0.0.1:<port> / localhost:<port> + 显式 --allow-host）。
而 tailscale serve **按 Host 路由**且**原样透传 Host** ⇒ 网关带
Host: unit-ops-01.starling-lungfish.ts.net 过来时，应用会回 **421 Misdirected Request**。

⇒ 用 drop-in 覆盖 ExecStart（**不改原单元文件**）：

    /etc/systemd/system/fleet-world-observatory.service.d/10-allow-host-node-fqdn.conf

新增 --allow-host unit-ops-01.starling-lungfish.ts.net 与
--allow-host unit-ops-01.starling-lungfish.ts.net:18633（带端口/不带端口两种写法，
与迁移前 unit-mac-03 的 watchdog 口径一致 —— 见 tools/watchdog-ops-hub.sh）。
⇒ 实测重启后本机 Host 矩阵：unit-ops-01... → **200**（原先 421）。
⚠ 回滚：删该 drop-in + systemctl daemon-reload && systemctl restart fleet-world-observatory。

### 三、⚠ 本机 tailnet 会间歇掉线（**不是**本机服务的问题）

本机 tailscaled 的控制面轮询每 **2m0.001s** 被掐断（PollNetMap … context canceled）
⇒ netmap 长期陈旧 ⇒ ① 对端眼里本机 offline；② 本机执行的是**陈旧的 ACL 表**
（本轮给 tag:net → tag:ops 新增的 5 个端口授权要等本机同步后才生效）。
本机 drop-in：/etc/systemd/system/tailscaled.service.d/10-controlplane-proxy.conf
（控制面走站点代理 192.168.77.10:17890；**NO_PROXY 不含控制面域名**）。
⚠ 该项与并发轨道在途的代理迭代、站点公网入站不可达是同一问题的不同切面 ⇒ 由该轨收口，
**不要**用「定时重启 tailscaled」去压它（重启只触发一次新轮询，约 2 分钟后又陈旧 ⇒ 更糟）。
