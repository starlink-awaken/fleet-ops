# RUNBOOK · unit-mac-04 恢复手册(带外 → 采集 → Tailscale → 内存)

> **适用**: unit-mac-04 处于「主机活着但带外/采集通道被拒」或「重启后 tailnet 离线」。
> **证据基线**: 2026-12-05 15:23–16:12 实测(见 `docs/PLAN-2026-12-05-unit-site-reliability.md` §0);现场取证原文见 `docs/RUNBOOK-tailscale-direct-unit-mac-04.md`。
> **纪律**: 设施设备「不登录不猜口令」;**每一节都有判读表**,结论以系统原话为准,判定不靠推测。
> **现役地址/端口(2026-12-05 实测)**:
> | 主机 | LAN | tailnet | tailscaled 本地 UDP 端口 |
> |---|---|---|---|
> | unit-mac-04 | `192.168.77.204` | `100.73.85.45` | `41641` |
> | unit-mac-03(中枢) | `192.168.77.203` | `100.93.88.38` | `41642` |

---

## 0. 三分诊:先判断断在哪一层

### 0.1 执行位置与前置条件

| 节 | 能在哪台机执行 | 需要人到现场吗 |
|---|---|---|
| §0 三分诊 | 中枢 unit-mac-03 | **否**(远程可做) |
| §1 授权层修复 | unit-mac-04 **本机** | **是**(SSH 已断,进不去;见下) |
| §2 崩溃取证 | unit-mac-04 **本机** | **是** |
| §3 Tailscale 常驻化 | unit-mac-04 **本机** | **是**(改 LaunchDaemon / 首次授权) |
| §3.5 derpMap 核对 | 任一联网机器 | 否 |
| §4 内存上限 | unit-mac-04 **本机** | **是** |

> ⚠ **你不在现场时的正确做法**:先在**中枢**跑完 §0,把三分诊结论定下来;
> §1/§2/§3 的现场动作需要**有人在 unit-mac-04 机器前**。
> **不要为了进去而猜口令、不要试登账号后端**——这是仓内纪律(`docs/SECURITY.md`)。
> §0 与 §3.5 不需要现场,先把这两步的结论留档。

### 0.2 现场一条命令跑完三分诊

在**中枢 unit-mac-03** 上执行(仓库根目录下执行,`-F generated/ssh_config.fleet` 是相对路径):

```bash
ssh -F generated/ssh_config.fleet -o BatchMode=yes unit-mac-03 'ping -c 2 -W 1000 192.168.77.204 | tail -2; nc -z -G 3 192.168.77.204 22 && echo tcp22_OPEN || echo tcp22_CLOSED; ssh -o BatchMode=yes -o ConnectTimeout=6 192.168.77.204 "echo SSH_OK" 2>&1 | tail -1'
```

### 0.3 判读表

| 看到什么 | 结论 | 下一步 |
|---|---|---|
| ping 通 + `tcp22_OPEN` + `Permission denied` | 传输层与 sshd 都活着,**断在授权层** | → §1 |
| ping 通 + `tcp22_OPEN` + `SSH_OK` | SSH 正常,问题不在带外 | → 按现象选 §2/§3 |
| ping 通 + `tcp22_CLOSED` | sshd 没监听(机器活着) | → §1.6(看 sshd 服务状态) |
| `Connection refused` | sshd 没监听(同上,换个说法) | → §1.6 |
| ping 不通 | 网络层 / 机器已死 | 现场确认电源与网线;ping 通再回 §0 |
| `Permission denied` 且**耗时 0.07s** | sshd 秒回 ⇒ 已连上但认证被拒 | → §1(这正是 2026-12-05 的形态) |

> 📌 **面板上怎么看**:`tools/collect.py` 的 `classify_failure()` 把 `Permission denied` / `Connection refused` 归为
> **`reach=noaccess`**(不是 `down`),阈值组 `[reach].noaccess = "warn"`。
> ⇒ 面板显示 unit-mac-04「不可达但不是宕机」时,**先怀疑授权层,不要先怀疑机器或网络**。
> (依据:`tools/collect.py` `classify_failure()`;`config/thresholds.toml` `[reach]`)

### 0.4 现场取证的原话(2026-12-05 基线,用来对照)

