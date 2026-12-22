#!/bin/sh
# oMLX 加载态(只读; 不是 oMLX 主机就整段不输出)。
#
# 为什么加(2026-12-06): 2026-12-04/05 unit-mac-04 那七次内核 panic 的根因是
# "多个模型**同时**被加载 ⇒ 128 GB 被打干"。守卫(omlx_loadplan)按【权重】口径拦,
# 但"权重 GB"与"整机占用 GB"不是一回事(实测 68 GB 权重 ≈ 108 GB 实际占用 ⇒
# swap 用到 90.7%)⇒ 面板上必须能看见**当前占着多少、正在加载几个**,
# 否则只能在崩过之后才知道。
#
# 口径与守卫完全一致: 两者都走 omlx_loadplan 的 occupied_keys
# (已加载 = 端口在听; 正在加载 = 有 pid 文件且进程存活但端口还没开)。
# ⇒ 面板上的"已占多少"就是守卫算账时看到的那个数, 不会出现"面板说没事、守卫在拒"。
#
# 约定见 probes.d/_template.sh: 只输出 key=value, POSIX sh, 绝不用退出语句。
case "$(uname -s)" in
  Darwin)
    # ⚠ 路径可用 env 覆盖(与守卫同名 OMLX_ROOT)—— 仓内测试要用临时目录跑正路,
    #   否则 CI(ubuntu)与本机(MBP, 没挂那个卷)都只能验"空输出"这一半。
    _oroot="${OMLX_ROOT:-/Volumes/Model/omlx}"
    _opy="${OMLX_PY:-/Applications/oMLX.app/Contents/MacOS/omlx-cluster-python}"
    # ⚠ 不是 oMLX 主机(卷没挂载 / app 没装)⇒ 整段不输出。
    #   绝不能拿 0 冒充"没有模型在跑" —— 那会让面板显示"内存很空", 而机器上其实正满着。
    if [ -f "$_oroot/bin/omlx_loadplan.py" ] && [ -f "$_oroot/conf/models.json" ] \
       && [ -x "$_opy" ]; then
      # ⚠ 竞态修复(2026-12-16): 旧范式用 ${TMPDIR}/.fleet-omlx-$$ + 孤儿看门狗
      #   (sleep 3; kill -TERM "$_mp")。连续跑多个探针时 PID 会复用 ⇒ 前一轮的
      #   孤儿看门狗 3s 后醒来, 杀掉【已复用该 PID 的】新一轮 python 进程 ⇒ 输出缺失
      #   (实测 MachineCeilingKeyTests/RegistrationTests 偶发失败, 且失败测试随机游走)。
      #   修法: ① mktemp 唯一文件(消除 PID 复用导致的文件冲突)
      #         ② 看门狗 kill 前校验临时文件仍在(任务正常完成已 rm ⇒ 不误杀新进程)。
      _mt=$(mktemp "${TMPDIR:-/tmp}/.fleet-omlx.XXXXXX" 2>/dev/null)
      # 封顶范式(照 probes.d/_template.sh): 整段远端脚本只有 40s 共享预算,
      #   单片段封顶 ≤5s, 这里取 3s。超时 ⇒ 整行不输出(不拿 0 冒充"没占用")。
      if [ -n "$_mt" ] && [ -f "$_mt" ]; then
        if ! (
          "$_opy" "$_oroot/bin/omlx_loadplan.py" --models "$_oroot/conf/models.json" \
                  --report >"$_mt" 2>/dev/null &
          _mp=$!
          ( sleep 3; [ -f "$_mt" ] && kill -TERM "$_mp" 2>/dev/null ) >/dev/null 2>&1 &
          _mk=$!
          wait "$_mp" 2>/dev/null
          _mrc=$?                 # ← 必须先抓住: 后面的 kill 会覆盖 $?
          kill -TERM "$_mk" 2>/dev/null
          [ "$_mrc" = 0 ]
        ) 2>/dev/null; then
          rm -f "$_mt" 2>/dev/null
        else
          cat "$_mt" 2>/dev/null
          rm -f "$_mt" 2>/dev/null
        fi
      fi
    fi
    ;;
esac
