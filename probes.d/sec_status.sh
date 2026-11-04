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
    fi
    ;;
esac