| 事实 | 原话 / 实测 |
|---|---|
| 崩溃时刻 | panic `2026-12-05 14:02:02` ↔ `kern.boottime` `14:02:16` |
| 崩溃机制 | `userspace watchdog timeout: no successful checkins from WindowServer (2 induced crashes) in 123 seconds` |
| 内存现场 | `Compressor Info: 21% of compressed pages limit (OK) and 100% of segments limit (BAD)`;90 swapfiles |
| 告警太晚 | 中枢 13:58 采到 `swap_used_pct=97.2% (>= 90) crit`(距 panic 仅 4 分钟) |
| 授权层被拒 | 中枢侧 15:59 SSH **三次三次** `Permission denied`(real 0.07s,端口 22 open)⇒ 断在授权层 |

---

## 1. 授权层修复(最优先:没有它,采集与带外全断)

> **执行位置**:unit-mac-04 **本机**。SSH 已断 ⇒ 进不去 ⇒ 需人在机器前。
> **判读依据**:`sshd` 的日志原话 + `authorized_keys` 原文。

### 1.1 取证 —— sshd 日志是唯一真源

```bash
sudo log show --last 15m --predicate 'process == "sshd"' | tail -40
# 只看认证拒绝的行(更快):
sudo log show --last 30m --predicate 'process == "sshd" AND eventMessage CONTAINS "Authentication refused"'
# sshd 的生效配置(判断 StrictModes 是否开着):
#   ⚠ macOS 上 `sshd -T` / `sshd -t` 必须用 root 跑(主机私钥是 root-only,
#     非 root 会报 "sshd: no hostkeys available -- exiting." —— 那不是故障)。
sudo /usr/sbin/sshd -T | grep -E 'strictmodes|authorizedkeysfile'
```

> 读不到生效配置时的兜底(直接读配置文件):
> `sudo grep -E '^(StrictModes|AuthorizedKeysFile)' /etc/ssh/sshd_config`
> ⚠ **配置里没写 `StrictModes` ⇒ 取默认值 `yes`** ⇒ sshd 就会做 `safe_path()` 检查、
> 静默忽略权限/属主不合规的 `authorized_keys`。
> (实测 2026-12-05:该机 `/etc/ssh/sshd_config` 里有 `AuthorizedKeysFile .ssh/authorized_keys`,
> **没有** `StrictModes` 行 ⇒ 走默认 `yes` ⇒ 权限问题确实会被静默忽略)

**判读表**

| 日志原文关键字 | 含义 | 下一步 |
|---|---|---|
| `Authentication refused: bad ownership or modes for file .../authorized_keys` | `authorized_keys` 权限/属主不合规 | → §1.2 第 ③ 行 |
| `Authentication refused: bad ownership or modes for directory .../.ssh` | `.ssh` 目录权限/属主不合规 | → §1.2 第 ② 行 |
| `Authentication refused: bad ownership or modes for directory /Users/<user>` | 家目录权限/属主不合规 | → §1.2 第 ① 行 |
| `Could not open authorized keys` / `no authorized keys` | 文件缺失/被清空/写坏 | → §1.4 |
| 有 `Accepted publickey` | 认证其实是通的,问题在别处 | 回 §0 重新判读 |
| 无相关行 | 不是 sshd 拒绝的原因 | → §1.3 |

### 1.2 修复权限与属主(只改权限与属主,**不改密钥内容**)

先看现状,再备份,最后才修:

```bash
# ① 家目录
ls -ld "$HOME"; stat -f '%Sp %Su:%Sg %OLp %N' "$HOME"
# ② ~/.ssh 目录
ls -ld "$HOME/.ssh"; stat -f '%Sp %Su:%Sg %OLp %N' "$HOME/.ssh"
# ③ authorized_keys
ls -l "$HOME/.ssh/authorized_keys"; stat -f '%Sp %Su:%Sg %OLp %N' "$HOME/.ssh/authorized_keys"

# 备份(回滚点):先复制,再动权限
cp -p "$HOME/.ssh/authorized_keys" "$HOME/.ssh/authorized_keys.bak-$(date +%s)"

# 修复(目标账号 = 当前登录用户;台账 ssh_user 见 inventory/hosts.toml,unit-mac-04 = xiamingxing)
sudo chmod 700 "$HOME/.ssh"
sudo chmod 600 "$HOME/.ssh/authorized_keys"
sudo chown "$USER" "$HOME/.ssh" "$HOME/.ssh/authorized_keys"
sudo chmod go-w "$HOME"        # 仅当日志指向家目录时才需要这一步
```

**判读表(修完立刻复核)**

