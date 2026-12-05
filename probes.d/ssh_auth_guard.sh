#!/bin/sh
# SSH 授权层健康(只读)。
#
# 2026-12-05 unit-mac-04 的带外与采集通道就是这样断的: 两把公钥都在
# ~/.ssh/authorized_keys 里、也没有 from= 限制, sshd 依然只回一句
# "Permission denied" —— 因为 sshd 会**静默忽略**权限/属主不合规的
# authorized_keys(StrictModes 默认开), 现场没有任何线索指向是哪个路径坏了。
# ⇒ 把 ~/.ssh / authorized_keys 的权限与属主变成可采集指标, 在它坏掉之前就看见。
#
# 判定口径与 sshd StrictModes 对齐:
#   · 目录与文件都不能被组/其他**可写**(组/其他位是 2/3/6/7 即判不合规);
#   · 属主必须是登录用户或 root;
#   · 文件必须存在(不存在 ⇒ 整段不输出, 不冒充"合规")。
#
# 输出: sshkey_perm_bad(0=合规 1=不合规) / sshkey_mode / sshdir_mode
case "$(uname -s)" in
  Linux|Darwin)
    AK="$HOME/.ssh/authorized_keys"
    DIR="$HOME/.ssh"
    if [ -d "$DIR" ] && [ -f "$AK" ]; then
      if [ "$(uname -s)" = Darwin ]; then
        dmode=$(stat -f '%Lp' "$DIR" 2>/dev/null)
        fmode=$(stat -f '%Lp' "$AK" 2>/dev/null)
        downer=$(stat -f '%Su' "$DIR" 2>/dev/null)
        fowner=$(stat -f '%Su' "$AK" 2>/dev/null)
      else
        dmode=$(stat -c '%a' "$DIR" 2>/dev/null)
        fmode=$(stat -c '%a' "$AK" 2>/dev/null)
        downer=$(stat -c '%U' "$DIR" 2>/dev/null)
        fowner=$(stat -c '%U' "$AK" 2>/dev/null)
      fi
      me=$(id -un)
      bad=0
      for m in "$dmode" "$fmode"; do
        case "$m" in
          ""|*[!0-7]*) bad=1 ;;
          *)
            g=$(printf '%s' "$m" | awk '{print substr($0, length($0)-1, 1)}')
            o=$(printf '%s' "$m" | awk '{print substr($0, length($0), 1)}')
            case "$g$o" in
              *[2367]*) bad=1 ;;
            esac
            ;;
        esac
      done
      case "$fowner" in "$me"|root) ;; *) bad=1 ;; esac
      case "$downer" in "$me"|root) ;; *) bad=1 ;; esac
      echo "sshkey_mode=$fmode"
      echo "sshdir_mode=$dmode"
      echo "sshkey_perm_bad=$bad"
    fi
    ;;
esac
