#!/bin/sh
# 安全角: fail2ban 状态 + 今日 ssh 暴破失败数(读取零依赖, 无值则整行不输出)
case "$(uname -s)" in
  Linux)
    if command -v fail2ban-client >/dev/null 2>&1; then
      # ⚠ fail2ban-client ping 是**套接字调用**: fail2ban 服务端卡住时客户端会无限等
      #   ⇒ 必须封顶(仓内范式: bg + ( sleep N; kill -TERM ) + wait,
      #   见 probes.d/_template.sh;不依赖 timeout 二进制 ⇒ 没有 timeout 的机器也成立)。
      #   超时(被 TERM 杀掉 ⇒ wait 返回 143)⇒ 拿不到状态 ⇒ **整行不输出**
      #   (绝不拿 up/down 冒充"确实 up/down"); 命令真的失败(rc≠0 且非 143)⇒ f2b=down。
      _f2rc=""
      {
        fail2ban-client ping >/dev/null 2>&1 &
        _f2p=$!
        ( sleep 3; kill -TERM "$_f2p" 2>/dev/null ) >/dev/null 2>&1 &
        _f2k=$!
        wait "$_f2p" 2>/dev/null
        _f2rc=$?                    # ← 必须先抓住: 后面的 kill 会覆盖 $?
        kill -TERM "$_f2k" 2>/dev/null
      } 2>/dev/null
      case "$_f2rc" in
        0) echo "f2b=up" ;;
        143) : ;;                  # 超时 ⇒ 读不到 ⇒ 整行不输出
        "") : ;;                   # 连返回码都没拿到 ⇒ 读不到 ⇒ 整行不输出
        *)
          # 非 root 采集时 fail2ban.sock(0700 root) 会回 EPERM(rc=255)⇒ 这不是服务停止。
          # 回落到不碰 fail2ban 套接字的活性判据（进程扫描或 systemd is-active）。
          if pgrep -f '[f]ail2ban-server' >/dev/null 2>&1 || [ "$(systemctl is-active fail2ban 2>/dev/null || true)" = "active" ]; then
            echo "f2b=up"
          else
            echo "f2b=down"
          fi ;;
      esac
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
