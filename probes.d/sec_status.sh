#!/bin/sh
# 安全角: fail2ban 状态 + 今日 ssh 暴破失败数(读取零依赖, 无值则整行不输出)
case "$(uname -s)" in
  Linux)
    if command -v fail2ban-client >/dev/null 2>&1; then
      if fail2ban-client ping >/dev/null 2>&1; then echo "f2b=up"; else echo "f2b=down"; fi
    fi
    if command -v lastb >/dev/null 2>&1; then
      n=$(lastb -a -s today 2>/dev/null | grep -c "ssh") || n=""
      [ -n "$n" ] && [ "$n" -gt 0 ] 2>/dev/null && echo "sshbrute_today=$n"
      # 近 10 分钟失败数 —— 这才是告警用的"事件量"。
      # 今日累计在公网 VPS 上必然随时间单调爬升(实测 bd-bj 一天 6238 次), 反映不出
      # "此刻是否正在被打"; 窗口内的失败速率才对应一次真实事件。
      # lastb 支持相对时间窗(util-linux: -s "-10 minutes")。
      n10=$(lastb -a -s "-10 minutes" 2>/dev/null | grep -c "ssh") || n10=""
      [ -n "$n10" ] && [ "$n10" -gt 0 ] 2>/dev/null && echo "sshbrute_10m=$n10"
    fi
    # 密码认证生效面(加固基线 drift 检测)。root 才能跑 sshd -T; rocky 系有双 sshd
    # 二进制, /usr/sbin/sshd 才读磁盘真值(hosts.toml tencent-sv 踩过); 读不到就整行不输出
    if [ "$(id -u)" = 0 ] && [ -x /usr/sbin/sshd ]; then
      if ! policy=$(LC_ALL=C /usr/sbin/sshd -T 2>&1); then
        case "$policy" in
          *'not in connection test specification'*)
            policy=$(LC_ALL=C /usr/sbin/sshd -T -C user=root,host=localhost,addr=127.0.0.1,laddr=127.0.0.1,lport=22 2>/dev/null) || policy=
            ;;
          *) policy= ;;
        esac
      fi
      pa=$(printf '%s\n' "$policy" | awk '
        tolower($1)=="passwordauthentication" && NF==2 { value=tolower($2); count++ }
        END { if (count==1) print value }')
      if [ "$pa" = "no" ]; then echo "pwauth=0"; elif [ "$pa" = "yes" ]; then echo "pwauth=1"; fi
    fi
    ;;
esac