| 复核看到 | 结论 | 下一步 |
|---|---|---|
| `~/.ssh` = `drwx------`、属主是登录用户 | 目录合规 | 继续看 ③ |
| `authorized_keys` = `-rw-------`、属主是登录用户 | 文件合规 | → §1.5 验证 |
| 家目录组/其他**可写**(如 `drwxrwxr-x`、组位 `w`) | sshd 会静默忽略该文件 | 执行 `sudo chmod go-w "$HOME"` 后复核 |
| 属主不是登录用户也不是 root | sshd 同样会忽略 | 执行 `sudo chown` 后复核 |

> 📌 **判定口径与仓内探针一致**:OpenSSH 的 `safe_path()` 逐级向上遍历规范化路径、**检查到家目录才停下**,
> 三处(`$HOME` / `$HOME/.ssh` / `$HOME/.ssh/authorized_keys`)**都不能被组或其他可写**,属主按 **uid** 比
> (属主 uid 必须等于登录用户 uid 或 `0`)。
> ⇒ 权限位里**只有"可写"是致命的**;`755` 的家目录、`644` 的 `authorized_keys` 不会被 sshd 拒绝,
> 但按本仓规范仍统一收成 `700`/`600`。
> (依据:`probes.d/ssh_auth_guard.sh` 头注与实现)

### 1.3 校验两把公钥还在(比对**指纹**,不比对密钥内容)

服务端(本机)列出 `authorized_keys` 里每把公钥的指纹与注释:

```bash
ssh-keygen -lf "$HOME/.ssh/authorized_keys"
# 连同行号、类型与注释一起看:
#   ⚠ authorized_keys 的选项(如 from=)出现在【第 1 个字段】,注释在【最后 1 个字段】——
#     2026-12-05 曾经在这里读错过字段,把注释误当成 from= 限制(结论作废,已订正)。
awk '{print NR": "$1" ... "$NF}' "$HOME/.ssh/authorized_keys"
# 单独确认【有没有】 from= 之类的来源限制(2026-12-05 实测:两把公钥都没有 from=):
grep -c 'from=' "$HOME/.ssh/authorized_keys"
```

客户端(中枢 / MBP)算自己的公钥指纹(**只读私钥导出公钥,不打印私钥**):

```bash
ssh-keygen -y -f ~/.ssh/id_ed25519 | ssh-keygen -lf -
# 或者已有 .pub 文件时:
ssh-keygen -lf ~/.ssh/id_ed25519.pub
```

> 📌 **为什么用指纹而不是逐字比对**:两把公钥的完整原文已落在
> `docs/PLAN-2026-12-05-unit-site-reliability.md`(§0 S5 与 Task B1),
> 本手册不重复抄写密钥材料;指纹比对还能顺带确认**是哪一把**公钥被授权
> (2026-12-05 的误判正是把 `awk` 输出的字段读错)。
> 📌 **为什么单独查 `from=`**:来源限制一旦存在,就是**授权策略**问题(与权限问题完全不同的处置);
> 2026-12-05 的实测定论是**两把公钥都在、且都没有 `from=`** ⇒ 断点在权限/属主,不在策略。
> 现场若查出来**有** `from=`,结论要当场改写,别再按权限方向排查。

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| 中枢的 SHA256 指纹出现在 `ssh-keygen -lf` 输出里 | 中枢公钥在位 | 继续查 MBP 的指纹 |
| `ssh-keygen -lf` 输出里带注释(如中枢的 `fleet-ops-M6`) | 注释可对上 ⇒ 确认是哪一把 | 与客户端指纹逐字对齐 |
| MBP 的 SHA256 指纹也在 | 两把都在 ⇒ 授权内容没问题 | 继续看 `from=` 计数 |
| `grep -c 'from='` = `0` | 无来源限制 ⇒ 与 2026-12-05 实测一致,根因是权限/属主 | → §1.2 |
| `grep -c 'from='` > 0 | **授权策略**问题(不是权限问题) | 把 `from=` 原文与来源 IP 对照后再决定 |
| 只有一把在 | 第二把被删/被覆盖 | → §1.4 |
| 两把都不在,但文件非空 | 文件被写了别的东西 | → §1.4(用备份恢复) |
| 文件为空(0 行) | 被清空 | → §1.4 |

### 1.4 若文件被清空/被覆盖:从备份恢复

```bash
ls -lt "$HOME/.ssh/"authorized_keys.bak-* | head -3
cp -p "$(ls -t "$HOME/.ssh/"authorized_keys.bak-* | head -1)" "$HOME/.ssh/authorized_keys"
chmod 600 "$HOME/.ssh/authorized_keys"
chown "$USER" "$HOME/.ssh/authorized_keys"
```

