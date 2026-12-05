#!/bin/sh
# SSH 授权层健康(只读)。
#
# 2026-12-05 unit-mac-04 的带外与采集通道就是这样断的: 两把公钥都在
# ~/.ssh/authorized_keys 里、也没有 from= 限制, sshd 依然只回一句
# "Permission denied" —— 因为 sshd 会**静默忽略**权限/属主不合规的
# authorized_keys(StrictModes 默认开), 现场没有任何线索指向是哪个路径坏了。
# ⇒ 把家目录 / ~/.ssh / authorized_keys 的权限与属主变成可采集指标, 在它坏掉之前就看见。
#
# 判定口径与 sshd StrictModes 对齐:
#   · 检查**三处**: $HOME、$HOME/.ssh、$HOME/.ssh/authorized_keys
#     (OpenSSH 的 safe_path() 从**规范化**路径**逐级向上**检查到**家目录**(passwd 的
#      pw_dir)才停, 所以家目录本身被组/其他写开 ⇒ authorized_keys 一样被静默忽略;
#      macOS 外接 FAT/NTFS 卷常见 0777, 这正是最容易漏判的一处);
#   · 三处都不能被组/其他**可写**(组位或他位落在 2/3/6/7 即判不合规);
#   · 属主按 **uid** 比(不按名字: 没有 passwd 条目时名字会变成 UNKNOWN ⇒ 误判):
#     属主 uid 必须等于登录用户 uid 或 0(root);
#   · 文件必须存在(不存在 ⇒ 整段不输出, 不冒充"合规");
#   · 读不到权限/属主 ⇒ 该项不输出, 且不输出 sshkey_perm_bad
#     (不把"没读到"谎报成"不合规")。
#   · **软链口径: 三处统一跟随软链**(2026-12-05 最终评审 A2-5;
#     2026-12-05 scoped re-review M-2 按 OpenSSH 源码订正了目录链那一层):
#     - 目录链($HOME / $HOME/.ssh): 用 stat **-L**(跟随软链) ——
#       OpenSSH 的 safe_path()(misc.c)先 realpath() 把路径**规范化**(解掉软链),
#       再对**规范化后**的每一级分量做 stat() ⇒ 被检查的是**软链目标**的目录链,
#       不是软链自身。⇒ 探针若不跟随, 量的是软链自身(macOS 恒为 lrwxr-xr-x ⇒
#       判"合规"), 而 sshd 量的是目标(目标组可写 ⇒ sshd 拒) ⇒ **探针漏报**。
#     - authorized_keys 文件: 同样跟随软链 ——
#       sshd 是 open() 之后对 fd 做 fstat()(safe_path_fd()), 被检查的是软链
#       **指向的那个文件**。
#     ⇒ 三处统一 `stat -L`(macOS `stat -L -f '%Lp'`;Linux `stat -L -c '%a'`)。
#   · ⚠ **覆盖面差距(已知, 探针窄于 sshd —— 别当两者完全等价)**:
#     OpenSSH 从文件所在目录**逐级向上**检查到 $HOME(或 /)的**每一级**分量,
#     探针只查 $HOME 与 $HOME/.ssh **两级** ⇒ 例如 /Users 组可写、authorized_keys
#     落在 $HOME 之外的目录这类问题, 探针看不到(判不出来, 不是判成合规)。
#
# ⚠ 本片段按字母序拼进同一段远端 sh —— 绝不能用退出语句(会把后面所有片段吞掉)。
#
# 输出: sshkey_perm_bad(0=合规 1=不合规) / sshkey_mode / sshdir_mode / sshhome_mode
#   (三个 mode 都是**软链目标**的权限位)
case "$(uname -s)" in
  Linux|Darwin)
    HDIR="$HOME"
    DIR="$HOME/.ssh"
    AK="$HOME/.ssh/authorized_keys"
    if [ -n "$HOME" ] && [ -d "$HDIR" ] && [ -d "$DIR" ] && [ -f "$AK" ]; then
      if [ "$(uname -s)" = Darwin ]; then
        # ⚠ 三处统一跟随软链(-L 必须放在 -f **前面**: BSD stat 的 -f 会把紧跟的
        #   参数当成格式串, `stat -f -L '%Lp'` 会把 "-L" 当格式 ⇒ 报 "No such file")。
        hmode=$(stat -L -f '%Lp' "$HDIR" 2>/dev/null)
        huid=$(stat -L -f '%u' "$HDIR" 2>/dev/null)
        dmode=$(stat -L -f '%Lp' "$DIR" 2>/dev/null)
        duid=$(stat -L -f '%u' "$DIR" 2>/dev/null)
        fmode=$(stat -L -f '%Lp' "$AK" 2>/dev/null)
        fuid=$(stat -L -f '%u' "$AK" 2>/dev/null)
      else
        hmode=$(stat -L -c '%a' "$HDIR" 2>/dev/null)
        huid=$(stat -L -c '%u' "$HDIR" 2>/dev/null)
        dmode=$(stat -L -c '%a' "$DIR" 2>/dev/null)
        duid=$(stat -L -c '%u' "$DIR" 2>/dev/null)
        fmode=$(stat -L -c '%a' "$AK" 2>/dev/null)
        fuid=$(stat -L -c '%u' "$AK" 2>/dev/null)
      fi
      me=$(id -u)
      bad=0
      complete=1
      case "$me" in
        ""|*[!0-9]*) complete=0 ;;
      esac
      for m in "$hmode" "$dmode" "$fmode"; do
        case "$m" in
          ""|*[!0-7]*) complete=0 ;;
          *)
            g=$(printf '%s' "$m" | awk '{print substr($0, length($0)-1, 1)}')
            o=$(printf '%s' "$m" | awk '{print substr($0, length($0), 1)}')
            case "$g$o" in
              *[2367]*) bad=1 ;;
            esac
            ;;
        esac
      done
      for u in "$huid" "$duid" "$fuid"; do
        case "$u" in
          ""|*[!0-9]*) complete=0 ;;
          *)
            if [ "$u" != "$me" ] && [ "$u" != "0" ]; then bad=1; fi
            ;;
        esac
      done
      # 读得到才输出(拿不到值就整行不输出, 不用 0 冒充正常值)
      case "$hmode" in ""|*[!0-7]*) ;; *) echo "sshhome_mode=$hmode" ;; esac
      case "$dmode" in ""|*[!0-7]*) ;; *) echo "sshdir_mode=$dmode" ;; esac
      case "$fmode" in ""|*[!0-7]*) ;; *) echo "sshkey_mode=$fmode" ;; esac
      # 判定不完整(有没读到的项)⇒ 不出结论, 不谎报不合规
      if [ "$complete" = 1 ]; then
        echo "sshkey_perm_bad=$bad"
      fi
    fi
    ;;
esac
