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
#   默认      同步文件 + 装/刷 launchd 作业 + 收敛中枢 crontab
#
# ⚠ 2026-12-10(台账 §0.54): 中枢的 crontab 也纳入**声明化**管辖。
#   · 真源 = config/hub-crontab.toml(仓里)⇒ ⇒ 实机 crontab 只是部署产物。
#   · --check 模式对账(两个方向: 声明了却没了 / 在跑却没主人)⇒ ⇒ 退出码 1 = 有漂移。
#   · push 模式按清单收敛(工具自己先备份 ⇒ ⇒ 可回滚; 幂等 ⇒ ⇒ 已是清单形态就一行不动)。
#   · --no-crontab 可跳过这一步(万一不想动 crontab)。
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
# ⚠⚠ 2026-12-09(裁决 B: 形状纠正权归策略读取层): 中枢上还要装 **local-ops 的
#   lms-resident 作业** —— 它负责「在位但形状与策略不符 ⇒ 按策略纠正」。
#   ⚠ 它的 plist 真源在**中枢上的 local-ops 仓**里 ⇒ 本脚本从那里取,
#     本仓**不留副本**(留副本 = 第二份真源 = 又一次口径分裂)。
#   ⚠ 中枢上 local-ops 若落后 ⇒ 那个仓里就没这个 plist ⇒ 前置检查会明确报错。
#
# ⚠⚠⚠ **幂等契约**(两个作业 + 文件下发, 同一套口径):
#   · plist 内容与已装的一致、且作业已加载 ⇒ **完全不动**(不重装、不 kickstart)
#     ⇒ ⇒ 连跑两次, 第二次一定无副作用, 也不会打断正在跑的一轮
#        (lms-resident 一次 load 可能几十秒);
#     ⇒ 内容变了、或作业没加载 ⇒ 才 bootout + bootstrap。
#   · **文件层同口径**: 目标文件内容与已装的一致 ⇒ **不 scp、不写盘、不留 .bak**
#     ⇒ ⇒ 连跑两次的第二个 run 在文件层也是零副作用(mtime 不变、.bak 不增)。
# ⚠ 远端的 /tmp 暂存区(REMOTE_STAGE / FILES 的 tmp)每次跑完都会清掉
#   ⇒ 它不属于「安装产物」, 不参与幂等口径。
#
# ⚠ 本脚本**不会**执行 lms load / 任何模型动作: 载入由中枢上的守护脚本负责。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$REPO_ROOT/hosts/unit-mac-03"
HOST="unit-mac-03"
JOB="com.fleetops.lmstudio-resident-guard"
MODE="push"
LOAD_LAUNCHD=1
LOAD_CRONTAB=1
TS="$(date +%Y%m%d-%H%M%S)"
# ⚠ 中枢上**仓**的位置(相对中枢的 $HOME)—— crontab 声明化的清单与工具都在那儿。
#   ⚠ 可用环境变量覆盖(不同机器的仓路径不一样)⇒ ⇒ 不写死。
REMOTE_REPO_REL="${REMOTE_REPO_REL:-Project/fleet-ops}"
# ⚠ 中枢上 local-ops 仓的位置(相对中枢的 $HOME) —— 策略真源就在它下面。
LMS_POLICY_REL="${LMS_POLICY_REL:-local-ops/config/lms_identifiers.toml}"
GENERATOR="$REPO_ROOT/scripts/sync_lms_policy.py"

# ⚠⚠ 2026-12-09(裁决 B: 形状纠正权归策略读取层): 中枢还要装 **local-ops 的
#   lms-resident 作业** —— 它负责「在位但形状与策略不符 ⇒ 按策略纠正」。
#   ⚠⚠ 它的 plist **不在本仓** ⇒ 真源在**中枢上的 local-ops 仓**里
#   ⇒ ⇒ 本脚本从那里取, **不在本仓留副本**(留副本 = 第二份真源 = 又一次口径分裂)。
#   ⚠ 中枢上 local-ops 的版本落后 ⇒ 中枢的 local-ops 仓里就没有这个 plist
#   ⇒ ⇒ 前置检查会明确报出来(不许假成功)。
LMS_RESIDENT_JOB="com.local.lms-resident"
LMS_RESIDENT_PLIST_REL="${LMS_RESIDENT_PLIST_REL:-local-ops/launchd/unit-mac-03/com.local.lms-resident.plist}"
LMS_RESIDENT_SERVICES_REL="${LMS_RESIDENT_SERVICES_REL:-local-ops/config/aictl/lms-resident.unit-mac-03.yaml}"