> 没有备份时的兜底:**不要手写公钥**。在客户端上取公钥原文
> (`cat ~/.ssh/id_ed25519.pub`,或 `ssh-keygen -y -f ~/.ssh/id_ed25519`)逐行追加到 `authorized_keys`,
> 追加完再 `chmod 600` + `chown`。
> 认证密钥(authkey)属凭据,**不得写入本仓**(`tests/test_no_secrets.py` 会扫)。

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `ls` 列出了带时间戳的 `.bak-*` | 有回滚点 | 执行恢复命令 → §1.3 复核指纹 |
| `ls` 报 `No such file` | 从来没备份过 | 走上面的客户端取公钥兜底 |
| 恢复后指纹表仍缺一把 | 备份本身就不全 | 走客户端兜底追加 |

### 1.5 验证(在中枢执行,远程可做)

```bash
ssh -F generated/ssh_config.fleet -o BatchMode=yes unit-mac-03 'ssh -o BatchMode=yes -o ConnectTimeout=6 192.168.77.204 "echo SSH_OK; uptime"'
```

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `SSH_OK` + `uptime` 输出,整段 ≤10s | 带外通道恢复 | → 等中枢下一轮采集(≤5 分钟)看 `reach` |
| 仍 `Permission denied` | 权限没修对(回 §1.2 复核)或密钥不在位(回 §1.3) | 回到 §1.2 |
| `Host key verification failed` | 主机密钥变了(重装/换机) | 人工确认后 `ssh-keygen -R 192.168.77.204` 再试 |
| 中枢采集恢复后 `reach=ok` | 采集通道恢复 | 查 `sshkey_perm_bad=0` 即本层收口 |

> 📌 **仓内自带的守卫(A2)**:采集面会同时量出
> `sshkey_perm_bad`(0=合规 / 1=不合规)、`sshkey_mode`、`sshdir_mode`、`sshhome_mode`
> —— 探针 `probes.d/ssh_auth_guard.sh`,阈值组 `[sshkey_perm_bad]`(warn 0.5 / crit 0.5),
> 告警 check 名 **`sshkey_perm`**。
> ⇒ 面板上 `sshkey_perm` 告警 = sshd 正在静默忽略 `authorized_keys`;修好后该告警应自动消失。
> ⚠ **探针只量"采集账号自己"的 `~/.ssh`**:unit-mac-04 的台账 `ssh_user = xiamingxing`
> ⇒ 它量的是 `/Users/xiamingxing/.ssh`;**若某台机的 `ssh_user` 是 root,它量的是 `/root/.ssh`**。
> (依据:`inventory/hosts.toml`;`probes.d/ssh_auth_guard.sh`)

### 1.6 sshd 没监听时的兜底(§0 判到 `tcp22_CLOSED` 才走)

```bash
sudo /usr/sbin/sshd -t                                  # 配置语法自检(必须 root)
sudo launchctl print system/com.openssh.sshd 2>&1 | head  # 看系统级 sshd 是否加载
sudo /usr/sbin/sshd -D -p 22                            # 前台起一个(排障用,确认能起再 Ctrl-C)
```

> 📌 **别用 `launchctl list | grep sshd` 判断 sshd 是否在跑**:用户域里只有 `com.openssh.ssh-agent`;
> sshd 是**系统域**服务(`system/com.openssh.sshd`),要用 `sudo launchctl print system/com.openssh.sshd` 看。

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `launchctl print system/com.openssh.sshd` 显示 `state = running` 但 22 不在 | socket 绑定/防火墙问题 | `sudo lsof -nP -iTCP:22 -sTCP:LISTEN` |
| `launchctl print` 报 `Could not find service` | sshd 服务没加载 | `sudo launchctl bootstrap system /System/Library/LaunchDaemons/sshd.plist` |
| `sshd -t` 报配置错误 | 配置坏了 | 修 `/etc/ssh/sshd_config` 后 `sudo launchctl kickstart -k system/com.openssh.sshd` |
| `sshd -t` 报 `no hostkeys available` | **不是配置错**,是没用 root 跑 | 补 `sudo` 重跑 |
| `sshd -D` 能起来且 22 开始监听 | 服务本身没问题,只是没加载 | `sudo launchctl kickstart -k system/com.openssh.sshd` |

---

## 2. 崩溃取证(在 unit-mac-04 本机执行)

> **执行位置**:unit-mac-04 **本机**(需人在现场)。

