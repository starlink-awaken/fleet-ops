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

> ℹ️ **内层**那跳 ssh(`unit-mac-03` → `192.168.77.204`)**故意不带 `-F`**:
> 仓副本里的 `generated/ssh_config.fleet` 是**相对路径**,在 unit-mac-03 上指向不存在的
> 位置 ⇒ `ssh -F` 指向不存在的文件会直接报错。代价是该机上 `~/.ssh/config` 仍然生效 ——
> 这是有意为之(外层那跳带 `-F`,正是为了屏蔽调用方的 `~/.ssh/config`)。

### 0.3 判读表

| 看到什么 | 结论 | 下一步 |
|---|---|---|
| ping 通 + `tcp22_OPEN` + `Permission denied` | 传输层与 sshd 都活着,**断在授权层** | → §1 |
| ping 通 + `tcp22_OPEN` + `SSH_OK` | SSH 正常,问题不在带外 | → 按现象选 §2/§3 |
| ping 通 + `tcp22_CLOSED` | sshd 没监听(机器活着) | → §1.6(看 sshd 服务状态) |
| `Connection refused` | sshd 没监听(同上,换个说法) | → §1.6 |
| ping 不通 | 网络层 / 机器已死 | 现场确认电源与网线;ping 通再回 §0 |
| `Permission denied` 且**耗时 0.07s** | sshd 秒回 ⇒ 已连上但认证被拒 | → §1(这正是 2026-12-05 的形态) |
| ping 通 + 22 开,但**采集面报整机 `down`** | ⚠ 探针卡住,不是机器死了 | 见 §3.4 末的「整机不可达」说明;**别重启机器** |
| ping 通 + 22 开,但采集面报 `noaccess` | 授权层(与手工 ssh 的结论一致) | → §1 |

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
| `Connection closed by ...` / `Connection reset` | 连接被中断(网络层) | 回 §0 三分诊 |
| 有 `Accepted publickey` | 认证其实是通的,问题在别处 | 回 §0 重新判读 |
| 无相关行 | 不是 sshd 拒绝的原因 | → §1.3 |
| `log show` 报 `Operation not permitted` | 没有 root | 补 `sudo`;拿不到 root 就只能用 §1.2 的只读判据(`stat`/`ls`)先看权限 |
| `log show` 输出为空(时间窗内没记录) | 事件发生在 `--last` 窗口之外 | 把窗口放大(`--last 2h`),或用 `--start` 指定时刻 |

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

# ④ 取【台账里的 ssh_user】——不是当前控制台用户(见下方判读表)
#    §1.2 在 unit-mac-04 本机执行,那台机【通常没有 fleet-ops 仓副本】⇒ 下面这条命令
#    会先报 FileNotFoundError。所以先按"有/无仓副本"二选一:
#
#    (a) 本机有仓副本(路径按实际调整;仓根目录):
#        SSH_USER=$(python3 -c "import tomllib;print([h['ssh_user'] for h in tomllib.load(open('inventory/hosts.toml','rb'))['host'] if h['id']=='unit-mac-04'][0])")
#    (b) 本机【没有】仓副本 —— 直接手写台账值(unit-mac-04 = xiamingxing):
#        SSH_USER=xiamingxing
#
#    ⚠ 绝对不要用 $USER 顶替 $SSH_USER(见判读表第 5 行)
echo "台账 ssh_user = $SSH_USER"          # unit-mac-04 应为 xiamingxing
echo "当前登录用户   = $USER"
[ "$SSH_USER" = "$USER" ] || echo "⚠ 两者不同:chown 目标必须是台账值 $SSH_USER,不是 $USER"

# ⑤ 修复(只改权限与属主,不改密钥内容)
sudo chmod 700 "$HOME/.ssh"
sudo chmod 600 "$HOME/.ssh/authorized_keys"
sudo chown "$SSH_USER" "$HOME/.ssh" "$HOME/.ssh/authorized_keys"
sudo chmod go-w "$HOME"        # 仅当日志指向家目录时才需要这一步
```

**判读表(修完立刻复核)**

| 复核看到 | 结论 | 下一步 |
|---|---|---|
| `~/.ssh` = `drwx------`、属主是台账 `ssh_user` | 目录合规 | 继续看 ③ |
| `authorized_keys` = `-rw-------`、属主是台账 `ssh_user` | 文件合规 | → §1.5 验证 |
| 家目录组/其他**可写**(如 `drwxrwxr-x`、组位 `w`) | sshd 会静默忽略该文件 | 执行 `sudo chmod go-w "$HOME"` 后复核 |
| 属主不是台账 `ssh_user` 也不是 root | sshd 同样会忽略 | 执行 `sudo chown "$SSH_USER" ...` 后复核 |
| **当前登录用户 ≠ 台账 `ssh_user`** | ⚠ **不能用 `$USER` 当 chown 目标** | 目标账号必须取台账值(unit-mac-04 = `xiamingxing`);`$USER` 只是你此刻坐在这台机前用的账号 —— 拿它去 chown 会**修错家目录、把正确属主改坏**,结果 §1.5 仍然 `Permission denied`,形成死循环 |
| 根本拿不到台账 `ssh_user` | 无从判断正确属主 | 用 §1.1 的 sshd 日志原话反推(日志里会写明它拒绝的是哪个路径),或让该账号本人登录后自查;**不要猜** |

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
chown "$SSH_USER" "$HOME/.ssh/authorized_keys"    # ⚠ 同 §1.2:目标取【台账 ssh_user】,不是 $USER
```

> `$SSH_USER` 的取法见 §1.2 第 ④ 步(从 `inventory/hosts.toml` 解析;unit-mac-04 = `xiamingxing`)。
> 没有备份时的兜底:**不要手写公钥**。在客户端上取公钥原文
> (`cat ~/.ssh/id_ed25519.pub`,或 `ssh-keygen -y -f ~/.ssh/id_ed25519`)逐行追加到 `authorized_keys`,
> 追加完再 `chmod 600` + `chown "$SSH_USER"`。
> 认证密钥(authkey)属凭据,**不得写入本仓**(`tests/test_no_secrets.py` 会扫)。

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `ls` 列出了带时间戳的 `.bak-*` | 有回滚点 | 执行恢复命令 → §1.3 复核指纹 |
| `ls` 报 `No such file` | 从来没备份过 | 走上面的客户端取公钥兜底 |
| `cp` 报 `No such file or directory`(中途被删) | 备份文件也消失了 | 走客户端兜底追加 |
| `chown` 报 `illegal user name` | `$SSH_USER` 是空变量(没跑 §1.2 第 ④ 步) | 先取到台账 `ssh_user` 再重跑,**别用 `$USER` 顶替** |
| 恢复后指纹表仍缺一把 | 备份本身就不全 | 走客户端兜底追加 |
| 追加公钥后 `ssh-keygen -lf` 打出的是**不认识的**指纹 | 追加错了公钥 | 用 §1.3 的指纹比对复核,删掉错的行 |

