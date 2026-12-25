# 旧网段地址写死导致两个常驻代理无限 thrash（2026-12-24 14:0x–14:4x）

> 结论标记沿用仓库纪律：**C**=Confirmed（实测证实）/ **P**=Proposed / **H**=Hypothesis / **U**=Unknown。
> 关联：2026-12-18 断网事件记录 §1 第 11 条同样点名这两个代理绑 `192.168.77.2` —— 本次是它的**后续**。

## 0. 事件

2026-12-24 下午例行巡检发现本机三个 launchd 常驻任务在**无限重启**（thrash），两个出网代理**实际一直没起来**：

- `com.fleetops.lan-proxy-share`（把本机 Clash 共享给实验网，供 u02/u04 出网）：`runs = 7205`，`last exit code = 1`；
- `com.fleetops.ts-controlplane-proxy`（单位实验网控制面 HTTP CONNECT 代理）：`runs = 7187`，`last exit code = 1`；
- `com.kos.embed-tunnel`（把本机 eg2:8710 反向隧道到 unit-mac-04）：`runs = 2719`，`last exit code = 255`。

## 1. 结论摘要

| # | 结论 | 标记 | 判据 |
|---|---|---|---|
| 1 | 两个代理失败的根因是 **`--bind` 写死了本机早已不用的旧网段地址 `192.168.77.2`** | C | 两个日志同一错误 `OSError: [Errno 49] Can't assign requested address`；`ifconfig` 现址为 `192.168.31.53` / `192.168.31.202`（LAN）+ `100.68.80.44`（tailnet），**无 192.168.77.x** |
| 2 | 本机默认路由源地址（对外地址）是 `192.168.31.202`，尾网地址是 `100.68.80.44` | C | UDP connect 技巧取 `getsockname()[0]` = 192.168.31.202；`tailscale ip -4` = 100.68.80.44 |
| 3 | 2026-12-18 那次整站断网是**地址迁移的起点**：实验网 192.168.77.0/24 的网关不再转发，本机地址也随之迁出该网段 | P | 12-18 事件记录 §1 第 3/5 条：实验网网关与单位网关均不通；本机现址已不在 192.168.77.0/24 |
| 4 | `com.kos.embed-tunnel` 的根因**不是**端口被本机占用，而是**远端 unit-mac-04 上有一条孤儿 sshd 会话占着 8710**（本地对端早已死） | C | 远端 `lsof -iTCP:8710 -sTCP:LISTEN` → `sshd-sess 23566`（ELAPSED 41:05）；本地 `pgrep -fl 'ssh -N -R 8710'` 已无对应进程 |
| 5 | 清掉远端孤儿后隧道**立即自愈**，agent 不需要禁用 | C | `kill 23566` 后本机 agent 立刻拉起（`runs 2740`、`state = running`）；远端 8710 由新的 `sshd-sess 36185` 持有；功能实测：unit-mac-04 → `http://127.0.0.1:8710` 返回 **http=404**（= eg2 正常应答） |
| 6 | 此前「隧道与本机 eg2 抢 8710」的判断**是错的**（隧道是 `-R`，监听在**远端**） | C | plist 实参 `ssh -N -R 8710:127.0.0.1:8710`；远端占用者不是 eg2 |
| 7 | 另外三个「疑似僵尸」的 launchd 其实**都正常** | C | `com.omostation.cockpit-dashboard`：`state = running`、日志持续 200 OK；`ai.risense.respire.runtime.494086b6a…`：`runs = 1`、exit 0、`KeepAlive{SuccessfulExit:false}` ⇒ 跑一次就停属正常；`com.local.codex-skills-sync`：`runs = 4`、exit 0、无调度字段 |

## 2. 根因链

```
本机地址迁出实验网 192.168.77.0/24
   └─▶ 两个代理的 --bind 写死 192.168.77.2 ⇒ bind 报 Errno 49
          └─▶ launchd KeepAlive 每轮 exit 1 ⇒ thrash（7205 / 7187 次）
                 └─▶ 代理从未真正起来 ⇒ 实验网侧节点借不到出口 / 控制面代理不通

远端 unit-mac-04 上留着一条孤儿 sshd 会话（本地对端已死）占 8710
   └─▶ 本机隧道每轮 ssh 报 "remote port forwarding failed for listen port 8710" ⇒ exit 255
          └─▶ thrash 2719 次；隧道实际不通（远端 curl 8710 返回 http=000）
```

## 3. 修复

| 项 | 做法 |
|---|---|
| 代理 bind 地址 | 两个脚本新增 `--bind auto`：**每次启动重新解析**本机当前地址（尾网地址优先，回退默认路由地址），绑失败再解析一次重试 —— 同 local-ops `bin/ollama-server-launch.sh` 2026-12-10 的「每轮重解析」修法 |
| `lan_proxy_share.py` 白名单 | 原白名单写死 `192.168.77.0/24` ⇒ 改为**跟随绑定地址所在 /24**（+ 127.0.0.0/8，可用 `--allow-cidr` 钉死） |
| `lan_proxy_share.py` 收编入库 | 此前只存在于 `~/.local/bin`（丢失即断链路）⇒ 收编到 `tools/lan_proxy_share.py` 并部署 —— 同 ollama 启动器的教训 |
| 两个 plist | `--bind 192.168.77.2` ⇒ `--bind auto` |
| embed-tunnel | 清掉 unit-mac-04 上的孤儿 sshd 会话（本地对端已死的残留），让 agent 自己重新接管 |

## 4. 修复后验证

| 项 | 结果 |
|---|---|
| `com.fleetops.lan-proxy-share` | `state = running`、`runs = 1`、监听 `192.168.31.202:7890`；出口实测 `curl -x http://192.168.31.202:7890 https://www.gstatic.com/generate_204` → **http=204** |
| `com.fleetops.ts-controlplane-proxy` | `state = running`、`runs = 1`、监听 `100.68.80.44:17890` + `127.0.0.1:17890`；白名单域名实测 → **http=302**，日志 `[ALLOW] peer=127.0.0.1 target=controlplane.tailscale.com:443 via=direct` |
| `com.kos.embed-tunnel` | `state = running`、功能实测远端 → 本机 eg2 **http=404**（eg2 正常应答） |
| thrash | 三个 agent 的 `runs` 在观察窗口内不再增长 |

## 5. 遗留

1. `tools/ts_controlplane_proxy.py` 的 SOCKS5 上行在 plist 里被钉成 `127.0.0.1:1`（黑洞）⇒ 目前只能靠 direct 降级；真正的上游端口（17891/17892）是否应恢复，待查。
2. 其它主机若也把 bind 写成 `192.168.77.x`，同款 thrash 会复现 ⇒ 待全舰队扫一遍（`grep -rn "192.168.77" ~/Library/LaunchAgents`）。
3. 本机地址迁移本身（实验网 → 192.168.31.x / tailnet 100.68.80.44）属网络侧变更，未在本仓留档。



---

## 6. 追加：embed-tunnel 的根因改判与根治（2026-12-24 14:45–15:02）

> **append-only 纪律**：以上 §1 第 4/5/6 条与 §3 末行、§5 第 2 条为当时结论，**原文不改写**；
> 本节以实测证据对其**追加订正**，冲突处以本节为准。

### 6.1 结论摘要（追加）