```bash
ls -lt "$HOME/Library/Logs/DiagnosticReports/"*.panic 2>/dev/null | head -5
ls -lt /Library/Logs/DiagnosticReports/*.panic 2>/dev/null | head -5
sysctl -n kern.boottime
sysctl -n hw.memsize
sysctl vm.swapusage
vm_stat | head -6
ps -Ao rss,pid,comm | sort -rn | head -15
```

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| panic `2026-12-05 14:02:02`,`kern.boottime` = `14:02:16`(±60s) | 已知事件:内存耗尽 ⇒ WindowServer 挂死 ⇒ watchdog 强制 panic | → §4 收紧内存;并按下方原话核对机制 |
| 另有一份 panic,时间 < 15:35 | 15:35 失联 = **第二次崩溃**,坐实 | → §4 全量收紧(减常驻集) |
| 只有一份 panic | 15:35 是网络/服务层问题,不是崩溃 | → §4 只做加地板 + 告警前置 |
| panic 报告里出现 `userspace watchdog timeout: no successful checkins from WindowServer (2 induced crashes) in 123 seconds` | 机制确认:WindowServer 无响应被 watchdog 强杀 | 与 §4 的内存结论合并记录 |
| panic 报告里出现 `Compressor Info: 21% of compressed pages limit (OK) and 100% of segments limit (BAD)`;90 swapfiles | 机制确认:压缩态段耗尽 = swap 打满 | → §4 |
| `vm.swapusage` 的 `used` 远高于 `total` 的 60% | swap 越 `warn=60` | → §4 |

> 📌 **仓内自带的崩溃前兆(A1)**:探针 `probes.d/host_mem.sh` 产出
> `panic_count_24h`(近 24 小时内核 panic 报告数)、`swap_total_mb`、`swap_free_mb`(swap 绝对容量),
> 以及 `oom_kills_total`(**仅 Linux** 有,/proc/vmstat;macOS 不产这个键 —— 面板上"未采集"是正常的)。
> 阈值组 `[panic_count_24h]`(warn 0.5 / crit 2)⇒ **`>=1` 次即 warn、`>=2` 次即 crit**;
> 告警 check 名 **`panic`**。
> ⇒ 面板上 `panic` 告警 = 这台机器已经崩过,先做本节取证。
> (依据:`probes.d/host_mem.sh`;`config/thresholds.toml`;`tools/collect.py`)

---

## 3. Tailscale 常驻化(不依赖图形登录)

> **执行位置**:unit-mac-04 **本机**。
> **根因**:2026-12-05 unit-mac-04 装的是 **Tailscale 用户态 App + 网络扩展
> `io.tailscale.ipn.macsys.network-extension`**,机器上**没有** `tailscaled` 守护进程 ⇒
> 整机重启后没人登录图形桌面 ⇒ 用户态 App 不启动 ⇒ tailnet 离线 76 分钟。
> (取证原文:`docs/RUNBOOK-tailscale-direct-unit-mac-04.md` §4.6)

### 3.1 先判形态(采集面口径,见 §3.2)

```bash
ps -Ao comm= | grep -x tailscaled && echo "MODE=daemon" || echo "no tailscaled process"
ps -Ao comm= | sed 's#.*/##' | grep -x 'Tailscale' && echo "app-process-present"
ps -Ao comm= | sed 's#.*/##' | grep -x 'io.tailscale.ipn.macsys.network-extension' && echo "network-extension-present"
```

**判读表**

| 看到 | 采集面 `ts_mode` | 结论 | 下一步 |
|---|---|---|---|
| 有 `tailscaled` 进程 | `daemon` | 已是守护进程形态,重启自启 | → §3.4 验证 |
| 有 `Tailscale` / `io.tailscale.ipn.macsys.network-extension`,**没有** `tailscaled` | `app` | 用户态 App 形态,依赖图形登录 | → §3.2 装 open-source tailscaled |
| 两个都没有 | `none` | Tailscale 没装/没跑 | 先确认是否安装,再 → §3.2 |

> 📌 **取值只有这三个**:`daemon`(有 `tailscaled` 守护进程)/ `app`(只有用户态 App 或网络扩展)/
> `none`(两者都没有)。**采集面不判定商店包**——App Store 用户态版这种形态只会读成 `app`;
> 要读到 `daemon`,只能装 open-source `tailscaled`(brew/pkgs + root LaunchDaemon)。
> (依据:`probes.d/ts_health.sh` 头注;`docs/RUNBOOK-tailscale-direct-unit-mac-04.md` §4.6)

### 3.2 装 open-source tailscaled(拿 `daemon` 形态的唯一路径)

标准件已在 unit-mac-03 验证过(`/Library/LaunchDaemons/com.tailscale.tailscaled.plist`),
unit-mac-04 **沿用同一形态、只把端口换成自己的 `41641`**。
关键参数(unit-mac-03 的原样,只有 `--port` 不同):