### 1.5 验证(在中枢执行,远程可做)

```bash
ssh -F generated/ssh_config.fleet -o BatchMode=yes unit-mac-03 'ssh -o BatchMode=yes -o ConnectTimeout=6 192.168.77.204 "echo SSH_OK; uptime"'
```

> ℹ️ **内层**那跳 ssh 同样**故意不带 `-F`**(理由同 §0.2): 仓副本里的
> `generated/ssh_config.fleet` 在 unit-mac-03 上是相对路径、指向不存在的文件,
> `ssh -F` 指向不存在的文件会直接报错; 因此该机上的 `~/.ssh/config` 仍然生效。

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `SSH_OK` + `uptime` 输出,整段 ≤10s | 带外通道恢复 | → 等中枢下一轮采集(≤5 分钟)看 `reach` |
| 仍 `Permission denied` | 权限没修对(回 §1.2 复核)或密钥不在位(回 §1.3) | 回到 §1.2 |
| `Host key verification failed` | 主机密钥变了(重装/换机) | 人工确认后 `ssh-keygen -R 192.168.77.204` 再试 |
| `Connection timed out` / `No route to host` | **网络层**断了(不是授权层) | 回 §0 三分诊:ping 通吗?22 开吗? |
| `Connection refused` | sshd 没监听 | → §1.6 |
| `ssh: Could not resolve hostname unit-mac-03` | 中枢别名解析不到 | 确认在中枢上跑、`-F generated/ssh_config.fleet` 路径对;见 §0.2 的执行位置说明 |
| `Permission denied (publickey)` 但**秒回**(real 0.07s) | sshd 已连上、认证被拒 | 这正是 2026-12-05 的形态 → §1.2 |
| 中枢采集恢复后 `reach=ok` | 采集通道恢复 | 查 `sshkey_perm_bad=0` 即本层收口 |
| 中枢采集仍是 `noaccess`,但手工 ssh 已通 | 采集用的账号/路径与手工不同 | 核对 `inventory/hosts.toml` 里 unit-mac-04 的 `ssh_user` 与 §1.2 修的账号**是否同一个** |
| 采集面报整机 `down`,但手工 ping/ssh 都通 | ⚠ **探针卡住**,不是机器死了 | 见 §3.4 末的「整机不可达」说明;**别重启机器** |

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
sudo /usr/sbin/sshd -t                                     # 配置语法自检(必须 root)
sudo launchctl print system/com.openssh.sshd 2>&1 | head -20  # 看系统级 sshd 的加载状态
sudo lsof -nP -iTCP:22 -sTCP:LISTEN                       # 22 到底有没有人在听
sudo /usr/sbin/sshd -D -p 22                               # 前台起一个(排障用,确认能起再 Ctrl-C)
```

> 📌 **别用 `launchctl list | grep sshd` 判断 sshd 是否在跑**:用户域里只有 `com.openssh.ssh-agent`;
> sshd 是**系统域**服务(`system/com.openssh.sshd`),要用 `sudo launchctl print system/com.openssh.sshd` 看。
> 📌 **真实 plist 路径是 `ssh.plist`,不是 `sshd.plist`**(实测 `/System/Library/LaunchDaemons/ssh.plist`,
> Label = `com.openssh.sshd`)。抄错名字会让 bootstrap 必然失败。
> 🔴 **`lsof -sTCP:LISTEN` 必须带 `sudo`**:22 端口的监听 socket 归 launchd/root,
> **非 root 的 `lsof` 在 22 正常服务时仍然返回空**(实测:非 root `lsof -nP -iTCP:22 -sTCP:LISTEN` 为空,
> 但 `nc -z -G 3 127.0.0.1 22` 报 `tcp22_OPEN`)⇒ 不带 `sudo` 会**误判"没人听 22"**。

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `launchctl print` 显示 **`state = not running`** | **这是 macOS 的常态,不是故障** | sshd 是 **inetd 按需拉起**(plist 里有 `inetdCompatibility`):有连接来才起。⇒ **先看 22 有没有人听**(`sudo lsof -nP -iTCP:22 -sTCP:LISTEN`),有人听就**不用管** |
| `state = not running` **且** `sudo lsof` 显示 22 没人听 | 按需拉起没被触发 | 用 `nc -z -G 3 127.0.0.1 22` 探一下;有连接仍不出现 ⇒ `sudo launchctl kickstart -k system/com.openssh.sshd` |
| `state = running` 但 `sudo lsof` 显示 22 不在 | socket 绑定/防火墙问题 | `sudo launchctl print system/com.openssh.sshd \| grep -A5 Sockets` 看监听配置;查防火墙 |
| `launchctl print` 报 `Could not find service` | sshd 服务没加载 | `sudo launchctl bootstrap system /System/Library/LaunchDaemons/ssh.plist` |
| `sshd -t` 报配置错误 | 配置坏了 | 修 `/etc/ssh/sshd_config` 后 `sudo launchctl kickstart -k system/com.openssh.sshd` |
| `sshd -t` 报 `no hostkeys available` | **不是配置错**,是没用 root 跑 | 补 `sudo` 重跑 |
| `sshd -t` / `bootstrap` 报 `Operation not permitted` | 权限不够(没 root) | 补 `sudo` 重跑 |
| `sshd -D` 能起来且 22 开始监听 | 服务本身没问题,只是没加载 | `sudo launchctl kickstart -k system/com.openssh.sshd` |
| `sudo` 报 `a password is required` | 没有免密 sudo | 需人工输入口令;拿不到 root 就先用**不依赖 root 的只读判据**:`nc -z -G 3 127.0.0.1 22` 探 22 通不通、`launchctl print system/com.openssh.sshd` 看服务状态。⚠ **别用非 root 的 `lsof` 判断"没人听 22"** —— 它会返回空而造成误判 |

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
ps -Ao rss,pid,comm | sort -rn | head -15     # ⚠ macOS 的 comm 打印【全路径】,看名字要 sed 去目录
```

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| panic `2026-12-05 14:02:02`,`kern.boottime` = `14:02:16`(±60s) | 已知事件:内存耗尽 ⇒ WindowServer 挂死 ⇒ watchdog 强制 panic | → §4 收紧内存;并按下方原话核对机制 |
| 另有一份 panic,时间 < 15:35 | 15:35 失联 = **第二次崩溃**,坐实 | → §4 全量收紧(减常驻集) |
| 只有一份 panic | 15:35 是网络/服务层问题,不是崩溃 | → §4 只做加地板 + 告警前置 |
| 两条 `ls` 都没有输出、且 `/Library/Logs/DiagnosticReports` 目录不存在 | 这台机没留 panic 报告 | 崩溃证据缺失 ⇒ 结论只能靠 `kern.boottime` + 采集面的 `panic_count_24h` 反推 |
| `kern.boottime` 明显晚于 15:35 | 15:35 之后又重启过 | 与 §5.2 处置记录对齐时间线 |
| panic 报告里出现 `userspace watchdog timeout: no successful checkins from WindowServer (2 induced crashes) in 123 seconds` | 机制确认:WindowServer 无响应被 watchdog 强杀 | 与 §4 的内存结论合并记录 |
| panic 报告里出现 `Compressor Info: 21% of compressed pages limit (OK) and 100% of segments limit (BAD)`;90 swapfiles | 机制确认:压缩态段耗尽 = swap 打满 | → §4 |
| `swap_used_pct`(按 §4 的 awk 算出的百分比)已越 `warn=60` | swap 越过关注线 | → §4 |
| `ps` 前几名里出现 `omlx` / `mlx_lm` 且 RSS 很大 | 推理作业吃掉了常驻内存 | → §4 减 `resident`;必要时先停作业 |
| `/Volumes/Model` 没挂载(`ls /Volumes/` 里没有) | 模型盘缺失,oMLX 起不来 | 先处理挂载;**否则调 `models.json` 无意义** |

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
# ⚠ macOS 的 `ps -Ao comm=` 打印【全路径】(实测 `/opt/homebrew/bin/tailscaled`),
#   所以必须先 sed 去掉目录再精确匹配 —— 与仓内探针 `probes.d/ts_health.sh:40-44` 同口径。
#   不 sed 的后果:恒不命中 ⇒ 形态误判 / 谎报"GUI 版已退出" / 打不出 `MODE=daemon`。
# 四条命令各自【必定打印且只打印一行】,输出形状与下面的判读表一一对应。
# ① 先确认 ps 本身可用(ps 不可用时下面三行会全部落到 "=not-daemon/=absent",那是假读数)
ps -Ao comm= >/dev/null 2>&1 && echo "PS=ok" || echo "PS=unavailable"
# ② 形态判定
ps -Ao comm= | sed 's#.*/##' | grep -qx 'tailscaled' && echo "MODE=daemon" || echo "MODE=not-daemon"
ps -Ao comm= | sed 's#.*/##' | grep -qx 'Tailscale' && echo "APP=present" || echo "APP=absent"
ps -Ao comm= | sed 's#.*/##' | grep -qx 'io.tailscale.ipn.macsys.network-extension' && echo "NETEXT=present" || echo "NETEXT=absent"
```

**判读表**(按上面四行的**实际输出组合**读)

| 实际输出 | 采集面 `ts_mode` | 结论 | 下一步 |
|---|---|---|---|
| `PS=unavailable` | **拿不到值** | `ps` 读不到进程表 ⇒ 下面三行是**假读数**,不能据此判断形态 | 先解决 `ps`(`command -v ps`);或换 `pgrep -x tailscaled` 复核 |
| `PS=ok` + `MODE=daemon`(无论 APP/NETEXT 是什么) | `daemon` | 已是守护进程形态,重启自启 | → §3.4 验证 |
| `PS=ok` + `MODE=not-daemon` + `APP=present` 或 `NETEXT=present` | `app` | 用户态 App 形态,依赖图形登录 | → §3.2 装 open-source tailscaled |
| `PS=ok` + `MODE=not-daemon` + `APP=absent` + `NETEXT=absent` | `none` | Tailscale 没装/没跑 | 先确认是否安装,再 → §3.2 |
| `PS=ok` + `MODE=daemon` + `APP=present`(或 `NETEXT=present`) | 两者并存 | ⚠ **两个实例并存**(抢 utun 与网络扩展) | → §3.2 先停用用户态 App,再装 daemon |

> 📌 **取值只有这三个**:`daemon`(有 `tailscaled` 守护进程)/ `app`(只有用户态 App 或网络扩展)/
> `none`(两者都没有)。**采集面不判定商店包**——App Store 用户态版这种形态只会读成 `app`;
> 要读到 `daemon`,只能装 open-source `tailscaled`(brew/pkgs + root LaunchDaemon)。
> (依据:`probes.d/ts_health.sh` 头注;`docs/RUNBOOK-tailscale-direct-unit-mac-04.md` §4.6)

### 3.2 装 open-source tailscaled(拿 `daemon` 形态的唯一路径)

标准件已在 unit-mac-03 验证过(`/Library/LaunchDaemons/com.tailscale.tailscaled.plist`),
unit-mac-04 **沿用同一形态、只把端口换成自己的 `41641`**。
下面这份 plist 与 unit-mac-03 真机件**逐字同源**,只有 `--port` 不同(41642 → 41641):

```xml
<key>Label</key><string>com.tailscale.tailscaled</string>
<key>EnvironmentVariables</key>
<dict>
  <key>ALL_PROXY</key><string>http://192.168.77.10:17890</string>
  <key>HTTPS_PROXY</key><string>http://192.168.77.10:17890</string>
  <key>HTTP_PROXY</key><string>http://192.168.77.10:17890</string>
  <key>NO_PROXY</key><string>localhost,127.0.0.1,::1,192.168.77.0/24,100.64.0.0/10,.local,.ts.net</string>
  <key>all_proxy</key><string>http://192.168.77.10:17890</string>
  <key>http_proxy</key><string>http://192.168.77.10:17890</string>
  <key>https_proxy</key><string>http://192.168.77.10:17890</string>
  <key>no_proxy</key><string>localhost,127.0.0.1,::1,192.168.77.0/24,100.64.0.0/10,.local,.ts.net</string>