# ⚠⚠ 2026-12-09: 自然漂移的「成对证据」采集作业。
#   §0.23 的遗留项要「等下一次自然漂移时看 shape_drift 与纠正动作是否成对出现」
#   ⇒ ⇒ 自然漂移没有固定时刻 ⇒ ⇒ 必须无人值守地持续采集
#   ⇒ ⇒ 本作业只读两个日志 + 只写自己的证据文件 ⇒ ⇒ 零生产风险。
DRIFT_PAIR_JOB="com.fleetops.lm-drift-pair"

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
    --no-crontab) LOAD_CRONTAB=0; shift ;;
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
REMOTE_REPO="$REMOTE_HOME/$REMOTE_REPO_REL"

FILES=(
  "bin/lmstudio-resident-guard.sh|$REMOTE_BIN/lmstudio-resident-guard.sh"
  "bin/lm-drift-pair.py|$REMOTE_BIN/lm-drift-pair.py"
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
  # ⚠ local-ops 的 lms-resident 作业(形状纠正方): 它的 plist 真源在**中枢的 local-ops 仓**里
  #   ⇒ 两端的 sha 都在中枢上取 ⇒ 这一段是**只读**的。
  lms_res_src_sha="$(ssh_cmd "if [ -f '$REMOTE_HOME/$LMS_RESIDENT_PLIST_REL' ]; then shasum -a 256 '$REMOTE_HOME/$LMS_RESIDENT_PLIST_REL' | awk '{print \$1}'; else echo -; fi")"
  lms_res_dst_sha="$(remote_sha "$REMOTE_AGENTS/$LMS_RESIDENT_JOB.plist")"
  if [ "$lms_res_src_sha" = "-" ]; then
    say "  MISSING $LMS_RESIDENT_PLIST_REL  (中枢的 local-ops 仓里还没有这个 plist)"
    drift=1
  elif [ "$lms_res_src_sha" = "$lms_res_dst_sha" ]; then
    say "  OK      $LMS_RESIDENT_JOB.plist"
  else
    say "  DRIFT   $LMS_RESIDENT_JOB.plist   源 ${lms_res_src_sha:0:12}  已装 ${lms_res_dst_sha:0:12}"
    drift=1
  fi
  if ssh_cmd "launchctl print gui/\$(id -u)/$LMS_RESIDENT_JOB >/dev/null 2>&1"; then
    say "  LOADED  $LMS_RESIDENT_JOB"
  else
    say "  ABSENT  $LMS_RESIDENT_JOB  (launchd 作业未加载)"
    drift=1
  fi
  # ⚠ 中枢 crontab 的声明化对账(台账 §0.54): 清单(config/hub-crontab.toml) ↔ 实机。
  #   ⇒ ⇒ **两个方向**都报: 声明了却没了(= 那条作业已经死了) / 在跑却没主人(= 没人管它)。
  #   ⇒ ⇒ 这正是「中枢 crontab 曾有 4 条完全没人管」的治法。
  say "crontab 声明化对账  (config/hub-crontab.toml ↔ 实机)"
  if ssh_cmd "test -f '$REMOTE_REPO/tools/hub_crontab.py'"; then
    crontab_rc=0
    crontab_out="$(ssh_cmd "set -e
cd '$REMOTE_REPO'
$REMOTE_PY_SNIPPET
exec \"\$PY\" -B tools/hub_crontab.py --check" 2>&1)" || crontab_rc=$?
    printf '%s\n' "$crontab_out" | sed 's/^/    /'
    if [ "$crontab_rc" = "1" ]; then
      say "  DRIFT   中枢 crontab 与清单不一致"
      drift=1
    elif [ "$crontab_rc" != "0" ]; then
      say "  ERROR   对账器返回 $crontab_rc (2 = 不可判定: 清单或 crontab 读不到)"
      drift=1
    else
      say "  OK      中枢 crontab 与清单一致"
    fi
  else
    say "  MISSING 中枢的仓里还没有 tools/hub_crontab.py ⇒ ⇒ 先在中枢上同步仓(git pull)"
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
# ⚠⚠ 幂等口径(与两个 launchd 作业同一套): **内容与已装的一致 ⇒ 完全不动**
#   ⇒ 不 scp、不写盘、不产生 .bak ⇒ 连跑两次的第二个 run 在**文件层**也是零副作用
#   (mtime 不变、.bak 不增)⇒ 而不只是「作业没被重装」。
for pair in "${FILES[@]}"; do
  rel="${pair%%|*}"; dst="${pair#*|}"
  src="$SRC/$rel"
  [ -f "$src" ] || { say "  跳过(仓库里没有): $rel"; continue; }
  local_sha="$(shasum -a 256 "$src" | awk '{print $1}')"
  cur_sha="$(remote_sha "$dst")"
  if [ "$cur_sha" = "$local_sha" ]; then
    say "  已一致 ⇒ 不写(幂等)  $dst"
    continue
  fi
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
# ⚠ 幂等: 生成结果与已装的一致 ⇒ 不写盘、不留 .bak(同上面的口径)。
conf_stage_sha="$(ssh_cmd "shasum -a 256 '$REMOTE_CONF_STAGE' | awk '{print \$1}'")"
conf_cur_sha="$(remote_sha "$REMOTE_CONF_FILE")"
if [ "$conf_stage_sha" = "$conf_cur_sha" ]; then
  say "  已一致 ⇒ 不写(幂等)  $REMOTE_CONF_FILE"
  ssh_cmd "rm -rf '$REMOTE_STAGE'"