```xml
<key>ProgramArguments</key>
<array>
  <string>/opt/homebrew/bin/tailscaled</string>
  <string>--state=/var/lib/tailscale/tailscaled.state</string>
  <string>--socket=/var/run/tailscale.brew.sock</string>
  <string>--port</string>
  <string>41641</string>
</array>
<key>KeepAlive</key><true/>
<key>RunAtLoad</key><true/>
```

安装步骤:

```bash
brew install tailscale
ls -l /opt/homebrew/bin/tailscaled /opt/homebrew/bin/tailscale

# 先停用用户态 Tailscale App(否则两个实例抢同一台机器:争 utun 与网络扩展)
#   系统设置 → 通用 → 登录项与扩展 → 退出/卸载 Tailscale
# 确认 GUI 进程消失:
ps -Ao comm= | grep -x Tailscale || echo "GUI 版已退出"

# 写完整的 LaunchDaemon(可直接复制执行;先把旧件备份走)
sudo cp /Library/LaunchDaemons/com.tailscale.tailscaled.plist /tmp/com.tailscale.tailscaled.plist.bak 2>/dev/null || true
sudo tee /Library/LaunchDaemons/com.tailscale.tailscaled.plist >/dev/null <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.tailscale.tailscaled</string>
  <key>ProgramArguments</key>
  <array>
    <string>/opt/homebrew/bin/tailscaled</string>
    <string>--state=/var/lib/tailscale/tailscaled.state</string>
    <string>--socket=/var/run/tailscale.brew.sock</string>
    <string>--port</string>
    <string>41641</string>
  </array>
  <key>KeepAlive</key><true/>
  <key>RunAtLoad</key><true/>
</dict>
</plist>
PLIST
sudo chown root:wheel /Library/LaunchDaemons/com.tailscale.tailscaled.plist
sudo chmod 644 /Library/LaunchDaemons/com.tailscale.tailscaled.plist
sudo plutil -lint /Library/LaunchDaemons/com.tailscale.tailscaled.plist
sudo launchctl bootstrap system /Library/LaunchDaemons/com.tailscale.tailscaled.plist
```

> 📌 **端口纪律**:unit-mac-04 用 `41641`(保持它自己的原端口),
> unit-mac-03 用 `41642`;unit-mac-01 若也常驻化则用 `41643`。
> 三台不要混 —— 混了会让 tailnet 里出现重复端点与错误的打洞目标。

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `brew install` 后两个二进制都在 | open-source tailscaled 就位 | 停用用户态 App → 装 LaunchDaemon |
| `ps -Ao comm= \| grep -x Tailscale` 仍出得来 | 用户态 App 还在跑 | 从「登录项与扩展」里退出它,再复核 |
| `launchctl bootstrap` 报 `Load failed: 5` | plist 权限/路径/键名不对 | `sudo plutil -lint /Library/LaunchDaemons/com.tailscale.tailscaled.plist` 后重试 |
| `launchctl print system/com.tailscale.tailscaled` 有 `state = running` | 守护进程已起 | → §3.3 首次授权 |

### 3.3 首次接入(需要人在场,一次性)

```bash
sudo /opt/homebrew/bin/tailscaled --state=/var/lib/tailscale/tailscaled.state --socket=/var/run/tailscale.brew.sock --port 41641
# 另开一个终端:
/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock up --hostname unit-mac-04
```

> 首次接入需要一次交互授权(`tailscale up` 给出的授权 URL,或 tailnet authkey)。
> **authkey 是凭据,不得写进本仓、不得贴进本手册。**

CLI 包装(与 unit-mac-03 一致,让 `tailscale` 命令自动带上 `--socket`):

```bash
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/tailscale" <<'WRAP'
#!/bin/sh
exec /opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock "$@"
WRAP
chmod 755 "$HOME/.local/bin/tailscale"
```

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `up` 打印授权 URL,浏览器点完即成功 | 节点已入 tailnet | → §3.4 验证 |
| `up` 报 `authkey` 相关错误 | 授权方式不对 | 按控制台给的 authkey 重来(**不要写进仓**) |
| `status` 里 unit-mac-04 的地址是 `100.73.85.45` | 地址正确(与现役 tailnet IP 一致) | → §3.4 |
| `status` 显示的是别的地址 | 克隆过旧 state 或重复节点 | 换 `--state` 路径重新 `up`,并核对 tailnet 里没有第二个同名节点 |

