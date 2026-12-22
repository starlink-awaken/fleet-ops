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
    # ⚠⚠⚥ 2026-12-11 增补(台账 §0.87): panic 现场的两个百分比 —— **可实测**。
    #   panic 日志原文(2026-12-05 unit-mac-04 内核 panic):
    #     "Compressor Info: 21% of compressed pages limit (OK) and
    #      100% of segments limit (BAD) with 100 swapfiles and LOW swap space"
    #   ⇒⇒ 日志里印的这两个百分比就是 vm.compressor.pages_compressed / pages_compressed_limit
    #     与 vm.compressor.segment.total / segment.limit ⇒⇒ 「崩溃现场」能被现场读数复现
    #     ⇒⇒ swap 残留判据因此可以锚在崩溃现场, 而不是锚在拍脑袋的字节数上。
    #   ⚠ panic_sig=darwin 是**平台适用性标记**: 有它 ⇒ 平台适用这两个百分比;
    #     没有它(Linux 根本没有 compressor)⇒⇒ 该护栏**不适用**(不是"读不到")。
    #     有标记但百分比读不到 ⇒⇒ 判定侧按「不可判定」处理 ⇒⇒ 不判残留(读不到 ≠ 没有)。
    echo "panic_sig=darwin"
    _pc=$(/usr/sbin/sysctl -n vm.compressor.pages_compressed 2>/dev/null) || _pc=""
    _pcl=$(/usr/sbin/sysctl -n vm.compressor.pages_compressed_limit 2>/dev/null) || _pcl=""
    _sg=$(/usr/sbin/sysctl -n vm.compressor.segment.total 2>/dev/null) || _sg=""
    _sgl=$(/usr/sbin/sysctl -n vm.compressor.segment.limit 2>/dev/null) || _sgl=""
    # ⚠ 分子为 0 是**有效读数**(没有压缩/没有 segment)⇒⇒ 不能拿 "> 0" 当"读到了"的前提,
    #   否则 unit-mac-02(无 swap ⇒ 两个计数器都是 0)会被误判成"读不到"。
    awk -v c="$_pc" -v l="$_pcl" 'BEGIN{
      if (l ~ /^[0-9]+$/ && l+0 > 0 && c ~ /^[0-9]+$/) printf "compressor_pages_pct=%.2f\n", 100*c/l
    }' 2>/dev/null
    awk -v c="$_sg" -v l="$_sgl" 'BEGIN{
      if (l ~ /^[0-9]+$/ && l+0 > 0 && c ~ /^[0-9]+$/) printf "compressor_seg_pct=%.2f\n", 100*c/l
    }' 2>/dev/null
    # panic 报告: 用户级与系统级两个目录都要(2026-12-05 那次落在用户级目录)
    # ⚠ $HOME 未设置时 "$HOME/Library/..." 会退化成 "/Library/..." —— 与系统级目录
    #   是同一条路径, find 会把同一目录数两遍(计数翻倍)。故先判 HOME, 再逐个目录数。
    # ⚠ find 必须封顶(2026-12-05 最终评审 C-1): 诊断报告目录可能在坏盘上卡死。
    #   片段按字母序拼进**同一段**远端 sh(整段只有 40s 共享预算)—— 一个卡死的
    #   片段会让整段脚本永远不返回, 采集器把**整台机器**判成 down(活着的机器被报成宕机)。
    #   ⇒ 照 probes.d/vol_usage.sh 的封顶范式: 后台起 find + (sleep 5; kill -TERM) + wait。
    # ⚠ 任一目录读不到(失败/超时)⇒ 跳过该目录的计数, **且整个 panic_count_24h 不输出**
    #   (不能把"读不到"当成"0 个 panic" —— 那会让"崩过"这个信号静默消失)。
    #   目录压根不存在 ⇒ 该处本来就没有 panic 报告 ⇒ 有效测量, 跳过但不影响结论。
    # ⚠ 必须排除索引文件 `.contents.panic`(2026-12-05 真机实测 unit-mac-04 抓到的):
    #   DiagnosticReports 目录里除了 `panic-full-<日期>-<时间>.<序号>.panic` 真报告,
    #   还有一个 **索引文件** `.contents.panic`(随新报告落盘而更新)。
    #   find 的 -name '*.panic' 会把隐藏文件也匹配上(find 的通配不像 shell glob 那样
    #   排除点号)⇒ 索引被当成一次崩溃 ⇒ 计数**恒定虚高 1**。
    #   后果不是小数点问题: 阈值组 [panic_count_24h] 是 warn=0.5 / crit=2,
    #   ⇒ 真崩了 1 次(应判 warn)会被抬成 2 ⇒ 判 crit("反复崩溃")。
    #   实测: 24 小时内真崩溃 3 次, 探针报 4。
    # ⚠ 竞态修复(2026-12-16): 旧范式 ${TMPDIR}/.fleet-mem-$$ 在循环中多目录共用同一
    #   文件, 叠加孤儿看门狗(sleep 5; kill)在 PID 复用时误杀 ⇒ 改每轮 mktemp 唯一文件
    #   + 看门狗校验文件仍在(正常完成已 rm ⇒ 不误杀)。
    _n=0
    _ok=1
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
      [ -d "$_d" ] || continue
      # 封顶范式(照 probes.d/vol_usage.sh): 后台起 find + (sleep 5; kill -TERM) + wait。
      # ⚠ 外面套一层子 shell 并把它的 stderr 丢掉: 看门狗/作业通知随 shell 而异
      #   (bash / dash / POSIX sh 的作业通知行为各不相同, 是否出现"Terminated: 15"
      #   取决于 shell 与竞态, 无法一概而论), 统一丢弃最省事 ——
      #   采集器把 stderr 当失败原因, 作业通知混进去会被当成探针的诊断噪音。
      # ⚠ 子 shell 只用"成功/失败"表达结果(最后一条是 [ ... ]), 不用退出语句 ——
      #   片段按字母序拼进同一段远端 sh, 退出语句会吞掉后面所有片段。
      _mt=$(mktemp "${TMPDIR:-/tmp}/.fleet-mem.XXXXXX" 2>/dev/null)
      [ -n "$_mt" ] && [ -f "$_mt" ] || { _ok=0; continue; }
      if ! (
        find "$_d" -name '*.panic' ! -name '.contents.panic' -mtime -1 >"$_mt" 2>/dev/null &
        _mp=$!
        ( sleep 5; [ -f "$_mt" ] && kill -TERM "$_mp" 2>/dev/null ) >/dev/null 2>&1 &
        _mk=$!
        wait "$_mp" 2>/dev/null
        _mrc=$?                   # ← 必须先抓住: 后面的 kill 会覆盖 $?
        kill -TERM "$_mk" 2>/dev/null
        [ "$_mrc" = 0 ]
      ) 2>/dev/null; then
        rm -f "$_mt" 2>/dev/null
        _ok=0                     # 读不到/超时 ⇒ 跳过该目录的计数, 不当 0 个 panic
        continue
      fi
      _mc=$(wc -l <"$_mt" 2>/dev/null | tr -d ' \t')
      if [ -n "$_mc" ]; then _n=$((_n + _mc)); fi
      rm -f "$_mt" 2>/dev/null
    done
    if [ "$_ok" = 1 ]; then echo "panic_count_24h=$_n"; fi
    ;;
esac