else
  ssh_cmd "set -e
  mkdir -p \"\$(dirname '$REMOTE_CONF_FILE')\"
  if [ -f '$REMOTE_CONF_FILE' ]; then cp -p '$REMOTE_CONF_FILE' '$REMOTE_CONF_FILE.bak-$TS'; fi
  cat '$REMOTE_CONF_STAGE' > '$REMOTE_CONF_FILE'
  chmod 644 '$REMOTE_CONF_FILE'
  rm -rf '$REMOTE_STAGE'
  echo ok"
  say "  写入 $REMOTE_CONF_FILE"
fi

# ---------- launchd 作业 ----------
if [ "$LOAD_LAUNCHD" = 1 ]; then
  say "安装 launchd 作业"
  ssh_cmd "mkdir -p '$REMOTE_AGENTS' '$REMOTE_HOME/Library/Logs/fleet-ops'"

  rendered="/tmp/$JOB.plist"
  sed -e "s|__HOME__|$REMOTE_HOME|g" -e "s|__USER__|$(id -un)|g" \
      "$SRC/launchd/$JOB.plist" > "$rendered"
  # ⚠⚠ 幂等口径(与下面 local-ops 作业同一套): **渲染结果与已装的一致、且作业已加载
  #   ⇒ 完全不动** ⇒ 连续跑两次本脚本, 第二次一定不重装、不打断正在跑的一轮。
  guard_new_sha="$(shasum -a 256 "$rendered" | awk '{print $1}')"
  guard_cur_sha="$(remote_sha "$REMOTE_AGENTS/$JOB.plist")"
  # ⚠⚠⚠ .bak 语义: **只在内容真的变了时才留旧版**。
  #   「内容一致、只是作业没加载」⇒ 重装但不留 .bak(否则每次补加载都堆一个内容相同的 .bak)。
  if [ "$guard_new_sha" = "$guard_cur_sha" ]; then guard_changed=0; else guard_changed=1; fi
  if [ "$guard_new_sha" = "$guard_cur_sha" ] \
     && ssh_cmd "launchctl print gui/\$(id -u)/$JOB >/dev/null 2>&1"; then
    say "  已一致且已加载 ⇒ 不动(幂等)"
    rm -f "$rendered"
  else
    # ⚠⚠⚠ 内容没变 ⇒ **不重写 plist**(已在正确位置, 重写只会白改 mtime)
    #   ⇒ 只做 bootout + bootstrap 把作业装回去 ⇒ 连 mtime 都不动。
    if [ "$guard_changed" = 1 ]; then
      scp -q -o BatchMode=yes -o ConnectTimeout=20 "$rendered" "$HOST:/tmp/$JOB.plist"
      rm -f "$rendered"
    else
      rm -f "$rendered"
    fi

    if ssh_cmd "set -e
      if [ '$guard_changed' = 1 ]; then
        if [ -f '$REMOTE_AGENTS/$JOB.plist' ]; then cp -p '$REMOTE_AGENTS/$JOB.plist' '$REMOTE_AGENTS/$JOB.plist.bak-$TS'; fi
        cp /tmp/$JOB.plist '$REMOTE_AGENTS/$JOB.plist'
        rm -f /tmp/$JOB.plist
      fi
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
  fi
else
  say "  跳过 launchd 安装(--no-launchd)"
fi