### 3.4 验证(重启后,**不要登录桌面**)

在别的机器上:

```bash
tailscale status | grep unit-mac-04
tailscale ping --c 3 unit-mac-04
```

本机(看采集面口径):

```bash
ps -Ao comm= | grep -x tailscaled && echo "MODE=daemon"
lsof -nP -iUDP:41641          # 本地 UDP 监听端口应仍是 41641
```

> 📌 **端口查占用用 `lsof`,不要只靠 `netstat -an | grep`**:
> macOS 上 `netstat -an` 的输出里可能**没有 UDP 段**(实测如此),grep 会静默返回空
> ⇒ 看起来"端口没人占",其实是"没查到"。`lsof -nP -iUDP:41641` 才是可靠口径
> (有输出 = 有人在听;无输出 = 没人听)。
> (依据:2026-12-05 本机实测)

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `tailscale ping` 出 `direct` 或 `relay`,且**不是** offline | tailnet 在线 | 看下面的 `ts_mode` |
| `offline` 且 `ts_mode=daemon` | 守护进程在,但节点没连上 tailnet | 查 `tailscaled` 日志与授权状态 |
| `ts_mode=daemon`、`ts_gui_only=0` | **达成目标**:重启后不依赖图形登录也会起 | 记录结论并留证(§5) |
| `ts_mode=app` | 还在用户态 App 形态(用户态 App 未真正退出,或装错了东西) | 回 §3.2 |
| `lsof -nP -iUDP:41641` 显示 41641 被**别的**进程占着 | 端口冲突(常见:用户态 App 还在) | 先停用户态 App,再起 daemon |
| `lsof` 显示 41641 由 `tailscaled` 占着 | 端口正确 | 端口无冲突 |
| 端口变成 41642 等 | 端口被改过 | 改回 `--port 41641`(unit-mac-03 用 41642,不要混) |

> 📌 **仓内自带的形态守卫(A3)**:探针 `probes.d/ts_health.sh` 产出 `ts_running` / `ts_mode` / `ts_gui_only`;
> 阈值组 `[ts_gui_only]`(warn 0.5 / crit 1.5),`alert_hosts = ["unit-mac-01", "unit-mac-04"]`,
> 告警 check 名 **`ts_gui`**(值只有 0/1 ⇒ `crit=1.5` 意味着永远只到 `warn`,与采集器判定一致)。
> ⚠ `ts_gui_only = 1` **当且仅当** `ts_mode = app`。
> 📌 **全舰队形态普查(2026-12-05 实测)**:`unit-mac-01` = `app`;`unit-mac-02` / `unit-mac-03` / `unit-net-01` = `daemon`。
> ⇒ 同一类风险至少两台(unit-mac-01、unit-mac-04),unit-mac-01 需同样处理(端口用 `41643`,避开 41641/41642)。
> (依据:`probes.d/ts_health.sh`;`config/thresholds.toml`;`tools/collect.py`)

### 3.5 中继兜底核对(derpMap,改完控制台后跑)

直连成立时不需要中继;**一旦打洞失败,业务就落到 DERP 兜底层**(bd-bj 出口实测仅 0.0998 MB/s)。
改完控制台 derpMap 后,核对控制台与仓内期望值是否一致:

```bash
uv run --script tools/derp_map_check.py
# 要字段级差异时:
uv run --script tools/derp_map_check.py --json
```

**判读表**

| 退出码 | 含义 | 下一步 |
|---|---|---|
| `0` | 控制台生效值与仓内期望值一致 | 收工 |
| `1` | 有漂移(会打印 `DRIFT <region> <code> <hostname>` 与字段级差异) | 按差异改控制台;改完重跑 |
| `2` | **读不到**期望值文件/期望值非法/读不到生效值 | 是仓内或环境问题,**不是控制台漂移** —— 别顺着这个方向排查控制台 |

> 📌 **此刻对真机报 `DRIFT 901` 是正常的**:控制台还没改(用户尚未改 derpMap),
> 仓内期望值已先落仓在 `config/derp_map.toml`。
> ⇒ `DRIFT 901` = **预期状态**,不是新故障;别为了消掉它去反复改控制台。
> 期望值真源:`config/derp_map.toml`;工具:`tools/derp_map_check.py`。
> 控制台改法(JSON 原文)见 `docs/RUNBOOK-tailscale-direct-unit-mac-04.md` §4.2;
> 同批要同步的四处清单见 `tools/derp_map_check.py` 的模块 docstring。

---

## 4. 内存与推理上限

> **执行位置**:unit-mac-04 **本机**。

