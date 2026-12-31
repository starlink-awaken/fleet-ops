# unit-mac-04 · 备用实例（standby）集合

2026-12-22 创造者决定：把 unit-mac-04 设为网关 upstream 的**备用后端**（主 = unit-ops-01 / 100.111.221.105）。
当日分两批落地：

- 第一批：ops-console（18634）—— 见 §5.9 十九；
- 第二批（本轮）：services-api（18636）、fleet-hub（18637）—— 见 §5.9 二十一。

## 现在跑着哪三个

| 名称 | 端口 | 应用 | 探活路径 | 网关 upstream |
|---|---|---|---|---|
| ops-console | 18634 | `tools/ops_console.py` | `/healthz` | `ops_console_be` |
| services-api | 18636 | `tools/services_api.py` | `/v1/healthz` | `services_api_be` |
| fleet-hub | 18637 | `tools/fleet_hub.py` | `/healthz` | `fleet_hub_be` |

三个都绑在**自己的 tailnet IP** `100.106.3.109` 上（不是回环），
都只读（services-api 默认无 `--allow-write`；fleet-hub 只有 `do_GET`；ops-console 是只读聚合面）
⇒ 挂成 backup **不会产生写分歧**。

## 为什么绑 tailnet IP，而不是回环 + tailscale serve

网关 location 的 `proxy_set_header Host` 是**主**后端节点的节点名
（`unit-ops-01.starling-lungfish.ts.net`），而 tailscale serve **按 Host 路由**
⇒ 走回环+serve 的话，网关 failover 时发过去的 Host 头会被备用机判成「别的 Host」而 404。

`tools/ops_console.py` 自己的 host 参数帮助写的也是同一件事：
「备用机(unit-mac-04)只有绑 tailnet IP 才能做网关主备后端」。

实测（2026-12-22，网关视角）：任意 Host 头访问三个备用端口均返回 200。

## 为什么用 cron 监督，而不是 launchd

这一条是**该机的硬约束**，不是偏好：

- **用户域 LaunchAgent 不可用**：该机 0 个 console 用户登录时，用户域 LaunchAgent
  不会加载（2026-12-18 重启复核实测：17 个用户域 LaunchAgent 全部没起来）；
  且非交互 SSH 会话里 `launchctl bootstrap user/<uid>` 会报 EIO 5，
  `gui/<uid>` 域根本不存在（实测 Domain does not support specified action）。
- **系统域 LaunchDaemon 装不了**：需要 root；该机 sudo 要密码，无免密授权
  （`sudo -n -l` 只有 powermetrics 是 NOPASSWD）。
- **cron 可用**：`com.vix.cron` 是系统守护进程，与登录会话无关；该机用户 crontab 里
  已有先例（daily_patrol.py）。

⇒ 无 root 前提下，cron 是该机唯一「无登录会话也生效」的监督机制。

## 监督：一个脚本管三个实例

`scripts/standby_supervisor.sh`（表驱动、幂等、可重复调用）：

    ops-console|tools/ops_console.py|18634||/healthz
    services-api|tools/services_api.py|18636|FLEET_HUB_API_BASE=http://100.106.3.109:18636|/v1/healthz
    fleet-hub|tools/fleet_hub.py|18637|FLEET_HUB_API_BASE=http://100.106.3.109:18636|/healthz

- 第 4 段是**按服务**的环境变量：备用机上 services-api 绑的是 tailnet IP（不是回环），
  而 `fleet_hub.py` 默认只认 `127.0.0.1:18636` ⇒ 用 `FLEET_HUB_API_BASE` 指过去。
- 第 5 段是可选 HTTP 健康路径（2026-12-31 新增，默认 `/healthz`）。
- 幂等：端口在听、监听者就是本应用**且 HTTP 健康路径返回 200** ⇒ 什么都不做。
- 自愈：进程没了 / 端口没在听 / **TCP 在听但 HTTP 不健康（假死）** ⇒ 清理本服务残留后拉起来，且启动后须通过 HTTP 健康检查才算成功。
- 不误杀：端口被**别的**程序占着时，只动确实是本服务的进程。

本机形态：