</dict>
<key>ProcessType</key><string>Background</string>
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
<key>StandardOutPath</key><string>/var/log/tailscaled.log</string>
<key>StandardErrorPath</key><string>/var/log/tailscaled.log</string>
```

> 🔴 **为什么必须带 `EnvironmentVariables` 代理块**(这是 O-1,已修):
> 单位站在国内,`tailscaled` 访问**控制面(controlplane.tailscale.com)与 DERP** 的出站
> 要走**实验室控制面代理 `192.168.77.10:17890`**。
> **这不是可选项** —— 仓内已有两个专门干这件事的工具:
> `tools/enable-unit-tailscale-proxy.sh`(Linux 单位节点)与
> `tools/enable-macos-tailscale-proxy.sh`(macOS Homebrew tailscaled LaunchDaemon)。
> ⇒ **少了这块代理环境变量,守护进程可能起得来但连不上控制面/DERP**,
> 表现为 **tailnet 一直 offline** —— 现场很容易误判成"装错了/没装好"而白拆重装。
> 装完若 `tailscale status` 仍 offline,**先看代理环境有没有生效**(见 §3.4 的判读表),别急着重装。
> `NO_PROXY` 里必须放行 `192.168.77.0/24`(单位内网)与 `100.64.0.0/10`(tailnet CGNAT 段),
> 否则同网段互访与 tailnet 内部流量也会被绕去代理。
> (依据:unit-mac-03 真机 plist(2026-12-05 ssh 只读);`tools/enable-macos-tailscale-proxy.sh`)
>
> ⚠ **N-6:手册这份 `NO_PROXY` 与仓内工具里的不一样,跑工具会覆盖它**:
> | 来源 | `NO_PROXY` 值 |
> |---|---|
> | **本手册 / unit-mac-03 真机件** | `localhost,127.0.0.1,::1,192.168.77.0/24,100.64.0.0/10,.local,.ts.net` |
> | `tools/enable-macos-tailscale-proxy.sh` 的 `NO_PROXY_VAL` | `localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,.local,.ts.net,derp.fshwjw.top,derp-bj.fshwjw.top,derp-bj2.fshwjw.top,120.48.23.127,derp-light.fshwjw.top` |
>
> 差异:工具的值**更宽**(多放行 `192.168.0.0/16`、`10.0.0.0/8` 与 4 个 DERP 域名/IP)。
> ⚠ **覆盖后果**:该工具的 `patch_plist()` 是 `env["NO_PROXY"] = no_proxy`(直接赋值,不是合并)
> ⇒ **跑一次工具,手册给的 `NO_PROXY` 就被替换成工具的值**。
> ⇒ **以哪一份为准**:
> - **默认以现场既有配置为准** —— 若 unit-mac-04 上已经有跑过该工具留下的 plist,就别用手册值覆盖它;
> - **要恢复"与 unit-mac-03 真机件逐字同源"** ⇒ 按本手册这段 XML 重写 `EnvironmentVariables`;
> - 两份都合理(工具那份更宽,放行了更多内网与自建 DERP),**关键是不让两份混着来**:
>   改完用 `sudo launchctl print system/com.tailscale.tailscaled | grep -i no_proxy` 确认生效值是哪一份。
> (依据:`tools/enable-macos-tailscale-proxy.sh` 的 `NO_PROXY_VAL` 与 `patch_plist()` 实现)

安装步骤:

```bash
brew install tailscale
ls -l /opt/homebrew/bin/tailscaled /opt/homebrew/bin/tailscale

