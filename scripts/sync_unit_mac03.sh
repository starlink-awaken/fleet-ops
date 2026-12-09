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
# ⚠ 2026-12-08 口径裁决: **模型策略的真源收在 local-ops 仓**
#   (`config/lms_identifiers.toml`)。push 模式因此多一步:
#   **先从中枢上的 local-ops 真源生成 conf 的 IDENTIFIER / CONTEXT, 再下发**。
#   生成失败 ⇒ 明确报错并以非 0 退出(不许假成功, 更不许带着没生成的 conf 继续下发)。
#   ⇒ 落盘的 conf = fleet-ops 侧的字段(来自仓里) + 策略侧的字段(来自中枢上的真源)。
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
# ⚠ 中枢上 local-ops 仓的位置(相对中枢的 $HOME) —— 策略真源就在它下面。
LMS_POLICY_REL="${LMS_POLICY_REL:-local-ops/config/lms_identifiers.toml}"
GENERATOR="$REPO_ROOT/scripts/sync_lms_policy.py"

# ⚠ 远端 python 必须能 import tomllib(3.11+)。中枢的 /usr/bin/python3 是 3.9 ⇒ 没有 tomllib,
#   直接用 command -v python3 会让脚本在中枢上解析不了策略表。逐个候选实测, 不猜。
# ⚠ 2026-12-09 加固: 候选表**不再硬编码单一小版本** ⇒ 逐个探测 homebrew 前缀下的
#   python3 与 python3.11–3.16 ⇒ 中枢当前有 3.12/3.13/3.14/3.15 四个, 将来只装一个也能用
#   (原先只列 3.13 ⇒ brew 清理掉 3.13 就会硬失败)。
# ⚠⚠ 候选表里**不许用 glob**: 远端默认 shell 是 **zsh** ⇒ zsh 对"无匹配"的 glob 直接
#   报 "no matches found" 并中断整个 for ⇒ 实测 2026-12-09 部署就是这样失败的
#   ⇒ 改成显式枚举(每个候选仍是实测 import tomllib, 不猜)。
# ⚠ 这段是**在远端展开**的 ⇒ 必须保持字面量(不本地展开 $PY / $cand)。
# shellcheck disable=SC2016
REMOTE_PY_SNIPPET='PY=""
for cand in "$(command -v python3 || true)" /opt/homebrew/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3.11 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.14 /opt/homebrew/bin/python3.15 /opt/homebrew/bin/python3.16 /usr/local/bin/python3.11 /usr/local/bin/python3.12 /usr/local/bin/python3.13 /usr/local/bin/python3.14 /usr/local/bin/python3.15 /usr/local/bin/python3.16; do
  [ -n "$cand" ] && [ -x "$cand" ] || continue
  if "$cand" -c "import tomllib" >/dev/null 2>&1; then PY="$cand"; break; fi
done
[ -n "$PY" ] || { echo "找不到带 tomllib 的 python3(3.11+)" >&2; exit 2; }
'

while [ $# -gt 0 ]; do
  case "$1" in
    --check)      MODE="check"; shift ;;
    --push)       MODE="push"; shift ;;
    --host)       HOST="$2"; shift 2 ;;
    --policy-rel) LMS_POLICY_REL="$2"; shift 2 ;;
    --no-launchd) LOAD_LAUNCHD=0; shift ;;
    -h|--help)    sed -n '2,25p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [ ! -d "$SRC" ]; then
  echo "找不到仓库副本: $SRC" >&2
  exit 2
fi
if [ ! -f "$GENERATOR" ]; then
  echo "找不到策略生成脚本: $GENERATOR" >&2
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
)

# ⚠ conf 不在上面这个列表里: 它要先按**中枢上的 local-ops 真源**生成(见 push 模式第一步),
#   生成结果才是要落盘的那一份 ⇒ 不能直接把仓里的副本推上去覆盖。
REMOTE_CONF_FILE="$REMOTE_CONF/lmstudio-resident-models.conf"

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
  # conf: 远端落盘的是**按中枢上的 local-ops 真源生成**的结果 ⇒ 与仓里那份
  #   (镜像口径)比 sha; 不一致 = 镜像/仓里的 conf 与真源漂移了, 需要收敛。
  conf_rel="conf/lmstudio-resident-models.conf"
  local_sha="$(shasum -a 256 "$SRC/$conf_rel" | awk '{print $1}')"
  rem_sha="$(remote_sha "$REMOTE_CONF_FILE")"
  if [ "$rem_sha" = "$local_sha" ]; then
    say "  OK      $conf_rel"
  else
    say "  DRIFT   $conf_rel   本地 ${local_sha:0:12}  远端 ${rem_sha:0:12}"
    drift=1
  fi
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

# ---------- 第一步: 从中枢上的 local-ops 真源生成 conf ----------
# ⚠ 真源 = 中枢上 local-ops 仓的策略表(默认 ~/local-ops/config/lms_identifiers.toml)。
#   生成失败 ⇒ 立即报错退出(不许假成功, 也不许带着没生成的 conf 继续下发)。
REMOTE_STAGE="/tmp/.fo-m03-sync-$TS"
REMOTE_CONF_STAGE="$REMOTE_STAGE/lmstudio-resident-models.conf"
REMOTE_POLICY="$REMOTE_HOME/$LMS_POLICY_REL"

say "生成 conf: 真源 $REMOTE_POLICY"
ssh_cmd "rm -rf '$REMOTE_STAGE' && mkdir -p '$REMOTE_STAGE'"
scp -q -o BatchMode=yes -o ConnectTimeout=20 "$SRC/conf/lmstudio-resident-models.conf" "$HOST:$REMOTE_CONF_STAGE"
scp -q -o BatchMode=yes -o ConnectTimeout=20 "$GENERATOR" "$HOST:$REMOTE_STAGE/sync_lms_policy.py"

if ssh_cmd "set -e
$REMOTE_PY_SNIPPET
\"\$PY\" '$REMOTE_STAGE/sync_lms_policy.py' --policy '$REMOTE_POLICY' --conf '$REMOTE_CONF_STAGE' --write"; then
  say "  已按真源生成 conf"
else
  say "  !! 生成 conf 失败(真源: $REMOTE_POLICY)"
  say "  !! 中枢上的 local-ops 策略必须存在, 且每个模型都要有 context 字段"
  say "  !! (旧的扁平 [identifiers] 写法只有 identifier ⇒ 生成不了 context)"
  hr
  exit 1
fi

# ---------- 第二步: 下发文件 ----------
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

# conf: 落盘的是**生成结果**(仓里的副本只是 fleet-ops 侧字段的来源)
ssh_cmd "set -e
  mkdir -p \"\$(dirname '$REMOTE_CONF_FILE')\"
  if [ -f '$REMOTE_CONF_FILE' ]; then cp -p '$REMOTE_CONF_FILE' '$REMOTE_CONF_FILE.bak-$TS'; fi
  cat '$REMOTE_CONF_STAGE' > '$REMOTE_CONF_FILE'
  chmod 644 '$REMOTE_CONF_FILE'
  rm -rf '$REMOTE_STAGE'
  echo ok"
say "  写入 $REMOTE_CONF_FILE"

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