- 监督脚本：`~/Project/fleet-ops/scripts/standby_supervisor.sh`
- crontab：每 2 分钟一次（`*/2 * * * *`）
- 日志：`~/Library/Logs/standby-supervisor.log`（监督器）、`<名称>-standby.log`（各实例）
- pidfile：`~/.local/state/fleet-ops/<名称>-standby.pid`

    bash ~/Project/fleet-ops/scripts/standby_supervisor.sh   # 立即拉起/自愈

⚠ 2026-12-22 起这个脚本取代了旧的 `scripts/ops_console_standby_supervisor.sh`
（单服务版，已下线；仓内已删除，机上副本改名 `.retired-20261222`）。

## 与 2026-12-18 de-mac 记录的关系（别混淆）

那条记录针对的是**旧实例**：label `com.fleetops.ops-console`，其 plist 已被改名为
`.retired-de-mac-20261218` / `.retired-launchd-daemon-20261218T024457Z`。

- **旧实例保持退役**：守卫清单 `config/unit-mac04-launchd-migration.json` 继续要求该
  label 在系统域与用户域都缺席。
- **本机实例是新角色**：ops-console 用独立 label `com.fleetops.ops-console-standby`
  ⇒ 不与「旧 label 必须缺席」的守卫互相打架。
  services-api / fleet-hub 这两个是 **cron 起的普通进程**，**没有注册任何 launchd label**
  ⇒ 守卫清单的 `expect_absent`（`com.fleetops.services-api` / `com.fleetops.fleet-hub`）
  依然成立，不会被违反。
- 守卫清单里 ops-console 那条**不再声明 port 18634**（否则监控会把「备用实例在跑」
  误判成「服务被复活」）。

## 升级路径（拿到 sudo 之后）

改用**系统域** LaunchDaemon：本目录 `com.fleetops.ops-console-standby.plist.tmpl`
（以 UserName=<用户> 运行，脚本内已写死该模板渲染方式）。

⚠ **不要**用 `scripts/install_unit_mac04_ops_console_standby.sh` 来做这件事：
该脚本装的是**用户域**（`~/Library/LaunchAgents` + `launchctl bootstrap user/<uid>`），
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
    '"'"'

**然后必须从 crontab 摘掉 cron 条目** —— 两个监督者会抢同一个端口。

## 怎么验活

    # 本机
    lsof -nP -iTCP:18634 -sTCP:LISTEN   # 三个端口同理
    curl -s -o /dev/null -w '%{http_code}\n' http://100.106.3.109:18636/v1/healthz

    # 网关视角（关键：必须从网关这台机探，tailnet ACL 在这里生效）
    curl -s -o /dev/null -m 8 -w '%{http_code}\n' http://100.106.3.109:18637/healthz

    # 网关的免认证就绪通道（一次看全：主备各几条、failover_ready）
    curl -sk -m 30 https://127.0.0.1:8443/readiness

## 已知限制（诚实登记）

- **数据面不保证新鲜**：备用实例读的是**本机**的 SSOT 副本与状态文件
  （`~/.local/state/fleet-ops/*.json`）。2026-12-22 实测 mac-04 的 `state.json`
  仍是 12 天前的快照 ⇒ 切到备用位时看到的是**旧数据**，不是主实例的实时数据。
  本轮**刻意没有**在备用机上跑采集器（代价与副作用太大，见下）。
  ⇒ 备用位保证的是**可达性**，不是数据面一致性（后者要 F4 完整接管演练）。
- **应用版本漂移**：该机 `~/Project/fleet-ops` **不是 git 仓库**（手工拷贝）。
  2026-12-22 已同步 `tools/services_api.py`、`tools/fleet_hub.py`、
  `config/tailscale-service-registry.toml`、`inventory/hosts.toml`（sha256 逐个核对）；
  但 `tools/ops_console.py` 仍是该机**已有**的 2026-12-13 副本 ——
  仓内当前版依赖并发轨道**未入库**的 `tools/tailscale_runtime.py`
  ⇒ 同步过去等于把在途改动带到备用机上。
  ⇒ 升级应用时必须**主备同步部署**。
- **站点 tailnet 会抖**：实测备用机路径偶发 504（丢包，非拒绝）⇒ 切换期间可能出现
  个别轮次的超时；判定必须看多轮，不能看单次。
