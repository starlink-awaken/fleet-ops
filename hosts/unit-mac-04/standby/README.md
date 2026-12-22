# unit-mac-04 · ops-console 备用实例（standby）

2026-12-22 创造者决定：把 unit-mac-04 重新设为网关 upstream **ops_console_be** 的
**备用后端**（主 = unit-ops-01 / 100.111.221.105）。

## 它是什么

一个**只读聚合面**的第二个实例（tools/ops_console.py），绑在 unit-mac-04 自己的
tailnet IP 上：

    100.106.3.109:18634   ->  /Users/xiamingxing/Project/fleet-ops/tools/ops_console.py
                              --port 18634 --host 100.106.3.109

## 与 2026-12-18 de-mac 记录的关系（别混淆）

那条记录针对的是**旧实例**：label com.fleetops.ops-console，其 plist 已被改名为
.retired-de-mac-20261218 / .retired-launchd-daemon-20261218T024457Z。

- **旧实例保持退役**：守卫清单 config/unit-mac04-launchd-migration.json 继续要求该
  label 在系统域与用户域都缺席。
- **本实例是新角色**：label 独立为 com.fleetops.ops-console-standby
  ⇒ 不与「旧 label 必须缺席」的守卫互相打架。
- 守卫清单里 ops-console 那条**不再声明 port 18634**（否则监控会把「备用实例在跑」
  误判成「服务被复活」）。

## 为什么绑 tailnet IP，而不是回环 + tailscale serve

网关 location 的 proxy_set_header Host 是**主**后端节点的节点名
（unit-ops-01.starling-lungfish.ts.net），而 tailscale serve **按 Host 路由**
⇒ 走回环+serve 的话，网关 failover 时发过去的 Host 头会被备用机判成「别的 Host」
而 404。

tools/ops_console.py 自己的 host 参数帮助写的也是同一件事：
「备用机(unit-mac-04)只有绑 tailnet IP 才能做网关主备后端」。

实测（2026-12-22，网关视角）：任意 Host 头访问 100.106.3.109:18634 均返回 200。

## 为什么用 cron 监督，而不是 launchd

这一条是**该机的硬约束**，不是偏好：

- **用户域 LaunchAgent 不可用**：该机 0 个 console 用户登录时，用户域 LaunchAgent
  不会加载（2026-12-18 重启复核实测：17 个用户域 LaunchAgent 全部没起来）；
  且非交互 SSH 会话里 launchctl bootstrap user/<uid> 会报 EIO 5，
  gui/<uid> 域根本不存在（实测 Domain does not support specified action）。
- **系统域 LaunchDaemon 装不了**：需要 root；该机 sudo 要密码，无免密授权
  （sudo -n -l 只有 powermetrics 是 NOPASSWD）。
- **cron 可用**：com.vix.cron 是系统守护进程，与登录会话无关；该机用户 crontab 里
  已有先例（daily_patrol.py）。

⇒ 无 root 前提下，cron 是该机唯一「无登录会话也生效」的监督机制。

## 当前部署形态

- 监督脚本：scripts/ops_console_standby_supervisor.sh（幂等：已在跑就什么都不做）
- crontab：每 2 分钟一次（*/2 * * * *）
- 日志：~/Library/Logs/ops-console-standby.log
- pidfile：~/.local/state/fleet-ops/ops-console-standby.pid

    bash ~/Project/fleet-ops/scripts/ops_console_standby_supervisor.sh   # 立即拉起/自愈

## 升级路径（拿到 sudo 之后）

改用**系统域** LaunchDaemon：本目录 com.fleetops.ops-console-standby.plist.tmpl
（以 UserName=<用户> 运行，脚本内已写死该模板渲染方式）。

⚠ **不要**用 scripts/install_unit_mac04_ops_console_standby.sh 来做这件事：
该脚本装的是**用户域**（~/Library/LaunchAgents + launchctl bootstrap user/<uid>），
而本机**实测**用户域在无 console 登录会话时不加载、且非交互 SSH 下 bootstrap 报 EIO 5
⇒ 它只是（有会话时的）安装/回滚参考，**不是**无头运行路径。

系统域安装的实际命令（需要 root；远端 sudo 要交互密码 ⇒ 由属主在终端执行）：

    # 1) 渲染模板并落到系统域
    #    ⚠ sudo 下 $HOME 是 /var/root ⇒ 必须写显式路径，别用 $HOME
    ssh -t unit-mac-04 'sudo bash -c '"'"'
      sed -e "s|__HOME__|/Users/xiamingxing|g" \
          -e "s|__USER__|xiamingxing|g" \
          -e "s|__GROUP__|staff|g" \
          ~/install/com.fleetops.ops-console-standby.plist.tmpl \
        > /Library/LaunchDaemons/com.fleetops.ops-console-standby.plist
      chown root:wheel /Library/LaunchDaemons/com.fleetops.ops-console-standby.plist
      chmod 644 /Library/LaunchDaemons/com.fleetops.ops-console-standby.plist
      /bin/launchctl bootstrap system /Library/LaunchDaemons/com.fleetops.ops-console-standby.plist
    '"'"''

**然后必须从 crontab 摘掉 cron 条目** —— 两个监督者会抢同一个端口。

## 怎么验活

    # 本机
    lsof -nP -iTCP:18634 -sTCP:LISTEN
    curl -s -o /dev/null -w '%{http_code}
' http://100.106.3.109:18634/healthz

    # 网关视角（关键：必须从网关这台机探，tailnet ACL 在这里生效）
    curl -s -o /dev/null -m 8 -w '%{http_code}
' http://100.106.3.109:18634/healthz

    # 网关的免认证探活（走 upstream，主备都经它）
    curl -sk -m 15 -w '%{http_code}
' https://127.0.0.1:8443/console-health

## 已知限制（诚实登记）

- **应用版本漂移**：本实例跑的是该机**已有**的 tools/ops_console.py 副本（2026-12-13 版），
  本轮**刻意没有**同步仓内最新版 —— 该机 ~/Project/fleet-ops 不是 git 仓库（手工拷贝），
  而仓内当前版本依赖并发轨道**未入库**的 tools/tailscale_runtime.py
  ⇒ 同步过去等于把在途改动带到备用机上（该模块一改，备用实例就起不来）。
  ⇒ 升级应用时必须**主备同步部署**。

- **站点 tailnet 会抖**：实测备用机路径偶发 504（丢包，非拒绝）⇒ 切换期间可能出现
  个别轮次的超时；判定必须看多轮，不能看单次。
- **无 root**：装不了系统域 LaunchDaemon ⇒ 现在是 cron 监督（分钟级自愈，
  不是 launchd 的秒级 KeepAlive）。
- **该机其余五个端口仍无监听**（18633/18636/18637/3000/3001）⇒ 网关只给
  ops-console 挂了 backup，其余四条上游仍是 primary-only。

## 回滚

    # 1) 停实例 + 摘掉 cron 条目
    crontab -l | grep -v ops_console_standby_supervisor.sh | crontab -
    pkill -f 'ops_console.py --port 18634'

    # 2) 网关侧摘掉 backup 行（BACKENDS 表是唯一真源）
    #    tools/gateway_failover.py 的 BACKENDS 删掉 ("backup", STB, 18634) 一行，
    #    重新渲染 + tools/deploy-gateway.sh 上线