# ---------- 自然漂移的「成对证据」采集作业 ----------
# ⚠⚠ 2026-12-09: 自然漂移**没有固定时刻** ⇒ ⇒ 人盯着不现实 ⇒ ⇒ 必须无人值守采集。
#   这个作业只读两个日志 + 只写自己的证据文件 ⇒ ⇒ 零生产风险。
#   ⚠ 幂等口径与上面两个作业**同一套**: plist 一致且已加载 ⇒ 完全不动。
if [ "$LOAD_LAUNCHD" = 1 ]; then
  say "安装采集作业 $DRIFT_PAIR_JOB"
  drift_rendered="/tmp/$DRIFT_PAIR_JOB.plist"
  sed -e "s|__HOME__|$REMOTE_HOME|g" -e "s|__USER__|$(id -un)|g" \
      "$SRC/launchd/$DRIFT_PAIR_JOB.plist" > "$drift_rendered"
  drift_new_sha="$(shasum -a 256 "$drift_rendered" | awk '{print $1}')"
  drift_cur_sha="$(remote_sha "$REMOTE_AGENTS/$DRIFT_PAIR_JOB.plist")"
  if [ "$drift_new_sha" = "$drift_cur_sha" ]; then drift_changed=0; else drift_changed=1; fi
  if [ "$drift_new_sha" = "$drift_cur_sha" ] \
     && ssh_cmd "launchctl print gui/\$(id -u)/$DRIFT_PAIR_JOB >/dev/null 2>&1"; then
    say "  已一致且已加载 ⇒ 不动(幂等)"
    rm -f "$drift_rendered"
  else
    if [ "$drift_changed" = 1 ]; then
      scp -q -o BatchMode=yes -o ConnectTimeout=20 "$drift_rendered" "$HOST:/tmp/$DRIFT_PAIR_JOB.plist"
      rm -f "$drift_rendered"
    else
      rm -f "$drift_rendered"
    fi
    if ssh_cmd "set -e
      if [ '$drift_changed' = 1 ]; then
        if [ -f '$REMOTE_AGENTS/$DRIFT_PAIR_JOB.plist' ]; then cp -p '$REMOTE_AGENTS/$DRIFT_PAIR_JOB.plist' '$REMOTE_AGENTS/$DRIFT_PAIR_JOB.plist.bak-$TS'; fi
        cp /tmp/$DRIFT_PAIR_JOB.plist '$REMOTE_AGENTS/$DRIFT_PAIR_JOB.plist'
        rm -f /tmp/$DRIFT_PAIR_JOB.plist
      fi
      launchctl bootout gui/\$(id -u)/$DRIFT_PAIR_JOB 2>/dev/null || true
      launchctl bootstrap gui/\$(id -u) '$REMOTE_AGENTS/$DRIFT_PAIR_JOB.plist'
      echo ok"; then
      say "  已加载 $DRIFT_PAIR_JOB"
    else
      say "  !! bootstrap 失败(中枢多半没有登录中的 GUI 会话)"
      say "  !! 需要人工在 unit-mac-03 上执行:"
      say "     launchctl bootstrap gui/\$(id -u) $REMOTE_AGENTS/$DRIFT_PAIR_JOB.plist"
      hr
      exit 1
    fi
  fi
fi