- **无 root**：装不了系统域 LaunchDaemon ⇒ 现在是 cron 监督（分钟级自愈，
  不是 launchd 的秒级 KeepAlive）。
- **观察台(18633) 与 hawkui(3000) 故意不做备用**：
  观察台的代码（`world_observatory` 包）与数据源（`genesis-ops` 工作区）都不在
  fleet-ops 仓，mac-04 上没有工作区副本 ⇒ 跨机数据面必然不一致（空/陈旧）；
  hawkui 启动即每 45s SSH 扫全舰队采集（`observation_warm_loop`）⇒ 抖动 tailnet 上
  代价与副作用过大。两者都留在 primary-only。

## 回滚

    # 1) 停实例 + 摘掉 cron 条目
    crontab -l | grep -v standby_supervisor.sh | crontab -
    pkill -f 'tools/ops_console.py --port 18634'
    pkill -f 'tools/services_api.py --port 18636'
    pkill -f 'tools/fleet_hub.py --port 18637'

    # 2) 网关侧摘掉 backup 行（BACKENDS 表是唯一真源）
    #    tools/gateway_failover.py 的 BACKENDS 删掉对应的 ("backup", STB, <端口>) 行，
    #    重新渲染 + tools/deploy-gateway.sh 上线

    # 3) 仓内同步
    #    deploy/net01/gateway_readiness.py 的 TARGETS 删掉对应的备用探针行
    #    （契约测试会立刻报红 ⇒ 别忘了改测试与本文件）

## 数据同源：反向拉取（2026-12-22 20:3x 起）

备用三实例读的都是**本机** `~/.local/state/fleet-ops/` 下的采集产物，而本机**没有采集器**
（crontab 只有 daily_patrol / standby_supervisor / anycast_http_probe 三条，无采集条目）
⇒ 那几个文件原本是历史副本：实测 `service-inventory.json` 停在 **12-13 19:44**、`state.json` 停在 **12-10 16:50**
⇒ 切换时网关能拿到 200，但内容是**陈旧快照**（假绿）。

现在由本机**主动从中枢拉**（`scripts/standby_pull_inventory.sh`，cron 每 5 分钟一次）：

- 方向：`mac-04(tag:hub) → 中枢(tag:ops) tcp:22`（该方向 ACL **已放行**）⇒ **ACL 零变更**；
- 身份：`~/.ssh/id_ed25519_standby`（2026-12-12 已分发，对应中枢 authorized_keys 第 9 行
  `standby-collector@unit-mac-04`）⇒ **不新增密钥、不新增分发**；
- ⚠ 必须显式 `-i … -o IdentitiesOnly=yes`：ssh 默认只试 `id_rsa`/`id_ecdsa`/`id_ed25519`，
  非标准文件名不会被自动提供 ⇒ 否则表现为 `Permission denied (publickey)`（**看起来像没授权，其实是没递密钥**）；
- 拉取文件**只有三个**：`service-inventory.json` / `state.json` / `task-inventory.json`；
  `access-counts.json` / `alerts.json` / `maintenance.json` 是**本地写**的 ⇒ 明确不拉；
- 语义：远端只读（stat/cat）→ 临时文件 → 校验 JSON → 同目录 `mv` 原子替换 → 保留远端 mtime
  ⇒ 远端不比本地新就跳过（幂等、不重复写盘）；中枢不可达时静默 exit 0（备用机不因上游故障自己报警）。

实测（2026-12-22 20:3x–20:4x）：

- 中枢与本机三个文件 sha256 **逐字节一致**；
- 生产主备切换演练 **8/8 PASS**：基线 50 项 / 切换 **50 项**（与基线同数 ⇒ 不再是 12-13 快照的 61 项）/ 回切 50 项 / 负控 504；
- cron 12:40:00Z 自动触发并幂等跳过。

⚠ 这解决的是**内容陈旧**，不是**自主采集**：本机仍不探全舰队 ⇒ 采集中枢真挂时显示的是「最后已知状态」
（L3 可恢复，不是 L4 自主接管）。台账见 §5.9 二十四。
