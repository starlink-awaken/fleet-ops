#!/bin/sh
# ensure-observation-jobs.sh —— 中枢(unit-mac-03)观测作业的「确保在跑」执行器。
#
# 为什么需要它(2026-12-10 实测根因, 台账 §0.37):
#   2026-12-09 中枢从 LaunchAgent 改 cron 驱动(为了脱离 GUI 登录会话依赖), 但 cron 里
#   只搬了采集/同步/看门狗六项 ⇒ ⇒ 8 个 com.fleetops.* 观测作业**既不在 cron 也没被加载**
#   ⇒ ⇒ 自然漂移成对证据 / M4 父节点观测 / 模型归档完整性 / LM Studio 三件套保活
#   **全部静默死亡** ⇒ ⇒ 而且「没产出」不产生任何告警 ⇒ ⇒ 盲区自己不会喊。
#
# 它做什么: 按「作业表」逐个确保:
#   · 一次性作业(oneshot): 直接跑一遍(脚本自带幂等);
#   · 长驻作业(daemon): **只在没在跑时**才拉起 ⇒ ⇒ 不会重复拉起;
#     ⚠ lmstudio-service 还有一道前置: 127.0.0.1:7890 代理必须在听 ——
#       它启动的 LM Studio 要靠这个代理拉 huggingface.co(见该脚本头部),
#       代理不在还硬拉 ⇒ ⇒ 就是台账 §0.17 记过的「死代理」坑 ⇒ ⇒ 不拉, 只记 fail-closed。
#
# 用法:
#   ensure-observation-jobs.sh --plan    # 打印作业表与豁免表(不执行; 仓内单测读这个)
#   ensure-observation-jobs.sh <job>     # 确保某个作业(其余不动)
#   ensure-observation-jobs.sh --all     # 逐个确保全部
#
# ⚠ 本脚本**只观测、不改机器状态**: 它启动的全是既有的观测/保活作业, 不新增任何服务。
#
# 约定: 只用 POSIX sh, 无 tab; 输出追加到 ~/Library/Logs/fleet-ops/observation-jobs.log。
set -u

# ── 作业表 ────────────────────────────────────────────────────────────────
# 字段: name|kind|match_pattern|start_command|stdout_path|stderr_path|needs_proxy
#   name       : **launchd label**(与中枢 ~/Library/LaunchAgents 里的文件名一一对应)
#   kind       : oneshot(跑一遍就退出) | daemon(长驻, 只在没在跑时拉起)
#   match      : daemon 的存活判定(pgrep -f 的模式); oneshot 留空
#   needs_proxy: 1 = 拉起前必须确认 127.0.0.1:7890 在听, 否则不拉(fail-closed)
#
# ⚠ 这张表是**中枢观测作业的唯一清单**: 中枢上装过的每一个 com.fleetops.* 作业,
#   要么在这里(有归属), 要么在下面的豁免表里(带理由)⇒ ⇒ 漏项由仓内单测与
#   中枢的 drift_check「obs-jobs」检查项当场喊出来(台账 §0.37 的教训)。
# shellcheck disable=SC2016  # 表里的 $HOME 必须在**运行时**展开, 不能在此处展开
JOBS='com.fleetops.lm-drift-pair|oneshot||/opt/homebrew/bin/python3 $HOME/.local/bin/lm-drift-pair.py --once|$HOME/Library/Logs/fleet-ops/lm-drift-pair.out|$HOME/Library/Logs/fleet-ops/lm-drift-pair.err|0
com.fleetops.lmstudio-resident-guard|oneshot||/bin/bash $HOME/.local/bin/lmstudio-resident-guard.sh|$HOME/Library/Logs/fleet-ops/lmstudio-resident-guard.out|$HOME/Library/Logs/fleet-ops/lmstudio-resident-guard.err|0
com.fleetops.m4-controlplane-parent-observe|oneshot||/opt/homebrew/bin/python3.13 -I -B $HOME/.local/state/work-agent/m4-parent-monitor/observe.py|/dev/null|/dev/null|0
com.fleetops.m4-model-archive-integrity|oneshot||/opt/homebrew/bin/python3.13 -I -B $HOME/.local/state/work-agent/model-archive-integrity/observe-nas.py|/dev/null|/dev/null|0
com.fleetops.lmstudio-ensure-loop|daemon|lmstudio-ensure-loop.sh|/bin/bash $HOME/.local/bin/lmstudio-ensure-loop.sh|$HOME/Library/Logs/fleet-ops/lmstudio-ensure-loop.out|$HOME/Library/Logs/fleet-ops/lmstudio-ensure-loop.err|0
com.fleetops.lmstudio-service|daemon|LM Studio.app/Contents/MacOS/LM Studio --run-as-service|$HOME/.local/bin/lmstudio-service.sh|$HOME/.local/share/omlx/lmstudio-service.out.log|$HOME/.local/share/omlx/lmstudio-service.err.log|1'