```bash
sysctl vm.swapusage
sysctl -n hw.memsize
cat /Volumes/Model/omlx/conf/models.json | python3 -c "import json,sys;print(json.dumps(json.load(sys.stdin)['autopilot'],ensure_ascii=False,indent=2))"
```

可用杠杆(都在 `autopilot` 下;仓内真源 `hosts/unit-mac-04/omlx/conf/models.json`,机上副本 `/Volumes/Model/omlx/conf/models.json`):

| 杠杆 | 2026-12-05 现场值 | 收紧方向 | 含义 |
|---|---|---|---|
| `resident` | `["coding","reasoning"]`(≈32GB) | 减项 → `["coding"]` | 常驻集,直接吃常驻内存 |
| `idle_ttl_sec` | `900` | 调小 → `300` | 空闲多久后回收 |
| `mem_free_pct_floor` | `15` | 抬高 → `25` | 内存地板(地板以下的空间被压缩态吃掉) |

同步到机器并生效:

```bash
scp -F generated/ssh_config.fleet hosts/unit-mac-04/omlx/conf/models.json \
  unit-mac-04:/Volumes/Model/omlx/conf/models.json
```

> ⚠ `/Volumes/Model` 有 TCC 限制:**必须经 ssh 会话执行**,不能在 launchd 上下文里做。

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `vm.swapusage` 的 `used` 未越 `warn=60` | 内存面达标 | 保持 |
| `used` 越 `warn=60`(阈值组 `[swap_used_pct]`,warn 60 / crit 90) | swap 越过关注线 | 继续减 `resident`,或把 `mem_free_pct_floor` 提到 30 |
| `used` 越 `crit=90` | 已到临界(2026-12-05 就是 `97.2%` ⇒ 距 panic 仅 4 分钟) | 立即减 `resident`;必要时停推理作业 |
| 想知道 `used` 到底是多少 GB | 百分比在"总容量小"的机器上会误导 | 读采集面的 `swap_total_mb` / `swap_free_mb`(探针 `probes.d/host_mem.sh`),用绝对值换算 |
| 压测中 `swap` 一路涨 | 常驻集 + 地板都没压住 | 按上面顺序收紧,重复压测 |

> 📌 **阈值口径**:全仓判定统一为 **`>=`**(采集器 `tools/collect.py` 与面板 `hawkui/thresholds.py` 一致),
> 阈值唯一真源是 `config/thresholds.toml`——现场若发现面板与告警打架,先查这一条。
> (依据:`hawkui/thresholds.py` `OP = ">="`;`tools/collect.py` `breaches()`)

---

## 5. 事后取证与留证

### 5.1 留证纪律

- 每次现场动作都要留「**命令 + 原话输出 + 时间戳**」;本仓惯例见 `docs/PLAN-2026-12-05-unit-site-reliability.md` §9。
- 结论写进 `docs/RUNBOOK-tailscale-direct-unit-mac-04.md` 与本手册,并附时间戳。
- **自己读错字段造成的结论要显式订正并推仓**(先例:授权层 `from=` 误判的两次订正)。
- 现状只以**有时间戳的核验报告**为准。

### 5.2 2026-12-05 处置记录(现场执行后回填本表)

| 时间 | 节 | 命令 | 原话输出 | 结论 |
|---|---|---|---|---|
| | §0 | | | |
| | §1.1 | | | |
| | §1.2 | | | |
| | §1.3 | | | |
| | §1.5 | | | |
| | §2 | | | |
| | §3.4 | | | |
| | §4 | | | |

### 5.3 收口检查(全部做完后逐条对)

| # | 验收项 | 判据 |
|---|---|---|
| 1 | 带外可用 | 中枢 `ssh -o BatchMode=yes 192.168.77.204` 成功且 ≤10s |
| 2 | 授权层健康 | 采集面 `sshkey_perm_bad=0`,面板无 `sshkey_perm` 告警 |
| 3 | 崩溃可发现 | 采集面 `panic_count_24h` 与 `swap_total_mb` / `swap_free_mb` 有值;`panic` 告警符合实际崩溃次数 |
| 4 | tailnet 常驻 | 重启后不登录桌面,≤120s 内 `ts_mode=daemon`、`ts_gui_only=0`、tailnet 非 offline |
| 5 | 内存不复发 | 受控压测期间 `swap_used_pct` 不越 `warn=60` |
| 6 | 中继兜底一致 | `uv run --script tools/derp_map_check.py` 退出码 0(控制台尚未改动时 `DRIFT 901` 属预期) |
