#!/usr/bin/env bash
# sync_unit_mac03.sh -- 把仓库里的 hosts/unit-mac-03/ 同步到中枢 unit-mac-03,
#                      并把 launchd 作业装进 ~/Library/LaunchAgents。
#
# 为什么需要它: 中枢的 LM Studio 常驻守护脚本与它的 SSOT 配置原先只活在机-local,
#              换盘/重装就没了; 网关侧的三条路由却在仓库里有模板(同一个目标的
#              两半)。这份脚本把"仓 = 真源, 机 = 部署产物"变成可执行的事实。
#
# 体例与 scripts/sync_omlx_volume.sh 一致:
#   --check   只比对漂移, 不写任何东西(退出码 1 = 有漂移)
#   默认      同步文件 + 装/刷 launchd 作业
#
# ⚠ 本脚本**不需要 sudo**: 落点是用户域 LaunchAgent(~/.local/bin 与 ~/Library/LaunchAgents),
#   launchctl bootstrap gui/$(id -u) 在用户自己的 GUI 域里操作, 普通用户即可。
#   ⇒ 与 unit-mac-04 的系统域作业不同(那边要 /Library/LaunchAgents + sudo)。
#   若 bootstrap 在 SSH 会话里失败(中枢没有登录中的 GUI 会话), 脚本会明确报出
#   需要人工在机器上执行的那一条命令, 并以非 0 退出 -- 不假装成功。
#
# ⚠ 本脚本**不会**执行 lms load / 任何模型动作: 载入由中枢上的守护脚本负责。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$REPO_ROOT/hosts/unit-mac-03"
HOST="unit-mac-03"
JOB="com.fleetops.lmstudio-resident-guard"
MODE="push"
LOAD_LAUNCHD=1
TS="$(date +%Y%m%d-%H%M%S)"

while [ $# -gt 0 ]; do
  case "$1" in
    --check)      MODE="check"; shift ;;
    --push)       MODE="push"; shift ;;
    --host)       HOST="$2"; shift 2 ;;
    --no-launchd) LOAD_LAUNCHD=0; shift ;;
    -h|--help)    sed -n '2,25p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [ ! -d "$SRC" ]; then
  echo "找不到仓库副本: $SRC" >&2
  exit 2
fi

say() { printf '%s\n' "$*"; }
hr()  { printf '%s\n' "------------------------------------------------------------"; }