# 先停用用户态 Tailscale App(否则两个实例抢同一台机器:争 utun 与网络扩展)
#   系统设置 → 通用 → 登录项与扩展 → 退出/卸载 Tailscale
# 确认 GUI 进程消失(⚠ 必须先 sed 去路径,否则恒不命中 → 谎报"已退出" → 带 GUI App 去装 daemon)
ps -Ao comm= | sed 's#.*/##' | grep -qx 'Tailscale' && echo "GUI 版仍在运行(要继续退出它)" || echo "GUI 版已退出"

# 写完整的 LaunchDaemon(可直接复制执行;先把旧件备份走)
sudo cp /Library/LaunchDaemons/com.tailscale.tailscaled.plist /tmp/com.tailscale.tailscaled.plist.bak 2>/dev/null || true
sudo tee /Library/LaunchDaemons/com.tailscale.tailscaled.plist >/dev/null <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.tailscale.tailscaled</string>
  <key>ProcessType</key><string>Background</string>
  <key>ProgramArguments</key>
  <array>
    <string>/opt/homebrew/bin/tailscaled</string>
    <string>--state=/var/lib/tailscale/tailscaled.state</string>
    <string>--socket=/var/run/tailscale.brew.sock</string>
    <string>--port</string>
    <string>41641</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>ALL_PROXY</key><string>http://192.168.77.10:17890</string>
    <key>HTTPS_PROXY</key><string>http://192.168.77.10:17890</string>
    <key>HTTP_PROXY</key><string>http://192.168.77.10:17890</string>
    <key>NO_PROXY</key><string>localhost,127.0.0.1,::1,192.168.77.0/24,100.64.0.0/10,.local,.ts.net</string>
    <key>all_proxy</key><string>http://192.168.77.10:17890</string>
    <key>http_proxy</key><string>http://192.168.77.10:17890</string>
    <key>https_proxy</key><string>http://192.168.77.10:17890</string>
    <key>no_proxy</key><string>localhost,127.0.0.1,::1,192.168.77.0/24,100.64.0.0/10,.local,.ts.net</string>
  </dict>
  <key>KeepAlive</key><true/>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>/var/log/tailscaled.log</string>
  <key>StandardErrorPath</key><string>/var/log/tailscaled.log</string>
</dict>
</plist>
PLIST
sudo chown root:wheel /Library/LaunchDaemons/com.tailscale.tailscaled.plist
sudo chmod 644 /Library/LaunchDaemons/com.tailscale.tailscaled.plist
sudo plutil -lint /Library/LaunchDaemons/com.tailscale.tailscaled.plist

# 加载并拉起(统一用 bootstrap;不要混用 load —— 两者的失败串不同,见判读表)
sudo launchctl bootstrap system /Library/LaunchDaemons/com.tailscale.tailscaled.plist
# 已加载过(再 bootstrap 会失败)时用 kickstart 重启:
sudo launchctl kickstart -k system/com.tailscale.tailscaled

# ① 代理【配置】自检 —— 不依赖单位网,任何地方都能跑(判"配置写没写对")
#    这条只读守护进程【实际继承到】的代理环境变量,与网络通不通无关。
sudo launchctl print system/com.tailscale.tailscaled 2>&1 | grep -iE 'ALL_PROXY|HTTP_PROXY|HTTPS_PROXY|NO_PROXY'

# ② 代理【连通】自检 —— ⚠ 只能在【单位网内】执行!
#    在 unit-mac-04 本机跑,或经 unit-mac-04-lan 从能到它的机器跑。
#    从家网跑必然超时/000 —— 那是【预期】,不能据此判断代理状态(见下面的提示)。
#    ⚠ 这条**故意不带** --noproxy '*': 此处 -x 就是【要测的那个代理】,
#      而 --noproxy 会把目标排除在代理之外(curl 里 -x 优先于环境变量,
#      --noproxy 只作用于"不走代理"的那部分目标)⇒ 加了 --noproxy 就测不到代理了。
curl -sS -o /dev/null -w 'proxy_http=%{http_code}\n' --max-time 5 \
  -x http://192.168.77.10:17890 https://controlplane.tailscale.com/