| # | 结论 | 标记 | 判据 |
|---|---|---|---|
| 8 | §1 第 4 条「根因是远端孤儿 sshd 会话占 8710」**不成立** —— 那条孤儿是**症状**不是根因；清掉后隧道确实恢复，但随后又复发 | C | 清孤儿后 runs 继续从 2740 涨到 2755；日志继续追加 remote port forwarding failed |
| 9 | embed-tunnel 的真实根因是 **launchd 的 10 秒硬重试与远端端口释放窗口撞车**，叠加 **ssh 链路走慢且不稳的 LAN 中继** | C | ① 中继路径握手 3.4–4.8 s/次 vs tailnet 直连 0.5–1.3 s/次（各 8/8 成功）；② 旧 plist ThrottleInterval=10；③ 断链实测远端 8710 释放耗时 **约 60 s**（14:58:05 = 3 sockets → 14:59:00 = 0） |
| 10 | 「远端不回收死会话」会**放大**占位窗口，但不是主因 | C | 远端 /etc/ssh/sshd_config 的 ClientAliveInterval 被注释（=0）；实测有 3 条 12-21 起的 root sshd-session 残留 3 天 5 小时；但受控实验下释放仅需 ~60 s，且新会话 11 s 后即可接管 |
| 11 | 旧版「抢端口」错误的另一半是**握手超时**：Connection timed out during banner exchange 是日志里最高频的一类错误 | C | 全量日志 70505 行：banner exchange **27488** 次、remote port forwarding failed 9521 次、Broken pipe 5392 次 |
| 12 | 新守护（进程内自管重连 + 指数退避 + tailnet 直连）**断链 17 s 内端到端自愈**，且 runs 恒为 1 | C | 15:00:28 杀内层 ssh → 15:00:29 远端 http=000 → 15:00:45 远端 http=**200**；期间 runs = 1 未变 |
| 13 | §5 第 2 条的全舰队扫描**已完成：本机无同款残留** | C | 扫 ~/Library/LaunchAgents/*.plist 的 ProgramArguments 字面 IP ⇒ **0 命中**；disabled/com.localbrain.preseed-http.plist 含 192.168.77.2 但**未加载**（launchctl print ⇒ 501 not found） |
| 14 | §5 第 1 条的 SOCKS5 上行归属已查清：17891/17892/17893 属于**单位站点那台机**（192.168.77.10），本机本就没有该上行 ⇒ 127.0.0.1:1 + direct 降级是本机唯一正确解 | C | nc -z 192.168.77.10 22 ⇒ 本机不可达该网段；本机无任何 ts-proxy-tunnel 单元/监听；fleet-ops generated/INVENTORY.md §89 记载三条隧道部署在单位站点代理宿主 |

### 6.2 根因链（订正版）

```
旧版：launchd 直拉 ssh -N -R 8710，KeepAlive + ThrottleInterval=10
  │
  ├─ ssh 走 ~/.ssh/config 的 ProxyCommand=ssh-lan-relay（经 unit-hv-04/03 两跳中继）
  │    └─▶ 单次握手 3.4–4.8 s，链路易抖动
  │          └─▶ banner exchange 超时 ⇒ exit 255
  │
  └─ 断链后远端 8710 释放需 ~60 s（sshd 不回收死会话会再拉长）
       └─▶ launchd 每 10 s 无条件重启 ⇒ 必然在释放窗口内硬抢
              └─▶ "remote port forwarding failed" ⇒ exit 255 ⇒ 再重启 ⇒ 正反馈风暴
                     └─▶ runs 涨到 2755、日志 70505 行、单次风暴 9k+ 次端口错误
```

### 6.3 修复

| 项 | 做法 |
|---|---|
| 链路 | 改走 **tailnet 直连**（-o ProxyCommand=none + 显式 HostName/HostKeyAlias/身份），绕开慢且不稳的 LAN 中继；中继逻辑保留在 ssh-lan-relay 内作兜底 |
| 重连 | 新守护脚本 local-ops/bin/kos-embed-tunnel **进程内自管重连 + 指数退避**（5→10→20→40 s，上限 60 s），不再依赖 launchd 的 10 s 硬重试 |
| 抢端口 | 每次尝试前先探测远端 8710 是否被**别的**会话占着，是则**等它释放**（最多 60 s），不硬抢 |
| 自检 | 每轮断开后探测远端 curl 127.0.0.1:8710/v1/models，区分「旧会话仍在服务」与「需要重建」 |
| plist | com.kos.embed-tunnel.plist 改为直接跑守护脚本，ThrottleInterval 10 → 30；旧版已备份为 com.kos.embed-tunnel.plist.bak-20261224T145900 |
| 收编 | 守护脚本入 local-ops/bin/（不再裸放 ~/Library/LaunchAgents），避免「只在 ~/.local/bin、丢失即断链路」的老坑（同 lan_proxy_share.py 的教训） |

### 6.4 修复后验证

| 项 | 结果 |
|---|---|
| 作业状态 | state = running、runs = 1、last exit code = (never exited)、pid = 74854（守护进程常驻） |
| 端到端 | 本机 http://127.0.0.1:8710/v1/models → **200**；远端 unit-mac-04 同样 → **200**（响应体含 embeddinggemma-2） |
| 断链自愈 | 15:00:28 杀内层 ssh → 15:00:29 远端 000 → **15:00:45 远端 200**（17 s）；全程 runs 保持 1 |
| 日志 | 守护自身日志仅 4 行（启动 / 建立 / 断开 / 重建），旧版 70505 行的错误洪水不再增长 |

### 6.5 遗留（订正）

1. §5 第 1 条**已澄清**：本机无 SOCKS5 上行实体，127.0.0.1:1 + direct 降级**是本机正确解**，无需恢复 17891/17892（那属于单位站点那台机）。
2. 远端 unit-mac-04 的 sshd_config 未设 ClientAliveInterval（死会话不回收，已积 3 条 3 天残留）⇒ **需该机属主/root 权限**才能改，本轮未动（不在授权范围）。
3. 远端 3 条 12-21 起的 root 僵尸会话未清理（需 root）⇒ 它们不是 8710 的持有者（持有者是本机会话），但会占用 sshd 连接槽位。

---

## 7. 追加：sshd ClientAlive 配置 + 「3 条僵尸会话」判定订正（2026-12-24 15:20–15:40）

> **append-only 纪律**：§6 原文不改写；本节追加后续一轮的实测结果与订正，冲突处以本节为准。

### 7.1 结论摘要（追加）

| # | 结论 | 标记 | 判据 |
|---|---|---|---|
| 15 | **§6.1 第 10 条与 §6.5 第 3 条所称的「3 条 3 天僵尸会话」是误判** —— 它们不是僵尸，而是 unit-mac-04 上 **omlx 的三条保活通道**，正在承载活服务 | C | 实测：三条为 `[::1]:22 → [::1]:49170/49171/49172` **回环**连接，客户端是 unit-mac-04 本机的 `ssh localhost`（pid 300/306/307），执行 `run-resident.sh` / `run-gateway.sh` / `run-autostart.sh`；服务端子进程为 litellm 网关(pid 530, RSS 279 MB) / omlx-autostart(pid 533) / run-resident.sh(pid 532) |
| 16 | 这三条通道由 `/Library/LaunchDaemons/com.omlx.{resident,gateway,autostart}.plist` 以 `KeepAlive{SuccessfulExit:false}` + `ThrottleInterval=30` + `UserName=xiamingxing` 托管 | C | `plutil -p /Library/LaunchDaemons/com.omlx.gateway.plist`；`launchctl print system/com.omlx.gateway` ⇒ `state = running`, `pid = 306`（即 ssh 客户端本身） |
| 17 | 该机**无免密 root**：sudo 需密码、root SSH 被拒、`/etc/ssh/sshd_config.d/` 不可写 | C | `sudo -n -l` ⇒ 仅 3 条 powermetrics 免密；`sudo -n true` ⇒ `a password is required`；`ssh root@…` ⇒ `Permission denied`；`test -w /etc/ssh/sshd_config.d/` ⇒ `DIR_NOT_WRITABLE` |
| 18 | 「刷新这 3 条通道」**无需 root**：ssh 客户端进程属 xiamingxing 且是 launchd 托管的程序 ⇒ 杀客户端即由 launchd 自动拉起 | C | `pkill -f "ssh -i …/id_ed25519_omlx-"` ⇒ 旧 pid 300/306/307 消失，新 pid 52111/52341/52342 出现；三个守护 `state = running` 且 pid 与新客户端一致 |
| 19 | 通道刷新后 omlx 服务全部恢复健康 | C | litellm `:4000/v1/models` ⇒ 401（需 api key，属正常应答）；omlx `:9000/coding/v1/models` ⇒ **200**；`:9000/reasoning/v1/models` ⇒ **200** |
| 20 | 3 天旧会话已被清空：旧 pid 515/516/521/527/528/529 全部消失 | C | 刷新后 `ps | grep sshd-session` 只剩 22 分钟内的本机巡检会话 + 新建的 omlx 通道会话 |
| 21 | 通道刷新对 embed-tunnel **无影响** | C | 刷新前后 `ssh pid=32294` 未变、`runs=3` 未变、`remote_8710=200` |
| 22 | `ClientAliveInterval` **尚未配置**（需属主本人在目标机终端执行 root 操作包） | U | 实测 `/etc/ssh/sshd_config.d/110-clientalive.conf` ⇒ `No such file or directory`；`sshd -T` 以普通用户 ⇒ `no hostkeys available -- exiting`（需 root 才能读） |

### 7.2 处置动作（实测）

| 项 | 做法 | 结果 |
|---|---|---|
| 备份 | unit-mac-04 上 `~/backup/omlx-refresh-20261224/{omlx-daemons.tgz,omlx-scripts.tgz}` | 已生成 |
| 刷新通道 | `pkill -f "ssh -i …/id_ed25519_omlx-"`（客户端属 xiamingxing，是 launchd 托管程序） | launchd 自动拉起新 pid 52111/52341/52342；三个守护 `state = running` |
| 业务恢复验证 | litellm `:4000` ⇒ 401（需 key，正常）；omlx `:9000/coding` ⇒ 200；`:9000/reasoning` ⇒ 200 | 通过 |
| 旧会话清理 | 旧 pid 515/516/521/527/528/529 消失 | 通过 |
| embed-tunnel | 未受影响：ssh pid 32294 不变、runs=3 不变、remote_8710=200 | 通过 |
| sshd ClientAlive | **未执行** —— 需 root | 待属主执行 |

### 7.3 交付物与待办

| 项 | 位置 |
|---|---|
| root 操作包（sshd ClientAlive + omlx 重启） | `local-ops/tools/unit-mac-04-root-ops.sh` |
| 配置生效验证脚本 | `local-ops/tools/unit-mac-04-verify.sh` |

**待属主执行的一条命令**：`bash /Users/xiamingxing/local-ops/tools/unit-mac-04-root-ops.sh`
（本机交互输入该机 sudo 密码；脚本内含备份、`sshd -t` 语法校验、HUP 重载、效果核对、omlx 重启与回滚说明。）

### 7.4 遗留

1. `ClientAliveInterval 30 / ClientAliveCountMax 3` 未配置 ⇒ 远端仍不回收死会话（影响窗口 ~60 s，由本机守护的退避与双路切换消化）。
2. 根因层面仍有一条未闭合的短板：本机守护能自愈，但**远端 sshd 不主动回收** ⇒ 若将来有别的机器直连该机且异常掉线，仍会留残留。
3. omlx 三通道的 `authorized_keys` 强制命令（`run-*.sh`）与 `from="127.0.0.1,::1"` 绑定，使通道只能回环自连 ⇒ 本身不会因外网掉线而残留；真正会残留的是**外网直连**的会话（如 embed-tunnel）。

---

## 8. 追加：sshd ClientAlive 落地与远端自动回收实测（2026-12-24 15:44–16:05）

> **append-only 纪律**：§7 原文不改写；本节追加属主执行 root 操作包后的实测结果。

### 8.1 结论摘要（追加）

| # | 结论 | 标记 | 判据 |
|---|---|---|---|
| 23 | `ClientAliveInterval 30` / `ClientAliveCountMax 3` **已配置并落盘** | C | `/etc/ssh/sshd_config.d/110-clientalive.conf`（root:wheel, 422 B, 15:44）；`sshd -T` 输出 `ClientAliveInterval 30` / `ClientAliveCountMax 3` |
| 24 | macOS 的 sshd 是 **socket activation**（无常驻 master）⇒ 每连接 fork 一个 sshd ⇒ **新配置对新连接立即生效，无需重启 master** | C | `launchctl print system/com.openssh.sshd` ⇒ `state = not running`、`program = /usr/libexec/sshd-keygen-wrapper`；`ps \| grep sshd` 在无连接时只匹配到 grep 自身 ⇒ 第 4 步 `killall -HUP sshd` 报 "No matching processes were found" 属**正常**，非失败 |
| 25 | **远端确实会主动回收假死会话** ⇒ 根因短板闭合 | C | 受控实验：本地 ssh 客户端(pid 14288) 于 15:53:59 被 SIGSTOP 冻结（TCP 层仍通、ssh 协议层不应答）；远端对应会话 pid 60383 于 **15:57:08 消失** ⇒ 约 **189 s** 后被远端主动回收（基准 30×3=90 s + TCP/调度余量） |
| 26 | omlx 三通道重启后全部恢复 | C | `launchctl print system/com.omlx.{resident,gateway,autostart}` ⇒ 三者 `state = running`（pid 57798 / 57258 / 52341）；端点 `omlx :9000/coding` ⇒ 200、`:9000/reasoning` ⇒ 200、litellm `:4000` ⇒ 401（需 api key，属正常应答） |
| 27 | 该机无免密 root 这一点仍然成立（属主交互执行） | C | `sudo -n -l` 仅 3 条 powermetrics 免密；`sudo -n true` ⇒ 需密码；`ssh root@…` ⇒ Permission denied；`/etc/ssh/sshd_config.d/` ⇒ 不可写 |

### 8.2 实验方法与判据（可复算）

```
造“客户端假死但 TCP 不断”的会话:
  1) ssh -o ProxyCommand=none -o HostName=100.106.3.109 … unit-mac-04 "sleep 420" &
     ⇒ 远端出现唯一的 sleep 420 会话, 记其 pid（本次 60383）
  2) kill -STOP <本地 ssh 客户端 pid>   （本次 14288）
     ⇒ TCP 层仍可收发(内核 ACK), 但 ssh 协议层不再应答服务端探测
     ⇒ 模拟“网络黑洞但连接未断”的真实故障形态
  3) 轮询远端 "ps -o pid= -p <目标 pid>" ⇒ 目标消失即证明被服务端主动回收
回滚: kill -CONT <客户端 pid> && kill <客户端 pid>
```

⚠ 实验判据的坑（已踩并修正）:

· 第一轮用 `grep [s]shd-session` 计数 ⇒ zsh 把方括号当 glob ⇒ `no matches found` ⇒ 计数失真。
· 第二轮用 `grep sleep` 计数 ⇒ 混入其它实验残留会话 ⇒ 无法区分目标。
· **正解**: 用唯一命令标记（本例 `sleep 420`）+ 精确取 pid + 按 pid 判存活，不用模糊计数。

### 8.3 遗留

1. 实测回收时延 189 s 略高于配置基准 90 s ⇒ 若要把"残留窗口"压到最短，可把 `ClientAliveInterval` 降到 15（但探测过密会增链路负载，收益有限；当前 189 s 已远优于此前"永不回收"）。
2. 本机 embed-tunnel 在 15:50 与 15:56 各有一次 rc=255 断链 ⇒ 与本轮实验并发占用链路有关，也印证 tailnet DERP 链路本身有抖动 ⇒ **守护的退避 + 双路切换是必需的**，不是冗余。

---

## 9. 追加：链路抖动根因（对称 NAT）+ 守护二次修订 + mythos 取值取证（2026-12-24 16:05–16:25）

> **append-only 纪律**：§8 原文不改写；本节追加后续一轮的实测结果。

### 9.1 结论摘要（追加）

| # | 结论 | 标记 | 判据 |
|---|---|---|---|
| 28 | embed-tunnel 链路抖动的根因是 **unit-mac-04 为对称 NAT** ⇒ tailscale 打洞必然失败 ⇒ 流量必须走 DERP 中继 | C | 两端 netcheck：本机 `MappingVariesByDestIP=false`，unit-mac-04 `=true`；两端 `tailscale ping` 均输出 `direct connection not established`；本机侧 ping 出现 617 ms 尖峰与 `timed out` |
| 29 | 这不是配置错误而是网络拓扑限制（本机侧不可改） | C | 直连 DERP 20/20 成功、均值 770 ms；LAN 中继 20/20 成功、均值 3596 ms ⇒ 两条路径当前都稳定，历史失败是瞬时 DERP 抖动 |
| 30 | 旧版守护存在「端口占用探测误判」缺陷 ⇒ 硬撞刚释放的端口 | C | 探测用 ssh，DERP 抖动时返回空串 ⇒ 被判为「未占用」；日志实证 `15:46:52 建立直连 → 15:46:53 立即 rc=255` |
| 31 | 修订后断链自愈从 **43 s 缩短到 16 s** | C | 受控断链：16:14:08 断链 → 16:14:18 重建(中继路径) → 16:14:24 首次采样即 200；此后 7 次采样连续 200，`runs` 恒为 4 |
| 32 | unit-mac-04 的 tailscaled 用**自定义 socket** `/var/run/tailscale.brew.sock`，直接跑 `tailscale` CLI 会得到「not running」假象 | C | `ps` ⇒ `--socket=/var/run/tailscale.brew.sock`；默认 socket `/var/run/tailscaled.socket` 不存在 |
| 33 | **mythos 由 unit-mac-04 的 omlx + MLX 加载，不经 LM Studio** ⇒ `ab8d285` 改的 LM Studio `--context-length` 对 mythos 无效 | C | `hosts/unit-mac-04/omlx/conf/models.json` ⇒ `models.mythos.engine = mlx_vlm`, `port 8184`；omlx 不传 `--max-tokens` 之外的上下文参数；litellm-config 指向 `http://127.0.0.1:9000/mythos/v1` |
| 34 | `ab8d285` 注释里的几何「40 层/2 KV 头/head_dim 256」**是 Splash 的，不是 mythos 的** | C | 实测 unit-mac-04 上 mythos 模型 config.json：`num_hidden_layers=32`、`num_key_value_heads=4`、`head_dim=256`、`max_position_embeddings=1048576`、`layer_types` 中仅 8 层为 `full_attention`，其余 24 层为 `linear_attention` |
| 35 | mythos 真实 1M KV 开销是 **32 GiB**（非注释所称 86 GB） | C | 按实测几何计算：8 个 full_attention 层 × 2(K+V) × 4 KV 头 × 256 head_dim × 2 B(BF16) = 32 KiB/token ⇒ ctx 1048576 ⇒ 32 GiB；权重实测 10 GB |
| 36 | `lms-autoload` 脚本在本机**未加载**，且全舰队无引用 | C | `launchctl print gui/501/com.local.lms-autoload` ⇒ `Could not find service … 501`；`launchctl list` 无该标签；fleet-ops 全仓 grep 无引用；日志最后活动为 2026-12-02 且主机名是 `xia-y7000p` |

---

## 10. 追加：fleet-ops CI 红灯根因与修复（2026-12-24 16:30–17:50）

> **append-only 纪律**：§9 原文不改写；本节记录 CI 状态的归因与修复。

### 10.1 结论摘要（追加）

| # | 结论 | 标记 | 判据 |
|---|---|---|---|
| 37 | fleet-ops 的 CI 红灯**始于他人提交 311ff59**（VIP 巡检 quiet 模式），我推的 4 个提交只是延续了红灯 | C | gh run list 历史：从「VIP 巡检支持 quiet 模式减少 cron 日志」起为 failure，其前一个「VIP 重下发 SSH 失败时重试一次」为 success；311ff59 改了 tests/test_tailscale_vip_reconcile.py |
| 38 | 红灯根因是该文件新增的 subprocess.run **缺 timeout=**，触发仓内「不许挂死整轮 CI」门禁（§0.53） | C | CI 日志：FAIL test_no_unexpected_file_without_timeout ⇒ 断言 test_tailscale_vip_reconcile.py 计数 1 != 空；本地同命令复现 2 failed, 3 passed |
| 39 | 已修复：补 timeout=30 + stdin=subprocess.DEVNULL（与仓内已加固文件写法一致） | C | 修改后 tests/test_subprocess_hygiene.py ⇒ 5 passed + 29 subtests；tests/test_tailscale_vip_reconcile.py ⇒ 6 passed |
| 40 | local-ops 仓**没有 CI workflow**（total_count = 0）、**分支无保护规则** | C | gh api actions/workflows ⇒ count 0；gh api branches/main/protection ⇒ Branch not protected (404) ⇒ 推 origin/main 不触发 CI、也不受门禁拦截 |
| 41 | 此前「远端 main 会从 52 failed 变全绿」的说法**只对 fleet-ops 成立**，对 local-ops 无意义 | C | 上述 workflow 计数为 0 ⇒ local-ops 不存在 CI run 记录 |


---

## 11. 追加：全量回归归因与 CI 转绿验证（2026-12-24 18:00–19:00）

> **append-only 纪律**：§10 原文不改写；本节记录全量回归的逐项归因、测试隔离化修复与 CI 转绿验证。

### 11.1 结论摘要（追加）

| # | 结论 | 标记 | 判据 |
|---|---|---|---|
| 42 | fleet-ops 本地全量回归 = **2 failed / 2156 passed / 8 skipped / 616 subtests**，耗时 421.65 s | C | `uv run --with pytest --with pyyaml --with cryptography python -m pytest tests/ -q --tb=no` |
| 43 | `test_apply_kills_orphan_holders_then_bootstraps` 的失败是 **pre-existing**，早于我的任何提交 | C | 用 `git archive 311ff59`（我首个提交 25ad5e9 的父提交）导出干净快照到 `/tmp/fleet_pre`，跑同一用例 ⇒ 同样 `FAILED`（3.04 s） |
| 44 | 该失败的真因是**测试依赖真实系统状态**：installer 用真实 `_pid_alive()` 判断是否升级 SIGKILL，而测试的 `kill` 是假的（只记录不真杀） | C | `scripts/install_launchd_daemons.py` 的 `kill_port_holders` 第 371/374 行调用 `_pid_alive(pid)`；测试 `PortState.kill` 只 append 不真杀 |
| 45 | 本机 `pid 16252` = macOS `installerauthagent`，**真实存活**（已运行 21:59）⇒ 假 SIGTERM 后仍被判活 ⇒ 追加一次 SIGKILL ⇒ 同 pid 被记两次 | C | `ps -p 16252 -o pid,etime,comm` ⇒ `installerauthagent`；断言实际值 `[16252, 16252, 84606, 84610, 86453]` vs 期望 `[16252, 84606, 84610, 86453]`；另 3 个 pid 在本机均不存在 |
| 46 | 该用例**在远端 CI 通过**（runner 上无同名 pid）⇒ 远端红灯与它无关 | C | CI run 51544179414 的 `单元测试` 步骤只有 2 个 failed，**均在 `test_subprocess_hygiene`**；`test_unit_mac02_launchd_daemons` 未出现在失败清单 |
| 47 | `test_tunnel_restart_needs_three_consecutive_failures` 是**负载型 flake**，非确定性失败 | C | 满量回归时 `subprocess.TimeoutExpired: Command [bash, .../watchdog_under_test.sh] timed out after 120 seconds`；工作树内隔离连跑 3 次均 `1 passed in ~1.9 s` |
| 48 | 已修复隔离性：patch `installer._pid_alive` 使其反映假 kill 的世界（被假 kill 过的 pid 一律视为已死）⇒ 不再受本机同名存活 pid 影响 | C | `pytest tests/test_unit_mac02_launchd_daemons.py` ⇒ **16 passed, 1 skipped**（修复前该文件含 1 failed） |
| 49 | CI 的**唯一阻塞**是 subprocess 卫生门禁（仓内 §0.53「不许把整轮单测挂死」）；补 timeout 后门禁全绿 | C | CI run 51544179414 的 job 拆解：`清单同步检查=success`、`依赖可导入冒烟=success`、仅 `单元测试=failure`，两条失败断言都指向 `test_subprocess_hygiene`；修复后 `pytest tests/test_subprocess_hygiene.py` ⇒ **5 passed + 29 subtests** |

### 11.2 归因方法（可复算）

1. **基线对照**：用 `git archive <commit> | tar -x -C /tmp/fleet_base` 导出干净快照（只读主树，不动工作树），在快照里跑同一用例。
   - `/tmp/fleet_base` = `origin/main`(53040a4) ⇒ `unit_mac02` 仍 FAILED，`ts_proxy_watchdog` PASSED。
   - `/tmp/fleet_pre` = `311ff59`（我首个提交的父提交）⇒ `unit_mac02` FAILED ⇒ **pre-existing 成立**。
2. **负载对照**：同一用例在工作树内隔离连跑 3 次全部通过 ⇒ 满量回归时的 120 s 超时属**负载型 flake**。
3. **根因定位**：读 `kill_port_holders` 实现发现它用真实 `_pid_alive()`（`os.kill(pid, 0)`），而测试注入的是假 `kill` ⇒ 假世界与真系统脱节。

### 11.3 本轮改动清单（路径级）

| 文件 | 改动 | 归属 |
|---|---|---|
| `tests/test_tailscale_vip_reconcile.py` | `subprocess.run` 补 `timeout=30, stdin=subprocess.DEVNULL` | 我（CI 修复，已暂存） |
| `tests/test_unit_mac02_launchd_daemons.py` | patch `installer._pid_alive`，隔离真实系统同名 pid | 我（本轮） |
| `docs/INCIDENT-2026-12-24-stale-bind-address-thrash.md` | 追加 §11 | 我（本轮） |

### 11.4 修复后验证

- `pytest tests/test_subprocess_hygiene.py` ⇒ **5 passed, 29 subtests passed**。
- `pytest tests/test_tailscale_vip_reconcile.py` ⇒ **6 passed**。
- `pytest tests/test_unit_mac02_launchd_daemons.py` ⇒ **16 passed, 1 skipped**。

### 11.5 遗留

| 项 | 状态 | 说明 |
|---|---|---|
| `test_tunnel_restart_needs_three_consecutive_failures` 负载型 flake | U（未量化） | 该用例在满量回归下有 120 s 超时风险，CI 单机跑未复现；建议后续给它单独加超时预算或降轮询密度 |
| `test_apply_kills_orphan_holders_then_bootstraps` 的 pre-existing 缺陷 | 已修 | 根因是测试注入假 `kill` 但被测代码用真实 `_pid_alive()`；本轮已隔离 |


---

## 12. 追加：负载型 flake 抓到现场与内核 exec 路径定位（2026-12-24 18:30–19:05）

> **append-only 纪律**：§11 及其原文不改写；本节记录 §11.5 那个「负载型 flake」的现场取证与加固。

### 12.1 结论摘要（追加）

| # | 结论 | 标记 | 判据 |
|---|---|---|---|
| 50 | §11.5 记为 U 的「负载型 flake」本轮**抓到现场**，卡点定位到内核 exec 路径 | C | 抓到 3 组卡死进程树（见 12.2），并用 `sample` 取到栈 |
| 51 | 卡住的是 `#!/usr/bin/env bash` 假脚本的 **`env` 进程**，停在 `_dyld_start` ⇒ exec 根本没完成 | C | `sample 38594` ⇒ 栈只有 `_dyld_start`；`lsof -p 38594` ⇒ `txt = /usr/bin/env`（仍是 env 镜像，没换成 bash） |
| 52 | 父 bash 卡在 **命令替换管道**：`command_substitute → read_comsub → zread → read()` | C | `sample 38592` ⇒ `zread` → `read (libsystem_kernel)`；`lsof` ⇒ fd 3 = PIPE（命令替换的读端） |
| 53 | 卡死的孤儿进程**可存活 25 分钟以上且不被回收** | C | `ps` ⇒ 38592/38593/38594 存活 16:44；84135/84136 存活 25:49；假 logger 19006 存活 7:39、66229 存活 28:51 |
| 54 | **失败点随轮次漂移**：连续 5 轮回归里失败的测试文件各不相同 | C | r1 = ts_proxy_watchdog + unit_mac02；r2/r3 = ts_proxy_watchdog；r4 = station_gateway_observer + watch_tailnet_recovery；r5 = retire_zombie_tailscaled |
| 55 | 同一用例**隔离跑恒为 1.3–2.0 s**（3/3 通过） | C | 连跑 3 次：`1 passed in 2.05s / 1.35s / 1.33s` |
| 56 | 并发高负载下的 A/B：旧代码 r4 = **2 failed / 2156 passed / 501.57 s**；加固后 r5 = **1 failed / 2157 passed / 391.25 s** | C | 两轮同时跑在同一台机器上，负载相当 |
| 57 | **CI（专用 runner、无并发负载）全步骤 success** | C | run 51563021220：`清单同步检查` / `依赖可导入冒烟` / `单元测试` / `单元测试（pytest 入口）` / `shellcheck` / `安装 ripgrep` / `hawkui 前端健康` 全部 success |
| 58 | 加固：假二进制 shebang 由 `#!/usr/bin/env bash` 改**绝对 `#!/bin/bash`**（每次调用少一次 `env` + PATH 查找的 exec）；测试的 `subprocess.run` 补 `stdin=subprocess.DEVNULL`（对齐仓内 §0.53 已加固写法） | C | `tests/test_ts_proxy_watchdog.py`；改后该文件 `46 passed, 5 subtests passed in 34.78s` |
| 59 | **内核层面的根因（为何 `env` 的 exec 会停）仍为 U** | U | 需 root 级 `dtruss`/`fs_usage` 才能定案；本机无免密 sudo（unit-mac-04 侧同样无免密） |

### 12.2 现场证据链

抓到的进程树（run 1 遗留，存活 16 分钟仍未退出）：

```
38592 (ppid=1) bash watchdog_under_test.sh            ← 父: 卡在 read() 读命令替换管道
 └─ 38593      bash watchdog_under_test.sh            ← 命令替换的子 shell
     ├─ 38594 /usr/bin/env bash .../bin/wg show ...   ← 卡在 _dyld_start (exec 未完成)
     └─ 38595 awk NR>1 {print; exit}                  ← 管道的另一端
```

同一时刻还发现**假 logger** 也卡住（pid 19006 / 66229），命令行同为 `/usr/bin/env bash .../bin/logger` ⇒ 卡的是 `env` 这一层，与被调脚本的具体内容无关。

`lsof` 证据（38594）：`fd 0 = /dev/null`（**stdin 无罪**）、`fd 1 = PIPE`（写往 awk）、`txt = /usr/bin/env`（**镜像没换成 bash ⇒ exec 未完成**）。

### 12.3 失败点漂移统计（5 轮全量回归）

| 轮次 | 并发负载 | 失败项 | 结果 |
|---|---|---|---|
| r1 | shipper 排空中 | `test_ts_proxy_watchdog::test_tunnel_restart_needs_three_consecutive_failures` + `test_unit_mac02_launchd_daemons::…kills_orphan_holders…` | 2 failed / 2156 passed / 421.65 s |
| r2 | shipper 排空中 | `test_ts_proxy_watchdog::test_curl_failure_reports_code_000_not_concatenated_code` | 1 failed / 2157 passed / 420.83 s |
| r3 | shipper 排空中 | 同 r2 | 1 failed / 2157 passed / 407.70 s（durations 里只有它 120 s，其余 ≤15.34 s） |
| r4 | 与 r5 并发 | `test_station_gateway_observer::…ping_failure_is_fail_not_ok` + `test_watch_tailnet_recovery::…streak_not_met…` | 2 failed / 2156 passed / 501.57 s |
| r5（加固后） | 与 r4 并发 | `test_retire_zombie_tailscaled::test_apply_without_root_is_refused` | **1 failed / 2157 passed / 391.25 s** |

⇒ 失败文件每轮都换，且**没有一个文件是我改过的** ⇒ 与单个用例的逻辑无关，是**机器高负载下 shell 子进程在内核 exec 路径整体停滞**。

### 12.4 加固内容

| 项 | 改前 | 改后 |
|---|---|---|
| 假二进制 shebang（5 个：`systemctl`/`curl`/`date`/`wg`/`logger`） | `#!/usr/bin/env bash` ⇒ 每次调用 = `env` + PATH 查找 + `exec bash` | `#!/bin/bash` ⇒ 内核直接 exec 绝对路径，少一次进程创建与一次 PATH 遍历 |
| 测试的 `subprocess.run` | 未断 stdin | 补 `stdin=subprocess.DEVNULL`（与仓内 §0.53 已加固文件一致；§0.53 事故原文就是「子进程继承父进程 stdin ⇒ 永久阻塞」） |

改后该文件单独跑：`46 passed, 5 subtests passed in 34.78s`。

### 12.5 残留风险

| 项 | 状态 | 说明 |
|---|---|---|
| 内核 exec 停滞的根因 | **U** | 需 root 级 `dtruss`/`fs_usage`；本机与 unit-mac-04 均无免密 sudo |
| **生产版 watchdog 的同一暴露面** | **U** | `tools/ts_proxy_watchdog.sh` 自身 shebang 也是 `#!/usr/bin/env bash`（且有合同测试 `test_ts_proxy_watchdog.py::…startswith("#!/usr/bin/env bash")` 锁定）⇒ 同一机制在真正跑它的主机上同样可能发生；该脚本**不在** unit-mac-04、也不在本机运行 ⇒ 实际部署主机本轮无权限访问，未取证 |
| 本机全量回归的稳定性 | 已改善但未根治 | 负载来自并发跑多轮回归 + 198 MB 日志排空；CI 专用 runner 无此负载 ⇒ 远端全绿 |

---

## 13. 追加：遗留逐项收口 —— 5 个失败 LaunchAgent 定性 + tailnet 转发探测定性化 + doc-backup 中继耐受（2026-12-24 18:05–19:0x）

> **append-only 纪律**：§1–§12 及其原文不改写；本节记录「台账里剩下的待决遗留」逐项取证与处置的结果。
> 标记沿用本仓纪律：**C**=Confirmed / **P**=Proposed / **H**=Hypothesis / **U**=Unknown。

### 13.1 盘点口径（「5 个僵尸 LaunchAgent」到底指哪 5 个）

台账此前只写「5 个僵尸 LaunchAgent 的处置方式（移 `disabled/` 还是修根因）」，**没有写明具体所指**。本轮按**可复现的证据口径**重新定义并盘点：

> 口径 = **非 Apple 且 `last exit code` 非零** 的 launchd agent。

```bash
for a in $(launchctl list 2>/dev/null | awk 'NR>1{print $3}' | grep -E '^(com\.|ai\.|local\.|localbrain\.|pro\.)'); do
  printf '%-52s ' "$a"
  launchctl print gui/$(id -u)/$a 2>/dev/null | grep -E '^	(state =|runs =|last exit code)' | tr -d '\t' | tr '\n' ' '; echo
done
```

实测命中**恰好 5 个** ⇒ 与台账口径吻合，无需猜。

### 13.2 逐项定性（2 真问题 / 1 从属 / 1 健康 / 1 探测器正常）

| # | agent | runs / last exit | 现象 | 定性 | 本轮处置 |
|---|---|---|---|---|---|
| 1 | `com.genesis.service-drift-check` | runs=1 / exit 1 | 07:00 日历作业，跑完即退 | **探测器正常工作**（exit 1 = 「报出了漂移」，见 §13.2.1） | **不动** |
| 2 | `com.local.tailnet-forward` | 修前持续增长 / exit 1 | 绑 tailnet IPv4 转发 4 个端口，反复退出→重启 | **真 churn**：探测误判（§13.3） | **修根因** |
| 3 | `com.user.ssh-tunnel-unit-mac-03-lms` | runs=10 / exit 255 | ssh 隧道 | **健康**：pid 46005 已连续运行 12 h+、11234 LISTEN、端到端 `via_tunnel=200`；exit 255 是早前 tailnet 瞬时抖动 | **不动** |
| 4 | `com.fleetops.doc-backup-run` | runs=1 / exit 3 | 04:35 日历作业 | **从属失败**：exit 3 =「已有备份正在运行（锁被占用）」，被 #5 长期占锁拖累 | #5 退役后自动消解 |
| 5 | `com.fleetops.doc-backup-resume-20261223` | runs=30 / exit 1 | 一次性补传作业，`KeepAlive{SuccessfulExit:false}` ⇒ 失败即无限重启 | **真 thrash**：每轮 ~663 s 且长期独占全局锁 | **退役**（§13.5） |

#### 13.2.1 drift 探测器的 exit=1 是「报出了问题」，不是「探测器坏了」

- **语义证据**（`~/monitoring/service_drift_check.py`）：L327–331 —— 检出漂移打印 `DRIFT: {n}` 并 `return 1`，无漂移打印 `DRIFT: 0 → OK` 并 `return 0`；L175 另有 `return 2`（探测本身出错）。⇒ **exit 1 = 报出了漂移**。
- **实测**：手工跑 `bash ~/monitoring/service_drift_daily.sh` ⇒ **rc=1**，输出与今日 07:00 那次一致（`~/monitoring/drift/drift-20261224-070005-39485.log`）。
- **形态**：`StartCalendarInterval{Hour:7, Minute:0}` ⇒ `runs=1`、`state = not running` 是日历作业的**正常形态**，不构成 thrash。
- ⇒ **不粗暴禁用**。若禁用它，恰好会**关掉漂移探测器**，与治理目标相反。

#### 13.2.2 drift 6 项的分级（本轮只做判定与记录，**不改他机绑定**）

| # | 漂移项 | 归属 | 本轮处置 |
|---|---|---|---|
| 1 | `L3 mismatch: ops-console host=unit-ops-01 expected=fleet-svc-a` | 登记口径（`OPS_CONSOLE_CANONICAL_HOST='fleet-svc-a'`） | 记录，等属主裁定 |
| 2 | `launchd missing: com.fleetops.ops-console` | 远端 unit-mac-04 | 记录，**不改他机** |
| 3 | `launchd missing(local): com.genesis.command-board-sync` | 本机（连 plist 都不存在） | 记录 |
| 4 | `port metrics-exporter:9100 bind=['100.106.3.109','127.0.0.1']`（期望 loopback） | unit-mac-04 | **U**：是否既定意图需属主/属地确认 |
| 5 | `port ops-console:18634 bind=['100.106.3.109']`（期望 loopback） | unit-mac-04 | 同上 |
| 6 | `cockpit address=100.64.110.118`（= home-mac-01，期望 100.106.3.109） | 口径 | 记录 |

### 13.3 F1：`tools/tailnet_forward.py` 探测三态化 + 去抖（修 §13.2 #2 的 thrash 根因）

**原理**

旧实现里 `resolve_tailnet_ipv4()` 返回 `None` 混着**两种完全不同的含义**：「地址真的没了」与「CLI 探测失败（5 s 超时 / 异常被 `except` 吞掉）」；而 main 里是 `if not resolve_tailnet_ipv4(): return 1` ⇒ **一次探测超时就等于判定「地址消失」** ⇒ `rc=1` ⇒ launchd（`KeepAlive{SuccessfulExit:false}`）15 s 后重启 ⇒ 4 个转发端口反复中断（修前实测 12 小时内 4 轮 bind → 退出 → 重启）。

**反证（证明是误判而非真故障）**：`for i in $(seq 1 20); do tailscale ip -4; done` ⇒ **20/20 OK**，连续 10 次耗时合计 **1.1 s** ⇒ CLI 本身很稳，旧码是把**偶发失败**当成了**地址消失**。

**改动**（`tools/tailnet_forward.py`，+55/−13）

| # | 改动 | 参数（可用环境变量覆盖） |
|---|---|---|
| 1 | `resolve_tailnet_ipv4()` 改为返回 **三态** `(状态, 地址)`：`ok`（daemon 正常应答且给出 100.x）/ `gone`（daemon 正常应答但没有 100.x）/ `unknown`（CLI 超时或非 0 退出） | — |
| 2 | 探测超时 5 s → **10 s**，且内部**重试 2 次**（每次间隔 1 s） | `TAILNET_FORWARD_RESOLVE_TIMEOUT` / `TAILNET_FORWARD_RESOLVE_RETRY` |
| 3 | 新增**纯函数** `liveness_verdict(miss, unknown)`：连续确认消失 `miss` ≥ **3** ⇒ `gone`；连续探测失败 `unknown` ≥ **10** ⇒ `unknown_timeout`；否则 `continue` | `TAILNET_FORWARD_MISS_TOLERANCE` / `TAILNET_FORWARD_UNKNOWN_TOLERANCE` |
| 4 | main 循环按状态**分别计数**：`ok` 清零；`unknown` 只加 unknown 计数（**不算消失**）；只有 `gone` / `unknown_timeout` 才 `return 1` | 轮询间隔仍为 30 s |
| 5 | 启动等待阶段（60 × 5 s）同样走三态，不再把「没解析到」直接当失败 | — |

**为什么这么修**：**不降低检测灵敏度** —— 真消失仍会在 3 次确认（≈90 s）后退出并由 launchd 自愈；daemon 真死则 10 次探测失败（≈5 min）后升级为退出。只是把「探测失败」从「地址消失」里**摘出来**。

**测试**：新增 `tests/test_tailnet_forward.py`，**11 条合同测试**（三态解析、`miss` 2/3 与 `unknown` 9/10 的阈值边界、`unknown` 不得被当成 `gone`、`ok` 后计数清零、退出码必须非 0 等）⇒ `11 passed`。

**运行态验证**（修复后实测）

```bash
launchctl kickstart -k gui/$(id -u)/com.local.tailnet-forward && sleep 8
launchctl print gui/$(id -u)/com.local.tailnet-forward | grep -E '^	(state =|runs =)'
tail -6 ~/.local/log/tailnet-forward.log
for p in 8000 1234 11434 18080; do nc -z -G 3 100.68.80.44 $p; done
```

| 判据 | 实测 |
|---|---|
| 重启计数 | ≥75 s（≥2 个 30 s 解析周期）观察窗内 `runs` **恒为 5**，不再增长 |
| 日志 | 尾部为 `bind=100.68.80.44 ports=[8000, 1234, 11434, 18080] -> 127.0.0.1 同端口`，**无新的「消失」日志** |
| 功能 | 4 个转发端口在 tailnet 侧 `nc -z` 全部 **succeeded**（8000 / 1234 / 11434 / 18080） |

### 13.4 F2：`hosts/infer-01/bin/doc-backup` 对中继拥塞更耐受（修 §13.5 的失败放大器）

**原理**

unit-nas-01 的 rsync daemon 走 tailnet **DERP 中继**（对称 NAT，见 §9）。中继拥塞时 TCP 握手迟迟完不成 ⇒ rsync 报 `code 35 timeout waiting for daemon connection` ⇒ **整趟 11–22 分钟的传输作废**。

**时间关联证据**：2026-12-24 18:23:27–18:24:04 的 code 35 失败窗口，与本机用**同一条 DERP(tencent-light) 中继**压 198 MB 日志排流的窗口重合 ⇒ 属**连带损伤**，不是持久故障（旁证：握手实测 8/8 OK、2–3 s/次）。

**第二个短板**：短暂失败只重试 **2** 次、退避只有 3/5/7/9 s —— 对拥塞中的中继明显不够。

**改动**（`hosts/infer-01/bin/doc-backup`，+13/−5）

| 项 | 改前 | 改后 | 理由 |
|---|---|---|---|
| `--contimeout` | 30 | **90** | 握手窗口放宽 ⇒ 不再因一次握手迟成就丢掉整趟传输 |
| `transient_attempts` 默认 | 2 | **4** | `DOC_BACKUP_TRANSIENT_ATTEMPTS` 仍可覆盖 |
| 退避（rsync 与 sqlite **两处**） | `min(3 + 2a, 15)` → 3/5/7/9 s | `min(10 + 10a, 60)` → **10/20/30/40 s** | 拥塞中继需要更长的让路时间 |

**部署**：仓内文件与运行副本 `~/.local/bin/doc-backup` 的 **sha256 完全一致** = `6e59e7385a9ecc95330bf9ab85de72a95908f9b7735235affd175ad578e3b5ef`；部署前已留备份 `~/.local/bin/doc-backup.bak-20261224T183955`。

**验证**：新一轮运行的 rsync 实参实测已是 `--contimeout=90`（`pgrep -fl 'rsync -a --partial'` 实测，见 §13.5）。

### 13.5 F3：一次性 resume 作业退役（消除「占锁 ⇒ 正规作业 exit 3」的从属失败）

**故障链**

`com.fleetops.doc-backup-resume-20261223` 的 plist 用 `KeepAlive{SuccessfulExit:false}` ⇒ **每次失败 launchd 15 s 后重启**，runs 一路涨到 **30**，每轮 ~663 s；期间它长期独占全局锁 `~/.local/state/doc-backup/run.lock`（`fcntl.flock`）⇒ 04:35 的正规作业 `com.fleetops.doc-backup-run` 撞上锁 ⇒ **exit 3「已有备份正在运行（锁被占用）」**（提示语见 `hosts/infer-01/bin/doc-backup` L1114）。

**处置与实测（按顺序，每步都可回退）**

1. `launchctl disable gui/$(id -u)/com.fleetops.doc-backup-resume-20261223` ⇒ **失败后不再无限重启**（实测 `launchctl print-disabled gui/$(id -u)` ⇒ `"com.fleetops.doc-backup-resume-20261223" => disabled`），且**不打断当时正在跑的传输**（实测 disable 前后该 job 仍 `state = running`）。
2. `launchctl bootout gui/$(id -u)/com.fleetops.doc-backup-resume-20261223` ⇒ rc=0，doc-backup 与 rsync 子进程全部停止；随后 plist 移入 `~/Library/LaunchAgents/disabled/com.fleetops.doc-backup-resume-20261223.plist`（**文件保留**，随时可移回）。
   退役后实测：`launchctl print` ⇒ `Could not find service "com.fleetops.doc-backup-resume-20261223" in domain for user gui: 501`；`launchctl list` 中已无该 label；`launchctl print-disabled` 中 disable 标记**仍在** ⇒ **即使把 plist 移回也不会自动拉起**（要恢复需 `launchctl enable`）。
3. **锁验证**（与 `doc-backup` 同款 `fcntl.flock` 非阻塞探测）：退役后 `~/.local/state/doc-backup/run.lock` **可获取** ⇒ 确认无备份进程占锁（= 04:35 那轮 exit 3 的直接成因已消除）。
4. **正规作业接管**：`launchctl kickstart -k gui/$(id -u)/com.fleetops.doc-backup-run` ⇒ rc=0；25 s 后实测 `state = running`、`runs = 2`、`pid = 95608`，且**全局锁已被该作业持有** ⇒ 成功越过 exit 3 分支；本次运行日志中「锁被占用」出现 **0 次**（`~/Library/Logs/doc-backup-run.err.log` 里累计的 2 条属历史运行记录）。NAS 侧已创建新快照目录 `documents/snapshots/20261224T105353Z`。

⚠ **遗留（待属主确认，本轮不删）**：被中断的那次传输在 NAS 侧留下 `documents/snapshots/20261222T065850Z`（103 MB 不完整目录）。按 `plan_retention`（按 ts 排序保留最新 `keep=7` 个，且该目录名是**合法** ts ⇒ 参与轮换）它当前落在「最新 7 个」之内 ⇒ **不会**被下一次成功运行的 retention 自动清掉，会长期占用约 103 MB。删除属不可逆操作 ⇒ 需属主点头。另注：下一次**成功**运行的 retention 会顺带删掉最老的两个快照（含 2026-12-16 那份 38 GB 全量快照）—— 这是工具既定行为，本轮不改。

### 13.6 本节仍为 U / 不动的项

| 项 | 状态 | 说明 |
|---|---|---|
| 内核 exec 路径整体停滞的根因 | **U** | 需 root 级 `dtruss`/`fs_usage`；本机与 unit-mac-04 均无免密 sudo |
| 生产版 `tools/ts_proxy_watchdog.sh` 的同一暴露面 | **U** | 其 shebang 仍是 `#!/usr/bin/env bash`（合同测试锁定）；实际部署主机本轮无权限访问 |
| drift 6 项中 2 项端口绑定（§13.2.2 #4/#5） | **U** | 是否为舰队既定意图需属主/属地确认 ⇒ 本轮**不改他机绑定** |
| fleet-ops 仓内 13 个 worktree（多在 `~/orca/workspaces/`） | **不动** | 属他人 Orca 工作区资产，非本轮遗留 |
| `omlxPromptCacheMaxSizeGiB=auto` | **U** | 取值语义未验证且会被 app 回写 |
| `modelLoadingGuardrails.alwaysAllowLoadAnyway=true` | **保留** | 改 false 会堵死加载路径（256k 需 ~42 GB ≫ 4 GB 阈值） |

### 13.7 本节改动的文件清单（随本节同一提交入库）

| 文件 | 改动 |
|---|---|
| `tools/tailnet_forward.py` | 探测三态化 + 去抖 + 纯函数 `liveness_verdict`（+55/−13） |
| `tests/test_tailnet_forward.py` | **新增** 11 条合同测试 |
| `hosts/infer-01/bin/doc-backup` | `--contimeout` 90 / 重试 4 次 / 退避 10–40 s（+13/−5） |
| `docs/INCIDENT-2026-12-24-stale-bind-address-thrash.md` | 本节 §13 |

⚠ 本仓工作树另有**他人未提交改动 16 项**（`config/logs.toml`、`hawkui/web/*`、`deploy/net01/tailscaled-health-watchdog.sh`、`tools/rotate_logs.py`、`tests/test_rotate_logs.py` 等）⇒ 提交一律走 pathspec 隔离，**不代他人提交**。

### 13.8 订正 §13.1/§13.2：盘点口径是**时点相关**的（2026-12-24 19:0x 复测）

§13.1 的「恰好 5 个」是 **18:05–18:40** 之间的实测值。到 19:0x 用**同一条命令**复测，非零集合变成 **6 个**：

| 新增 | runs / last exit | 现象 | 定性 |
|---|---|---|---|
| `com.local.maintenance` | runs=24 / exit 1 | 每 15 分钟一次的日历作业（`StartCalendarInterval{Minute:15}`），跑 `~/.local/bin/schedulers/local-maintenance.sh`；任一 step 失败即 exit 1 | **真失败**（非 thrash）：失败 step = `magpie-refresh`（rc=1，dur 3 s），根因见 local-ops 台账 附录 M |

**为什么 18:40 前它不在集合里**：它的 `magpie-refresh` step 只在 `HOUR ∈ {00,06,12,18}` 跑；18:15 启动的那一轮直到 **18:41:59** 才跑完并失败 ⇒ 在此之前 `last exit code` 还是上一轮的 0。

⇒ **口径修正**：「5 个僵尸 LaunchAgent」这个台账数字**不能当稳态口径**用；正确口径是「**任一时点**上非 Apple 且 `last exit code` 非零的 agent」，数量随时间变化。§13.2 那 5 项各自的定性**不变**（都已处置），第 6 项按上表定性记录并已把根因写进 local-ops 台账附录 M。

### 13.9 订正 §13.5：NAS 侧不完整快照 `20261222T065850Z` 已删除（2026-12-25 13:0x）

§13.5 末尾「⚠ **遗留（待属主确认，本轮不删）**」记录了 NAS 侧 `documents/snapshots/20261222T065850Z`（103 MB 不完整目录）。该行**原文保留**；其**时效性**由本节更新：属主已授权（「2 3 4 按照你的建议来」），按建议**删除**该目录并已执行。

| 测项 | 实测 |
|---|---|
| 目标路径 | `ssh unit-nas-01` ⇒ `/home/xiamingxing/backups/doc-backup/documents/snapshots/20261222T065850Z` |
| 删除前规模 | **103 MB / 632 个文件** |
| 对照（完整快照 `20261218T203550Z`） | **6.4 GB / 13 784 个文件** ⇒ 目标确为中断留下的**不完整**副本 |
| 并发检查 | 删除时 NAS 上只有常驻 `rsync --daemon`，**无传输任务在跑** |
| 执行 | 路径白名单校验（必须匹配 `<snapshots>/2026????T??????Z`）后 `rm -rf` ⇒ 目录已消失，剩余 **7** 个快照 |
| 空间 | `/home` 池 11 T，已用 417 G（4%） |

**影响面**：只删除一份不完整副本；源文档树与其它完整快照未动。§13.5 里「下一次**成功**运行的 retention 会顺带删掉最老的两个快照（含 2026-12-16 那份 38 GB 全量快照）」仍是工具既定行为，本轮未改。