# ── 豁免表: 仓内 launchd/com.fleetops.*.plist 里**故意不进本表**的作业 ──────
# 字段: name|理由(必须写清楚, 不许留空)
#   ⚠ 这张表是**契约的一部分**: 仓内单测要求每个 com.fleetops.*.plist 要么在上面的
#   作业表里, 要么在这里带理由 ⇒ ⇒ 「迁移漏作业」以后自己会喊, 不靠人记得。
EXCLUDED='com.fleetops.cycle|采集周期本体, 由中枢 crontab 的 cycle.sh 每 300 s 直接驱动(2026-12-09 迁移时已就位)
com.fleetops.hawkui|中枢面板服务, 由 cron 的 watchdog-ops-hub.sh 每分钟按存活检查拉起(不是定时作业)
com.fleetops.world-observatory|同上, 由 watchdog-ops-hub.sh 拉起(2026-12-10 新增)
com.fleetops.daily-report|日报, 由中枢 crontab 的 daily_report.py 每天 08:00 直接驱动
com.fleetops.lan-sampler|临时调试探针, 程序体在 /tmp/lan_sampler.py ⇒ 重启必失, 不进生产
com.fleetops.lan-sampler2|临时调试探针, 程序体在 /tmp/lan_sampler2.py ⇒ 重启必失, 不进生产'

say() {
    # 只打到 stdout: 持久化交给 cron 的重定向(observation-jobs.log)⇒ ⇒ 手动跑时
    # 屏幕上直接可见, 被 cron 跑时不会写两份。
    printf '%s %s\n' "$(date '+%F %T')" "$*"
}

field() {
    # field <行> <序号(1 起)>
    printf '%s\n' "$1" | cut -d'|' -f"$2"
}

expand_home() {
    # 表里的 $HOME 必须在**运行时**展开(表是单引号字面量)⇒ ⇒ 这里做一次替换。
    printf '%s' "$1" | sed "s|\$HOME|$HOME|g"
}

proxy_listening() {
    lsof -nP -iTCP:7890 -sTCP:LISTEN 2>/dev/null | grep -q '127.0.0.1:7890' && return 0
    return 1
}

ensure_one() {
    _line="$1"
    _name=$(field "$_line" 1)
    _kind=$(field "$_line" 2)
    _match=$(field "$_line" 3)
    _cmd=$(field "$_line" 4)
    _out=$(expand_home "$(field "$_line" 5)")
    _err=$(expand_home "$(field "$_line" 6)")
    _proxy=$(field "$_line" 7)

    if [ "$_kind" = "oneshot" ]; then
        # 展开 $HOME 后按空格切词执行(路径里没有空格)
        _argv=""
        for _w in $_cmd; do
            _argv="$_argv $(expand_home "$_w")"
        done
        mkdir -p "$(dirname "$_out")" 2>/dev/null || true
        mkdir -p "$(dirname "$_err")" 2>/dev/null || true
        # shellcheck disable=SC2086
        $_argv >>"$_out" 2>>"$_err"
        _rc=$?
        say "job=$_name kind=$_kind rc=$_rc"
        return $_rc
    fi

    # daemon: 只在没在跑时拉起 ⇒ ⇒ 不会重复拉起
    if pgrep -f "$_match" >/dev/null 2>&1; then
        say "job=$_name kind=$_kind action=skip reason=already-running"
        return 0
    fi
    if [ "$_proxy" = "1" ] && ! proxy_listening; then
        # fail-closed: 代理不在 ⇒ ⇒ 拉起来只会踩「死代理」坑 ⇒ ⇒ 不拉, 只记录
        say "job=$_name kind=$_kind action=skip reason=proxy-7890-not-listening"
        return 0
    fi
    mkdir -p "$(dirname "$_out")" 2>/dev/null || true
    mkdir -p "$(dirname "$_err")" 2>/dev/null || true
    _argv=""
    for _w in $_cmd; do
        _argv="$_argv $(expand_home "$_w")"
    done
    # shellcheck disable=SC2086
    nohup $_argv >>"$_out" 2>>"$_err" &
    say "job=$_name kind=$_kind action=started"
    return 0
}

print_plan() {
    printf '#JOBS\n'
    printf '%s\n' "$JOBS"
    printf '#EXCLUDED\n'
    printf '%s\n' "$EXCLUDED"
}

case "${1:-}" in
    --plan)
        print_plan
        ;;
    --all)
        printf '%s\n' "$JOBS" | while IFS= read -r line; do
            [ -n "$line" ] || continue
            ensure_one "$line"
        done
        ;;
    '')
        print_plan
        exit 2
        ;;
    *)
        _found=0
        printf '%s\n' "$JOBS" | while IFS= read -r line; do
            [ -n "$line" ] || continue
            if [ "$(field "$line" 1)" = "$1" ]; then
                _found=1
                ensure_one "$line"
            fi
        done
        # 子 shell 里改不到外层变量 ⇒ ⇒ 用 grep 再确认一次
        if printf '%s\n' "$JOBS" | cut -d'|' -f1 | grep -qx "$1"; then
            exit 0
        fi
        say "job=$1 action=unknown-job"
        exit 3
        ;;
esac