# 日志轮转规则自检(只读;unit-mac-03 的标准件)
ls -l /etc/newsyslog.d/tailscaled.conf 2>&1
cat /etc/newsyslog.d/tailscaled.conf 2>&1
ls -l /var/log/tailscaled.log* 2>&1 | head -8
```

> 🔴 **代理【连通】自检(上面 ②)只能在单位网内跑**:
> `192.168.77.10:17890` 是**单位实验室网段内**的地址。
> **从家网执行必然超时**(`curl: (28) Connection timed out` / `proxy_http=000`)——
> 那是**预期结果**,**不代表代理坏了**。
> ⇒ **若你此刻不在单位网,这一步的结论是「未知」,不是「不可达」**;
> 先用上面 ① 的配置自检(任何地方都能跑)确认代理键写对了没有,
> 连通性留到**有人在单位网内**时再验。**不要因为家网超时就去乱改代理配置。**

> 📌 **端口纪律**:unit-mac-04 用 `41641`(保持它自己的原端口),
> unit-mac-03 用 `41642`;unit-mac-01 若也常驻化则用 `41643`。
> 三台不要混 —— 混了会让 tailnet 里出现重复端点与错误的打洞目标。
> 📌 **`StandardOutPath` / `StandardErrorPath` 不能省**:缺了它们,tailscaled 的日志被丢进 `/dev/null`,
> 而 §3.4 的排障要看日志 ⇒ 没有这两个键就没有日志可看。
> 同族参照:unit-mac-03 的 `/Library/LaunchDaemons/com.tailscale.tailscaled.plist` 也有这两项
> (本机实测 `/Library/LaunchDaemons/com.tailscale.brew.plist` 指向 `/var/log/tailscaled-brew.log`)。
> 📌 **日志文件会持续增长 —— 装完请确认轮转规则覆盖它**:
> unit-mac-03 上 `/var/log/tailscaled.log` 由 **newsyslog** 规则管着
> (`/etc/newsyslog.d/tailscaled.conf`:`/var/log/tailscaled.log root:wheel 644 3 1024 * J`
> —— 保留 3 份、1024KB 阈值、`J` = bzip2 压缩),
> 实测轮转件齐备:`tailscaled.log` + `.0.bz2 … .3.bz2`。
> ⇒ **unit-mac-04 装完要确认同一个规则存在**(见下面的只读自检);
> 没有轮转规则的话,日志会一路涨大(本机未轮转的同族件已实测涨到 **672MB**)。
> 📌 **在单位网内确认代理仍不可达时怎么办**(不要自己另编地址):
> ① **先分清「配置对不对」与「此刻通不通」**:
>    - **配置**:用上面 ① 的 `launchctl print` 看守护进程**实际继承到**的 8 个代理键
>      (`ALL_PROXY`/`HTTPS_PROXY`/`HTTP_PROXY` + 3 个小写 + `NO_PROXY`/`no_proxy`)。
>      键**缺失或值写错** ⇒ 改 plist 的 `EnvironmentVariables` 块 → `bootout` + `bootstrap` 重载;
>    - **连通**:只能用单位网内的 `curl -x`;**不在单位网时这一项结论是「未知」**。
> ② **本机能做的只读动作**(不需要仓副本):
>    ```bash
>    nc -z -G 3 192.168.77.10 17890 && echo "proxy_port_OPEN" || echo "proxy_port_CLOSED"
>    ping -c 2 -W 1000 192.168.77.10 | tail -2
>    ```
>    端口通但 `curl -x` 不出 HTTP 码 ⇒ 代理进程本身有问题(实验室侧);
>    端口都不通 ⇒ 路由/网段不通(实验室侧)。
> ③ **代理地址 `http://192.168.77.10:17890` 是实验室控制面代理的既有地址**
>    (exec-host-01)。**不要临时另编一个地址** —— 换一个不受控的代理等于给 tailnet
>    开了条来路不明的出口。
> ④ **若要跑仓内的 macOS 注入工具** `tools/enable-macos-tailscale-proxy.sh`:
>    它**需要仓副本 + sudo**,而 **unit-mac-04 本机通常没有仓副本** ⇒
>    **别指望在那台机上直接跑仓内脚本**;要么把仓副本带过去,要么按上面 ①/② 手工核对。
>    ⚠ 另注:`tools/enable-unit-tailscale-proxy.sh` 是 **Linux systemd drop-in** 的工具,
>    **对 macOS 不适用**,别照抄。
> ⑤ 若代理本身坏了,那是**实验室侧**的问题,走单位站既有的人工授权流程,不在本手册里自行处置。

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `brew install` 后两个二进制都在 | open-source tailscaled 就位 | 停用用户态 App → 装 LaunchDaemon |
| `ps -Ao comm= \| sed 's#.*/##' \| grep -qx 'Tailscale'` 仍出得来 | 用户态 App 还在跑 | 从「登录项与扩展」里退出它,再复核(别装 daemon) |
| `plutil -lint` 报 `OK` | plist 语法正确 | 继续 bootstrap |
| `plutil -lint` 报语法错误 | plist 写坏了 | 改 plist 后重跑 lint(**别**盲目重试 bootstrap) |
| bootstrap 报 **`Bootstrap failed: 5`** | errno 5 最常见成因是**已经加载过**(不是 plist 写错) | 查 `sudo launchctl print system/com.tailscale.tailscaled`:已存在 ⇒ `sudo launchctl kickstart -k system/com.tailscale.tailscaled` 重启即可 |
| bootstrap 报 `Bootstrap failed: 5` 且 `print` 显示 `Could not find service` | plist 路径/权限/键名不对 | `sudo plutil -lint` + `sudo ls -l` 复核 plist;**修好再 bootstrap 一次** |
| bootstrap 报 `Bootstrap failed: 5` 且 print 显示服务已在但状态异常 | 残留的半加载状态 | `sudo launchctl bootout system/com.tailscale.tailscaled` 后再 `bootstrap` |
| `sudo launchctl print system/com.tailscale.tailscaled` 有 `state = running` | 守护进程已起 | → §3.3 首次授权 |
| `sudo launchctl print` 报 `Could not find service` | 服务没加载 | 回到上面的 bootstrap 分支 |
| `launchctl print` 里**看不到** `ALL_PROXY` / `HTTP_PROXY` / `HTTPS_PROXY` | ⚠ **代理环境没进到守护进程** | 回去把 §3.2 plist 的 `EnvironmentVariables` 块补上 → `bootout` + `bootstrap` 重载 |
| `launchctl print` 里那 8 个代理键**都在**且值正确 | ✅ **代理配置是对的**(与网络通不通无关) | 配置这层收口;**连通性**看下一行(且必须人在单位网内) |
| 在**单位网内**执行 `curl -x ...` 打出 `proxy_http=2xx/3xx` | 代理通 | 继续 §3.3 授权 |
| 在**单位网内**执行 `curl -x ...` 仍打出 `proxy_http=000` / 超时 | **代理确实不可达**(前提成立) | 走上面提示块的 ②(本机只读:端口/ping)确认是代理进程问题还是路由问题 |
| **在单位网外**(家网)执行 `curl -x ...` 打出 `000` / 超时 | ⚠ **结论未知,不是"不可达"** | `192.168.77.10` 是单位网内地址,家网跑必然超时 ⇒ **不要据此改代理配置**;留待有人在单位网内时再验 |
| `/etc/newsyslog.d/tailscaled.conf` 不存在 | **日志没有轮转规则** | 按 unit-mac-03 的标准件补一份(见上面的 `cat` 输出格式)⇒ 否则日志会一路涨大 |
| `ls /var/log/tailscaled.log*` 只有 `.log`、没有 `.0.bz2` | 轮转规则没生效或还没到阈值 | 查 newsyslog 规则与 `1024` 阈值;别等它涨到几百 MB |

