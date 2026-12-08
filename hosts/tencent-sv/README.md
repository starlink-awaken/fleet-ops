# hosts/tencent-sv —— 云端 VPS 01 与 2026-12-08 云镜封禁事故的落账

## 这台机在 fleet 里的角色

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| 它是 fleet 的云端 VPS, 也是三条 SOCKS5 隧道里 17891 那条的目的地 | `grep -A 14 'id = "tencent-sv"' inventory/hosts.toml` | `access_name = "cloud-vps-01"`, `role = "vps"`, `zone = "cloud"`, `tier = "T2"`, `ssh_alias = "tencent-sv"` |
| 我们的隧道是 root 直连它的 22 端口 | `grep -n '43.173.115.36' hosts/exec-host-01/systemd/ts-proxy-tunnel-sv.service` | `ssh -NT ... -D 127.0.0.1:17891 root@43.173.115.36` |
| 它身上有腾讯云的云镜主机安全 | `ls /usr/local/qcloud/YunJing/` | 云镜会自己写 iptables 规则并按 cron 周期刷新 |
| 台账里已记录的加固 | `grep -A 14 'id = "tencent-sv"' inventory/hosts.toml` | 仅公钥登录、firewalld 放行 ssh+8443; Rocky 9.4 |

⇒ ⇒ 这台机既是**我们的隧道对端**, 又是**会自己改防火墙的主机** ⇒ 任何「高频 SSH 登录」
在它这里都会被当作攻击面处理。

## 2026-12-08 13:00-14:40 被云镜封禁: 完整证据链与时间线

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| 13:01:14 云镜第一次判定并封禁我们的出口 IP | `grep 'task:add' /usr/local/qcloud/YunJing/log/hids.log` | `13:01:14 task:add rules:[saddr:"39.144.78.132" port:22 ttl:7260] len:1 push:true` |
| 13:11:23 云镜再次封禁 | 同上 | `13:11:23 task:add ... ttl:7260` |
| 封禁时长 = 7260 秒 = 2 小时 | 同上 | `ttl:7260` |
| 封禁落地成两条 REJECT, 客户端表现为 Connection refused | `iptables -S YJ-FIREWALL-INPUT \| grep 39.144.78.132` | tcp/22 与 udp/22 各一条 `-j REJECT --reject-with icmp-port-unreachable` |
| 这条链挂在 INPUT 的第一条跳转上 | `iptables -S INPUT \| head -5` | 第一条 `-j YJ-FIREWALL-INPUT` |
| 还有一层全局黑名单 ipset | `ipset list YJ-GLOBAL-INBLOCK \| wc -l` | 约 2770 条, 在 INPUT 里做 DROP |
| 规则的执行者是云镜自己的 cron | `grep -n 'YDCrontab' /etc/cron.d/yunjing` | `/usr/local/qcloud/YunJing/YDCrontab.sh`, 每 30 分钟一次 + `@reboot` |
| 触发源是我们自己的隧道重启风暴 | `grep -n 'RestartSec' hosts/exec-host-01/systemd/ts-proxy-tunnel-sv.service` | base unit 是 `RestartSec=1` + `StartLimitIntervalSec=0` => 每秒一次 root SSH 登录尝试, 持续数小时 |

⇒ ⇒ 因果链闭合: **我们的重启风暴(每秒一次 root 登录) -> 云镜判定暴力破解 -> 自动封禁
39.144.78.132 两个小时 -> 17891 隧道彻底断 -> 代理三条上行全断 -> 四台单位实验网 mac
同时掉出 tailnet**。根因在我们自己的重试策略, 不在腾讯云。

## 解封与白名单: 我们做了什么

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| 解封 = 删掉针对我们 IP 的两条 REJECT | `iptables -S YJ-FIREWALL-INPUT \| grep 39.144.78.132` | tcp/22 与 udp/22 的 REJECT 规则被删除 |
| 白名单 = YJ-FIREWALL-INPUT 链首一条 ACCEPT | `iptables -S YJ-FIREWALL-INPUT \| head -3` | `-A YJ-FIREWALL-INPUT -s 39.144.78.132/32 -p tcp -m tcp --dport 22 -j ACCEPT` |
| 双保险 = INPUT 链首一条同内容 ACCEPT | `iptables -S INPUT \| head -3` | `-A INPUT -s 39.144.78.132/32 -p tcp -m tcp --dport 22 -j ACCEPT` |
| 为什么必须放链首 | 云镜 agent 的行为 | 它会把 `-j YJ-FIREWALL-INPUT` 重插到 INPUT 第 1 条; 写在 INPUT 里的规则会被顶到后面而失效 |
| 持久守护已上线 | `systemctl is-active fleet-ssh-allowlist.timer` | `active`; `OnBootSec=2min` / `OnUnitActiveSec=5min` / `Persistent=true` |
| 守护做什么 | `cat hosts/tencent-sv/bin/fleet-ssh-allowlist.sh` | 幂等: 删 REJECT + 在两条链的链首补 ACCEPT; 缺规则才补, 不重复插 |