ssh_cmd() { ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" "$@"; }

# $HOME 必须在远端展开, 所以这里用单引号(不是本地展开)。
# shellcheck disable=SC2016
REMOTE_HOME="$(ssh_cmd 'echo $HOME' | tail -n 1)"
if [ -z "$REMOTE_HOME" ]; then
  say "!! 连不上 $HOST(取不到远端 HOME) -- 先确认 ssh 别名与连通性"
  exit 2
fi

REMOTE_BIN="$REMOTE_HOME/.local/bin"
REMOTE_CONF="$REMOTE_HOME/.config/fleet-ops"
REMOTE_AGENTS="$REMOTE_HOME/Library/LaunchAgents"

FILES=(
  "bin/lmstudio-resident-guard.sh|$REMOTE_BIN/lmstudio-resident-guard.sh"
  "conf/lmstudio-resident-models.conf|$REMOTE_CONF/lmstudio-resident-models.conf"
)

remote_sha() {
  ssh_cmd "if [ -f '$1' ]; then shasum -a 256 '$1' | awk '{print \$1}'; else echo -; fi"
}

# ---------- check 模式 ----------
if [ "$MODE" = "check" ]; then
  drift=0
  say "漂移检查: $HOST  vs  $SRC"
  hr
  for pair in "${FILES[@]}"; do
    rel="${pair%%|*}"; dst="${pair#*|}"
    local_sha="$(shasum -a 256 "$SRC/$rel" | awk '{print $1}')"
    rem_sha="$(remote_sha "$dst")"
    if [ "$rem_sha" = "$local_sha" ]; then
      say "  OK      $rel"
    else
      say "  DRIFT   $rel   本地 ${local_sha:0:12}  远端 ${rem_sha:0:12}"
      drift=1
    fi
  done
  # launchd 作业单独查(远端是渲染后的, 本地是模板, 比 sha 没意义 => 比是否已加载)
  if ssh_cmd "launchctl print gui/\$(id -u)/$JOB >/dev/null 2>&1"; then
    say "  LOADED  $JOB"
  else
    say "  ABSENT  $JOB  (launchd 作业未加载)"
    drift=1
  fi
  hr
  if [ "$drift" = 0 ]; then
    say "结论: 无漂移"
  else
    say "结论: 有漂移(用 scripts/sync_unit_mac03.sh 收敛)"
  fi
  exit "$drift"
fi

# ---------- push 模式 ----------
say "同步 -> $HOST  (时间戳 $TS)"
hr

for pair in "${FILES[@]}"; do
  rel="${pair%%|*}"; dst="${pair#*|}"
  src="$SRC/$rel"
  [ -f "$src" ] || { say "  跳过(仓库里没有): $rel"; continue; }
  tmp="/tmp/.fo-m03-sync-${TS}-$(basename "$dst")"
  scp -q -o BatchMode=yes -o ConnectTimeout=20 "$src" "$HOST:$tmp"
  ssh_cmd "set -e
    mkdir -p \"\$(dirname '$dst')\"
    if [ -f '$dst' ]; then cp -p '$dst' '$dst.bak-$TS'; fi
    cat '$tmp' > '$dst'
    rm -f '$tmp'
    case '$dst' in */bin/*) chmod 755 '$dst' ;; *) chmod 644 '$dst' ;; esac
    echo ok"
  say "  写入 $dst"
done

# ---------- launchd 作业 ----------
if [ "$LOAD_LAUNCHD" = 1 ]; then
  say "安装 launchd 作业"
  ssh_cmd "mkdir -p '$REMOTE_AGENTS' '$REMOTE_HOME/Library/Logs/fleet-ops'"

  rendered="/tmp/$JOB.plist"
  sed -e "s|__HOME__|$REMOTE_HOME|g" -e "s|__USER__|$(id -un)|g" \
      "$SRC/launchd/$JOB.plist" > "$rendered"
  scp -q -o BatchMode=yes -o ConnectTimeout=20 "$rendered" "$HOST:/tmp/$JOB.plist"
  rm -f "$rendered"

  if ssh_cmd "set -e
    cp /tmp/$JOB.plist '$REMOTE_AGENTS/$JOB.plist'
    rm -f /tmp/$JOB.plist
    launchctl bootout gui/\$(id -u)/$JOB 2>/dev/null || true
    launchctl bootstrap gui/\$(id -u) '$REMOTE_AGENTS/$JOB.plist'
    launchctl kickstart -k gui/\$(id -u)/$JOB 2>/dev/null || true
    echo '  已加载 $JOB'"; then
    say "  已加载 $JOB"
  else
    say "  !! bootstrap 失败(中枢多半没有登录中的 GUI 会话, SSH 会话里 gui 域不可用)"
    say "  !! 需要人工在 unit-mac-03 上执行:"
    say "     launchctl bootstrap gui/\$(id -u) $REMOTE_AGENTS/$JOB.plist"
    say "     launchctl kickstart -k gui/\$(id -u)/$JOB"
    hr
    exit 1
  fi
else
  say "  跳过 launchd 安装(--no-launchd)"
fi

hr
say "完成。"
say "验证: ssh $HOST 'launchctl print gui/\$(id -u)/$JOB | head -20'"
say "      ssh $HOST 'lms ps'"
say "      ssh $HOST 'tail -20 $REMOTE_HOME/.local/share/fleet-ops/lmstudio-resident-guard.log'"
say "      ssh $HOST 'curl -s --noproxy \"*\" http://127.0.0.1:1234/v1/models'"