### 3.3 首次接入(需要人在场,一次性)

> ⚠ **先确认守护是否已经在跑,再决定要不要前台起**:
> §3.2 的 `bootstrap` 带着 `RunAtLoad=true`,**已经把守护拉起来了**。
> 此时再前台起一个 `tailscaled` 会撞端口(见判读表「address already in use」),
> 而错误文本建议的 `launchctl stop` 会**把刚装好的守护停掉** ⇒ 越修越坏。
> ⇒ **默认路径:不前台起,直接用 §3.2 拉起的守护做 `tailscale up`。**

```bash
# ① 先查守护状态(只读)
/bin/ps -Ao comm= | /usr/bin/sed 's#.*/##' | /usr/bin/grep -qx 'tailscaled' && echo "daemon RUNNING" || echo "daemon NOT running"
sudo launchctl print system/com.tailscale.tailscaled 2>&1 | grep -E "state = |pid = " | head -3
ls -l /var/run/tailscale*.sock 2>&1

# ② 守护已在跑 ⇒ 直接授权(不要前台再起一个)
/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock up --hostname unit-mac-04

# ③ 只有在守护【确实没在跑】时,才前台起一个(排障/首次安装场景)
sudo /opt/homebrew/bin/tailscaled --state=/var/lib/tailscale/tailscaled.state --socket=/var/run/tailscale.brew.sock --port 41641
#   前台起时它是【前台进程】:授权做完后用 Ctrl-C 结束它,再走 §3.2 的 bootstrap 让它常驻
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
| ① 打出 `daemon RUNNING` | 守护已在跑(§3.2 的 RunAtLoad 拉起的) | **直接走 ② 授权**;**不要**前台再起一个 |
| ① 打出 `daemon NOT running` 且 `launchctl print` 显示 `state = running` | `ps` 读到了但名字不匹配 | 用 `sudo launchctl print` 的 `pid =` 行为准;再走 ② |
| ① 打出 `daemon NOT running` 且 print 报 `Could not find service` | 守护没加载 | 回 §3.2 的 bootstrap 分支,加载成功后再来本节 |
| 前台起 `tailscaled` 报 **`address already in use; tailscaled already running under launchd`** | **守护已经在跑**(撞的是二进制内置端口) | **正常,不要 `launchctl stop`** —— 错误文本建议的 stop 会把刚装好的守护停掉;改走 ② |
| 前台起 `tailscaled` 报 `failed to create TUN device as non-root user` | 没 root 权限 | 补 `sudo` 重跑 |
| 前台起 `tailscaled` 报 `failed to open .../tailscaled.state` | state 路径不存在/权限不足 | `sudo ls -l /var/lib/tailscale/` 复核;目录用 `sudo mkdir -p` 建好 |
| `up` 打印授权 URL,浏览器点完即成功 | 节点已入 tailnet | → §3.4 验证 |
| `up` 报 `authkey` 相关错误 | 授权方式不对 | 按控制台给的 authkey 重来(**不要写进仓**) |
| `up` 报 `failed to connect to local tailscaled` | CLI 连不上守护(路径/权限/守护没跑) | 核对 `--socket` 路径与守护的 socket 一致;用 `ls -l /var/run/tailscale*.sock` 看真实路径 |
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
ps -Ao comm= >/dev/null 2>&1 && echo "PS=ok" || echo "PS=unavailable"
ps -Ao comm= | sed 's#.*/##' | grep -qx 'tailscaled' && echo "MODE=daemon" || echo "MODE=not-daemon"
sudo lsof -nP -iUDP:41641        # ⚠ 必须带 sudo(见下方提示);本地 UDP 监听端口应仍是 41641
```

> 📌 **端口查占用用 `lsof`,不要只靠 `netstat -an | grep`**:
> macOS 上 `netstat -an` 的输出里可能**没有 UDP 段**(实测如此),grep 会静默返回空
> ⇒ 看起来"端口没人占",其实是"没查到"。`sudo lsof -nP -iUDP:41641` 才是可靠口径
> (有输出 = 有人在听;无输出 = 没人听)。
> 🔴 **`lsof` 必须带 `sudo`**:`tailscaled` 是 **root 守护**,它的 UDP 监听 socket 归 root;
> **非 root 的 `lsof` 在端口正常监听时仍然返回空**
> (实测:unit-mac-03 上 `tailscaled` 属主是 `root`、`netstat` 显示 `*.41642`,
> 但非 root 的 `lsof -nP -iUDP:41642` 为空)⇒ 不带 `sudo` 会**误判"端口没人占"**。
> (依据:2026-12-05 本机与 unit-mac-03 实测)

**判读表**(按上面三行的**实际输出**读)

| 看到 | 结论 | 下一步 |
|---|---|---|
| `tailscale ping` 出 `direct` 或 `relay`,且**不是** offline | tailnet 在线 | 看下面的 `MODE` |
| `PS=unavailable` | `ps` 读不到进程表 ⇒ 下面两行是**假读数** | 先解决 `ps`;别据此判断形态 |
| `MODE=not-daemon` | ⚠ **守护进程没在跑**(本该常驻却没起) | 回 §3.2 查 `launchctl print` 的状态与日志;这正是"重启后没自启"的复发形态 |
| `MODE=daemon` + `tailscale status` 显示 **offline** | 守护在,但节点没连上 tailnet | **先看代理环境有没有生效**(见下一行),再查日志 |
| `launchctl print` 里**看不到** `ALL_PROXY` / `HTTP_PROXY` / `HTTPS_PROXY` | ⚠ **代理环境没进到守护进程** | 回 §3.2 补 `EnvironmentVariables` 块 → `bootout` + `bootstrap` 重载 ⇒ 别急着重装 |
| `launchctl print` 里那 8 个代理键**都在**且值正确 | ✅ **代理配置是对的** | 配置这层收口;**连通性**看下一行(且必须人在单位网内) |
| 在**单位网内**执行 `curl -x http://192.168.77.10:17890 https://controlplane.tailscale.com/` 打出 `000`/超时 | **代理确实不可达**(前提成立) | 走 §3.2 提示块 ② 的本机只读动作(端口/ping);**不要自己另编地址** |
| **在单位网外**(家网)执行同一条 `curl -x` 打出 `000`/超时 | ⚠ **结论未知,不是"不可达"** | `192.168.77.10` 是单位网内地址,家网跑必然超时 ⇒ **不要据此改代理配置**;留待有人在单位网内时再验 |
| `MODE=daemon` + tailnet 在线 + 采集面 `ts_gui_only=0` | **达成目标**:重启后不依赖图形登录也会起 | 记录结论并留证(§5) |
| 采集面 `ts_mode=app`(面板/采集面口径,不是本机命令输出) | 还在用户态 App 形态(用户态 App 未真正退出,或装错了东西) | 回 §3.2 |
| `sudo lsof -nP -iUDP:41641` 显示 41641 被**别的**进程占着 | 端口冲突(常见:用户态 App 还在) | 先停用户态 App,再起 daemon |
| `sudo lsof` 显示 41641 由 `tailscaled` 占着 | 端口正确 | 端口无冲突 |
| 端口变成 41642 等 | 端口被改过 | 改回 `--port 41641`(unit-mac-03 用 41642,不要混) |
| `/var/log/tailscaled.log` 不存在 | plist 缺 `StandardOutPath`/`StandardErrorPath`,或还没跑过 | 回 §3.2 把这两个键补上再重载 |
| `/var/log/tailscaled.log` 涨到几百 MB、且没有 `.0.bz2` 等轮转件 | **日志没被轮转** | 补 newsyslog 规则(见 §3.2 的轮转自检) |