# ---------- local-ops 的 lms-resident 作业(形状纠正方) ----------
# ⚠⚠ 幂等口径: **plist 内容与已装的一致、且作业已加载 ⇒ 完全不动**
#   ⇒ 重复执行不打断正在跑的一轮(它一次 load 可能几十秒)⇒ 也不制造任何额外动作。
#   ⇒ 内容变了 / 作业没加载 ⇒ 才 bootout + bootstrap。
# ⚠⚠⚠ 这也是 resident-guard 那段与这段的**共同口径**: 内容没变就不重装
#   ⇒ ⇒ 连续跑两次本脚本, 第二次一定是「不动」。
if [ "$LOAD_LAUNCHD" = 1 ]; then
  say "安装 local-ops 作业 $LMS_RESIDENT_JOB"
  lms_res_src="$REMOTE_HOME/$LMS_RESIDENT_PLIST_REL"
  lms_res_services="$REMOTE_HOME/$LMS_RESIDENT_SERVICES_REL"
  # ⚠ 前置检查: 两个文件都得在中枢的 local-ops 仓里(它才是真源)⇒ 缺了就明确报错。
  if ! ssh_cmd "test -f '$lms_res_src' && test -f '$lms_res_services'"; then
    say "  !! 中枢的 local-ops 仓里缺东西(它才是这两个文件的真源):"
    say "     $LMS_RESIDENT_PLIST_REL"
    say "     $LMS_RESIDENT_SERVICES_REL"
    say "  !! ⇒ 先在中枢上同步 local-ops, 再重跑本脚本"
    hr
    exit 1
  fi
  lms_res_new_sha="$(ssh_cmd "shasum -a 256 '$lms_res_src' | awk '{print \$1}'")"
  lms_res_cur_sha="$(remote_sha "$REMOTE_AGENTS/$LMS_RESIDENT_JOB.plist")"
  # ⚠⚠⚠ .bak 语义与上面一致: **只在内容真的变了时才留旧版**。
  if [ "$lms_res_new_sha" = "$lms_res_cur_sha" ]; then lms_res_changed=0; else lms_res_changed=1; fi
  if [ "$lms_res_new_sha" = "$lms_res_cur_sha" ] \
     && ssh_cmd "launchctl print gui/\$(id -u)/$LMS_RESIDENT_JOB >/dev/null 2>&1"; then
    say "  已一致且已加载 ⇒ 不动(幂等)"
  else
    if ssh_cmd "set -e
      mkdir -p '$REMOTE_AGENTS'
      if [ '$lms_res_changed' = 1 ]; then
        if [ -f '$REMOTE_AGENTS/$LMS_RESIDENT_JOB.plist' ]; then cp -p '$REMOTE_AGENTS/$LMS_RESIDENT_JOB.plist' '$REMOTE_AGENTS/$LMS_RESIDENT_JOB.plist.bak-$TS'; fi
        cat '$lms_res_src' > '$REMOTE_AGENTS/$LMS_RESIDENT_JOB.plist'
        chmod 644 '$REMOTE_AGENTS/$LMS_RESIDENT_JOB.plist'
      fi
      launchctl bootout gui/\$(id -u)/$LMS_RESIDENT_JOB 2>/dev/null || true
      launchctl bootstrap gui/\$(id -u) '$REMOTE_AGENTS/$LMS_RESIDENT_JOB.plist'
      echo ok"; then
      say "  写入并加载 $LMS_RESIDENT_JOB"
    else
      say "  !! bootstrap 失败(中枢多半没有登录中的 GUI 会话, SSH 会话里 gui 域不可用)"
      say "  !! 需要人工在 unit-mac-03 上执行:"
      say "     launchctl bootstrap gui/\$(id -u) $REMOTE_AGENTS/$LMS_RESIDENT_JOB.plist"
      hr
      exit 1
    fi
  fi
else
  say "  跳过 local-ops 作业安装(--no-launchd)"
fi

# ---------- 中枢 crontab 的声明化收敛(台账 §0.54) ----------
# ⚠ 装之前**先备份**(工具自己做的: ~/Library/Logs/fleet-ops/crontab.bak-<ts>)⇒ ⇒ 可回滚。
# ⚠ 幂等: 已是清单形态 ⇒ ⇒ 一行不动 ⇒ ⇒ 2026-12-10 实测是**零副作用**。
# ⚠ 只增不减: 清单外的行(PATH= 那些、别人加的)**原样保留**⇒ ⇒ 不接管别人的行。
if [ "$LOAD_CRONTAB" = 1 ]; then
  say "收敛中枢 crontab (config/hub-crontab.toml)"
  if ssh_cmd "test -f '$REMOTE_REPO/tools/hub_crontab.py'"; then
    if ssh_cmd "set -e
cd '$REMOTE_REPO'
$REMOTE_PY_SNIPPET
exec \"\$PY\" -B tools/hub_crontab.py --install"; then
      say "  已收敛(已是清单形态 ⇒ ⇒ 一行不动)"
    else
      say "  !! crontab 收敛失败 ⇒ ⇒ 备份在 ~/Library/Logs/fleet-ops/crontab.bak-<ts>"
      say "  !! ⇒ ⇒ 先在中枢上查: python3 -B tools/hub_crontab.py --check"
      hr
      exit 1
    fi
  else
    say "  !! 中枢的仓里还没有 tools/hub_crontab.py ⇒ ⇒ 先在中枢上同步仓(git pull)再重跑"
    hr
    exit 1
  fi
else
  say "  跳过 crontab 收敛(--no-crontab)"
fi

hr
say "完成。"
say "验证: ssh $HOST 'launchctl print gui/\$(id -u)/$JOB | head -20'"
say "      ssh $HOST 'launchctl print gui/\$(id -u)/$LMS_RESIDENT_JOB | head -20'"
say "      ssh $HOST 'lms ps'"
say "      ssh $HOST 'tail -20 $REMOTE_HOME/.local/share/fleet-ops/lmstudio-resident-guard.log'"
say "      ssh $HOST 'tail -5 $REMOTE_HOME/.local/log/lms-resident.log'"
say "      ssh $HOST 'curl -s --noproxy \"*\" http://127.0.0.1:1234/v1/models'"