仓内落账: `systemd/fleet-ssh-allowlist.service`(oneshot)+ `systemd/fleet-ssh-allowlist.timer`
+ `bin/fleet-ssh-allowlist.sh`(线上路径 `/usr/local/sbin/fleet-ssh-allowlist.sh`)。

## 部署与回滚

```bash
cd <fleet-ops 仓根>

# 1) 备份旧文件
sudo cp -a /usr/local/sbin/fleet-ssh-allowlist.sh \
           /usr/local/sbin/fleet-ssh-allowlist.sh.bak-$(date +%Y%m%d-%H%M%S)
sudo cp -a /etc/systemd/system/fleet-ssh-allowlist.timer \
           /etc/systemd/system/fleet-ssh-allowlist.timer.bak-$(date +%Y%m%d-%H%M%S)

# 2) 落盘
sudo install -m 0755 hosts/tencent-sv/bin/fleet-ssh-allowlist.sh \
     /usr/local/sbin/fleet-ssh-allowlist.sh
sudo install -m 0644 hosts/tencent-sv/systemd/fleet-ssh-allowlist.service \
     /etc/systemd/system/fleet-ssh-allowlist.service
sudo install -m 0644 hosts/tencent-sv/systemd/fleet-ssh-allowlist.timer \
     /etc/systemd/system/fleet-ssh-allowlist.timer

# 3) 校验
sha256sum hosts/tencent-sv/bin/fleet-ssh-allowlist.sh \
          /usr/local/sbin/fleet-ssh-allowlist.sh

# 4) 生效
sudo systemctl daemon-reload
sudo systemctl enable --now fleet-ssh-allowlist.timer
sudo /usr/local/sbin/fleet-ssh-allowlist.sh

# 5) 自检
systemctl is-active fleet-ssh-allowlist.timer
systemctl list-timers fleet-ssh-allowlist.timer --no-pager
iptables -S YJ-FIREWALL-INPUT | grep 39.144.78.132
iptables -S INPUT | grep 39.144.78.132
```

一条命令版本(幂等, 会先备份再落盘, 并打印 sha256 与 is-active):

```bash
sudo hosts/tencent-sv/install.sh            # 部署
sudo hosts/tencent-sv/install.sh --check    # 只读: 只打印将要落盘的内容
```

回滚:

```bash
sudo cp -a /usr/local/sbin/fleet-ssh-allowlist.sh.bak-<时间戳> \
           /usr/local/sbin/fleet-ssh-allowlist.sh
sudo systemctl disable --now fleet-ssh-allowlist.timer   # 停掉守护(可逆)
sudo systemctl daemon-reload
```

⇒ ⇒ 手工撤掉白名单(如果需要让云镜按它自己的策略重新判定):

```bash
sudo iptables -D YJ-FIREWALL-INPUT -s 39.144.78.132/32 -p tcp -m tcp --dport 22 -j ACCEPT
sudo iptables -D INPUT -s 39.144.78.132/32 -p tcp -m tcp --dport 22 -j ACCEPT
```

## ⚠ 遗留项

| # | 遗留 | 说明 |
|---|---|---|
| 1 | 云镜的具体触发阈值不可见 | 只知道自己被封了(两次 `ttl:7260`), 不知道「累计多少次 SSH 失败 / 多长时间内」会触发 ⇒ ⇒ 只能靠降低自己的重试频率来规避(隧道退避从 1 秒改 30 秒 + watchdog 冷却 300 秒), 不能精确控制阈值 |
| 2 | 白名单 ACCEPT 链首插入是「尽力而为」 | 云镜 agent 会重写 INPUT 与 `YJ-FIREWALL-INPUT` 链, 可能把我们的规则挤到后面 ⇒ ⇒ 守护脚本每 5 分钟重查重补是**缓解**, 不是保证; 若 agent 在我们之后重插, 仍可能出现窗口期 |
| 3 | 封禁 TTL 到期后云镜是否重新落地封禁规则, 未验证 | 我们没有观察到 ttl:7260 自然到期后的行为 ⇒ ⚠ 不知道它是「到期自动解封且不再落地」还是「到期自动解封、但下次判定再封」 |
| 4 | 守护脚本与线上副本是「语义一致」而非逐字节相同 | 仓内 `bin/fleet-ssh-allowlist.sh` 是按已实测的语义重写的(幂等补规则 + 解封 + 链首插入); 线上 `/usr/local/sbin/fleet-ssh-allowlist.sh` 的原文本次未逐行比对 |
| 5 | 端口 22 的放行只覆盖 tcp | udp/22 那条 REJECT 是被**删除**而不是被 ACCEPT 覆盖 ⇒ ⇒ 我们不对 udp/22 做放行; 若云镜改用别的端口或别的封禁形态, 本守护覆盖不到 |