> ⚠ **采集面「整机不可达」不一定是机器死了 —— 也可能是探针卡住**:
> 采集器把 `probes.d/*.sh` 全部片段拼成**一段远端 sh** 一起跑(`tools/collect.py` `_load_extra_probes()`),
> 其中 `ts_health.sh` 里的 `ps` 是**唯一没有上界的本地片段**。它一旦卡住,
> **整段远端 sh 都不返回** ⇒ 采集面把**整机**判成 `down` 并告警,
> 而**不是**只丢 `ts_running` / `ts_mode` / `ts_gui_only` 这三个键。
> ⇒ 现场看到「整机不可达」时,先用 §0 的三分诊确认机器是否真的活着;
> 机器活着但采集说 down ⇒ **先怀疑探针卡住**,别急着重启机器。
> (依据:`tools/collect.py` `_load_extra_probes()`;`probes.d/ts_health.sh`;`probes.d/_template.sh`)

> 📌 **仓内自带的形态守卫(A3)**:探针 `probes.d/ts_health.sh` 产出 `ts_running` / `ts_mode` / `ts_gui_only`;
> 阈值组 `[ts_gui_only]`(warn 0.5 / crit 1.5),`alert_hosts = ["studio-01", "unit-mac-04"]`,
> 告警 check 名 **`ts_gui`**(值只有 0/1 ⇒ `crit=1.5` 意味着永远只到 `warn`,与采集器判定一致)。
> ⚠ **`alert_hosts` 一律填 host id(`inventory/hosts.toml` 的 `id` 字段),不是 `access_name`** ——
> unit-mac-01 这台机的 id 是 `studio-01`;填错 ⇒ 这台机永远不告警
> (采集器 `tools/collect.py` 的 `breaches()` 传的是 host id;守卫见 `tests/test_thresholds_alert_hosts.py`)。
> ⚠ `ts_gui_only = 1` **当且仅当** `ts_mode = app`。
> 📌 **全舰队形态普查(2026-12-05 实测)**:`unit-mac-01` = `app`;`unit-mac-02` / `unit-mac-03` / `unit-net-01` = `daemon`。
> ⇒ 同一类风险至少两台(unit-mac-01、unit-mac-04),unit-mac-01 需同样处理(端口用 `41643`,避开 41641/41642)。
> (本段口语里的 `unit-mac-01` / `unit-mac-04` 是机器的 **access_name / 物理标签**;台账 host id 分别是
> `studio-01` / `unit-mac-04` —— 填进 `alert_hosts` 的必须是后者, 见上面那条提醒。)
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
| 报 `No such file or directory`(找不到脚本) | **不在仓库根目录** | `cd` 到 fleet-ops 仓根再跑(`uv run --script` 相对路径) |
| 报 `tailscale debug derp-map` 失败 / 找不到 tailscale CLI | 本机没有 tailscale CLI | 换一台装了 CLI 的机器跑;或把工具指向它:`--tailscale /path/to/tailscale` |
| 报 `期望值文件里没有 [[region]] 条目` | `config/derp_map.toml` 被清空/损坏 | 属仓内问题(退出码 2),找 A4 的产物恢复 |

> 📌 **此刻对真机报 `DRIFT 901` 是正常的**:控制台还没改(用户尚未改 derpMap),
> 仓内期望值已先落仓在 `config/derp_map.toml`。
> ⇒ `DRIFT 901` = **预期状态**,不是新故障;别为了消掉它去反复改控制台。
> 期望值真源:`config/derp_map.toml`;工具:`tools/derp_map_check.py`。
> 控制台改法(JSON 原文)见 `docs/RUNBOOK-tailscale-direct-unit-mac-04.md` §4.2;
> 同批要同步的四处清单见 `tools/derp_map_check.py` 的模块 docstring。

---

## 4. 内存与推理上限

> **执行位置**:
> - **读现状**(swap / oMLX 配置):在 unit-mac-04 **本机**执行。
> - **改配置并同步**:**二选一** ——
>   ① **在 unit-mac-04 本机**直接改 `/Volumes/Model/omlx/conf/models.json`(最省事,不用传文件);
>   ② 在**能连到它的机器**上改仓内副本再传过去(**必须在仓库根目录执行**)。
>   ⚠ **不要用 `unit-mac-04` 这个别名传**:它解析到 **tailnet IP `100.73.85.45`**(已掉线)⇒ 必失败。
>   要用 **LAN 别名 `unit-mac-04-lan`**(解析到 `192.168.77.204`,实测见 `generated/ssh_config.fleet`)。

```bash
# ① 读现状(本机执行)
sysctl vm.swapusage
sysctl -n hw.memsize
cat /Volumes/Model/omlx/conf/models.json | python3 -c "import json,sys;print(json.dumps(json.load(sys.stdin)['autopilot'],ensure_ascii=False,indent=2))"

# ② 算 swap 占用【百分比】(阈值 warn=60 / crit=90 比的是百分比,不是 MB)
sysctl vm.swapusage | awk -F'[= ]+' '{
  for (i=1;i<=NF;i++){ if ($i=="total") t=$(i+1); if ($i=="used") u=$(i+1) }
  gsub(/M/,"",t); gsub(/M/,"",u);
  if (t+0 > 0) { printf "swap_used_pct=%.1f%% (used=%.2fMB total=%.2fMB)\n", u*100/t, u, t }
  else { print "swap 未启用(total=0)⇒ 百分比无定义,不要拿它比阈值" }
}'
```

可用杠杆(都在 `autopilot` 下;仓内真源 `hosts/unit-mac-04/omlx/conf/models.json`,机上副本 `/Volumes/Model/omlx/conf/models.json`):

| 杠杆 | 2026-12-05 现场值 | 收紧方向 | 含义 |
|---|---|---|---|
| `resident` | `["coding","reasoning"]`(≈32GB) | 减项 → `["coding"]` | 常驻集,直接吃常驻内存 |
| `idle_ttl_sec` | `900` | 调小 → `300` | 空闲多久后回收 |
| `mem_free_pct_floor` | `15` | 抬高 → `25` | 内存地板(地板以下的空间被压缩态吃掉) |

