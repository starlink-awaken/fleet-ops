#!/bin/sh
# 内存现场与崩溃前兆(只读; 拿不到就整行不输出)。
#
# 为什么加: 2026-12-05 unit-mac-04 崩溃时, 采集面只看到 swap_used_pct 越过 crit(97.2%),
# 距内核 panic 只有 4 分钟; 而 panic 日志里的关键现场(compressor segments 100%、90 个
# swapfile)在采集面根本看不到 ⇒ 这里补三个只读信号, 让"崩过"与"内存现状"可被采集:
#   panic_count_24h : 近 24 小时内核 panic 报告数(0 = 没崩过; ≥1 ⇒ 必须人工取证)
#   swap_total_mb   : swap 绝对容量(百分比在"总容量小"的机器上会误导)
#   swap_free_mb    : swap 剩余(百分比口径的补数)
#   oom_kills_total : Linux /proc/vmstat 的 oom_kill 累计(自启动以来)
#
# 约定见 probes.d/_template.sh: 只输出 key=value, POSIX sh, 绝不用退出语句。
case "$(uname -s)" in
  Linux)
    # ⚠ stderr 一律静默: /proc 读不到时不该把诊断噪音写进采集通道
    awk '/^SwapTotal/{t=$2} /^SwapFree/{f=$2} END{
      if (t+0 > 0) { printf "swap_total_mb=%.0f\n", t/1024; printf "swap_free_mb=%.0f\n", f/1024 }
    }' /proc/meminfo 2>/dev/null
    awk '/^oom_kill /{print "oom_kills_total="$2}' /proc/vmstat 2>/dev/null
    ;;
  Darwin)
    _s=$(/usr/sbin/sysctl -n vm.swapusage 2>/dev/null) || _s=""
    if [ -n "$_s" ]; then
      echo "$_s" | awk -F'[= ]+' '{
        for (i = 1; i <= NF; i++) {
          if ($i == "total") t = $(i+1);
          if ($i == "free")  f = $(i+1);
        }
        gsub(/M/, "", t); gsub(/M/, "", f);
        if (t+0 > 0) { printf "swap_total_mb=%.0f\n", t; printf "swap_free_mb=%.0f\n", f }
      }' 2>/dev/null
    fi
    # panic 报告: 用户级与系统级两个目录都要(2026-12-05 那次落在用户级目录)
    # ⚠ $HOME 未设置时 "$HOME/Library/..." 会退化成 "/Library/..." —— 与系统级目录
    #   是同一条路径, find 会把同一目录数两遍(计数翻倍)。故先判 HOME, 再逐个目录数。
    _n=0
    _pd=""
    if [ -n "${HOME:-}" ]; then
      _pd="$HOME/Library/Logs/DiagnosticReports"
      # 归一化前导斜杠: HOME=/ 时 "$HOME/Library/..." 是 "//Library/..." ——
      #   与系统级目录其实是同一条路径(字符串不同, 目录相同)⇒ 同样不能重复计
      while :; do
        case "$_pd" in
          //*) _pd=${_pd#/} ;;
          *) break ;;
        esac
      done
      if [ "$_pd" = "/Library/Logs/DiagnosticReports" ]; then _pd=""; fi
    fi
    for _d in "$_pd" "/Library/Logs/DiagnosticReports"; do
      [ -n "$_d" ] || continue
      _c=$(find "$_d" -name '*.panic' -mtime -1 2>/dev/null | wc -l | tr -d ' ')
      if [ -n "$_c" ]; then _n=$((_n + _c)); fi
    done
    echo "panic_count_24h=$_n"
    ;;
esac