同步到机器并生效(**路径 ②:在仓库根目录执行;用 LAN 别名**):

```bash
scp -F generated/ssh_config.fleet hosts/unit-mac-04/omlx/conf/models.json \
  unit-mac-04-lan:/Volumes/Model/omlx/conf/models.json
```

> ⚠ `/Volumes/Model` 有 TCC 限制:**必须经 ssh 会话执行**,不能在 launchd 上下文里做。
> ⚠ **`unit-mac-04-lan` 只在单位局域网内可达**;从家网等别的网段连过去要改用单位侧的跳板/中枢。

**判读表**

| 看到 | 结论 | 下一步 |
|---|---|---|
| `swap_used_pct` **< 60** | 未越 `[swap_used_pct]` 的 `warn=60` | 内存面达标,保持 |
| `swap_used_pct` **>= 60** | 越过关注线 | 继续减 `resident`,或把 `mem_free_pct_floor` 提到 30 |
| `swap_used_pct` **>= 90** | 越过 `crit=90`(2026-12-05 就是 `97.2%` ⇒ 距 panic 仅 4 分钟) | 立即减 `resident`;必要时停推理作业 |
| awk 打出 `swap 未启用(total=0)` | 这台机没开 swap | 百分比无定义,**不要拿它比阈值**;此时改看 `mem_used_pct`(`[mem_used_pct]` warn 90 / crit 97) |
| 只看了 `used` 的 **MB 绝对值**就想比 60/90 | ⚠ **口径错误** | 阈值比的是**百分比**;2GB swap 的机器用到 25% 就会被误读成"越 warn 线"⇒ 误减 resident、误停作业。**必须先算百分比** |
| 想知道 swap 的绝对容量 | 百分比在"总容量小"的机器上会误导 | 读采集面的 `swap_total_mb` / `swap_free_mb`(探针 `probes.d/host_mem.sh`),用绝对值换算 |
| `scp` 报 `Connection timed out` / `No route to host` | 用的是 `unit-mac-04`(tailnet IP,已掉线) | 改用 **`unit-mac-04-lan`**;仍不通说明你不在单位局域网内 → 改走路径 ①(在机器上直接改) |
| `scp` 报 `No such file or directory`(目标侧) | `/Volumes/Model` 没挂载 | `ls /Volumes/` 确认卷在不在;没挂载就先处理挂载,别改配置 |
| `scp` 报 `Permission denied` | 目标路径写权限不足 | 确认是用能写该卷的账号;`/Volumes/Model` 下的文件需要该卷的属主权限 |
| 压测中 swap 一路涨 | 常驻集 + 地板都没压住 | 按上面顺序收紧,重复压测 |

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

---

## 6. 仓内测试基线(2026-12-05)

`origin/main`(`6a36c40`)上 `make test` = **514 条 / 5 红灯**(2026-12-05 实跑)。
**同一份基线在 macOS 与 Linux/CI 上表现不同,归因必须分平台写** —— 照单平台的归因去改,
在 CI 那台红灯的机器上不会有任何变化。

| 红灯 | 平台 | 归属 | 处理 |
|---|---|---|---|
| `tests/test_derp_tls_check.py` × 4 **ERROR**(根因:测试的 fake 探针签名接不住工具新增的 `cert_sha256` 关键字) | **macOS 基线** | 本仓 | 本任务已修 |
| `tests/test_derp_tls_check.py` × 4 **FAIL**(根因:容器/CI 无 tailscale ⇒ 读不到本机 derp-map ⇒ 端点集合为空、拨测压根没被调用 ⇒ `TypeError` 被掩盖;失败表现为 `ok_count` 0 != 2) | **Linux/CI 基线** | 本仓 | 本任务已修 |
| `tests/test_inventory.py::EndpointLedger::test_pilot_endpoints_use_registered_bindings_and_health` × 1 FAIL | macOS 与 Linux/CI 相同 | **peer 在制品**(peer 正在改 `inventory/hosts.toml` 与 `tests/test_inventory.py`) | 不在本方案范围内,由 peer 分支收敛 |
| 其它红灯 | — | — | 除 peer 那条 FAIL 外,仓内测试在 macOS 与 Linux 容器上均无其它红灯(容器口径注见 §6.3) |

### 6.1 本任务的修复是两层,缺一不可

1. **签名对齐**:4 处 fake 接住 `cert_sha256` 关键字 —— 只修这层,macOS 那 4 条 ERROR 消失,
   但 Linux/CI 上仍是 4 条 FAIL(端点集合仍为空,拨测没被调用)。
2. **改成 hermetic**:注入 `map_reader` / `map_alert_host` —— 只做这层,CI 上仍然 4 条 FAIL。

两层都做之后:`make test` = **556 条** / **1 红灯**(A7 交付时是 517 条,最终评审后的两轮
fix wave 又补了 39 条用例),即上表第 3 行那 1 处 FAIL(归属 peer)。

### 6.2 为什么基线在两个平台上表现不同

`tools/derp_tls_check.py` 的 `run()` 除了探针,还要读**本机生效的 DERP 地图**(`map_reader` 默认 `read_effective_map`
⇒ 调本机 `tailscale debug derp-map`),并据此产生 `derp-map` 告警。原测试没注入地图,结果**随机器变**:

| 机器 | `map_status` | 基线(6a36c40)表现 | 只修签名后的表现 |
|---|---|---|---|
| 装了 tailscale 的 macOS 开发机 | `OK` | **4 ERROR**(fake 签名接不住 `cert_sha256`) | 3 FAIL(多出一条 `derp-map` 恢复) |
| 没装 tailscale 的 Linux/CI 容器 | `UNAVAILABLE` | **4 FAIL**(端点集合为空 ⇒ 拨测没被调用 ⇒ `TypeError` 被掩盖) | 4 FAIL(同上) |

⇒ 测试改为注入仓内夹具地图(`EFFECTIVE_MAP`)与固定告警主机(`MAP_HOST`),用工具本来就提供的
`map_reader` / `map_alert_host` 两个注入点;断言改为**精确钉住**多出来的那条 `derp-map` 动作
(集合相等 / 调用次数相等,不是放宽成 `assertIn`)。
`tests/test_derp_tls_check.py` 在 macOS 与 `python:3.12-slim` 容器内均为 **7/7 OK**。

### 6.3 容器口径注(不是仓内红灯)

在 worktree 里跑全量套件时,`tests/test_no_secrets.py::test_no_secret_patterns` 可能报 ERROR ——
它内部要 `git ls-files`,而 worktree 的 `.git` 是指向主仓 `worktrees/` 的**文件**,
只挂载 worktree 子树时解析不到 gitdir(`fatal: not a git repository`);
`python:3.12-slim` 镜像本身也没有 `git` 二进制。
把主仓 `.git` 一起挂进容器后该 ERROR 消失 ⇒ **这不是仓内红灯**,不要按红灯追。
