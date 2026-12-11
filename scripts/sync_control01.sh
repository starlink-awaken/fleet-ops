#!/usr/bin/env bash
# sync_control01.sh -- 把 control-01(mini-home-01)的**仓副本**收敛到远端真源,
#                      并把「仓同步作业」装进 ~/Library/LaunchAgents。
#
# 为什么需要它(2026-12-11 实测根因, 台账 §0.81):
#   control-01 的仓副本停在 `41fedbe`(2026-12-03)⇒ ⇒ 比 origin/main **落后 343 个提交**
#   ⇒ ⇒ 它生成的 `generated/ssh_config.fleet` 里 studio-01 还指着**改址前的旧 IP**
#   (100.74.244.58)⇒ ⇒ 「Studio 配置归档备份」连续 6 天空窗(备份 rsync 到一个
#   不再存在的地址 ⇒ 超时 ⇒ 没有产物 ⇒ 没有告警)。
#   ⇒ ⇒ 根因是**这台机器的仓副本根本没有同步机制** ⇒ ⇒ 手工 pull 只能解一时。
#
# 体例与 scripts/sync_unit_mac03.sh / scripts/sync_omlx_volume.sh 一致:
#   --check   只比对漂移, 不写任何东西(退出码 1 = 有漂移)
#   默认      收敛仓副本 + 装/刷 launchd 作业
#
# ⚠⚠⚠ **它绝不覆盖在途改动**(这是本脚本唯一重要的性质):
#   收敛**不走**裸 `git pull` / `git reset --hard` ⇒ ⇒ 走仓内的 `tools/sync-fleet-repo.sh`
#   ⇒ ⇒ 那条同步器对每个脏路径做三方判定:
#       已在上游 / 只是上游旧版本 / 派生产物 ⇒ ⇒ 可丢;
#       其余 ⇒ ⇒ **真·在途** ⇒ ⇒ **阻断**(退出码 2)⇒ ⇒ 文件逐字节留在原地。
#   ⇒ ⇒ 所以本脚本在「有真·在途改动」时会**明确失败并说明是谁**, 而不是替人做决定。
#   ⇒ ⇒ 写前备份(tar + sha256 + patch + git 分支)由同步器负责 ⇒ ⇒ 可回滚。
#
# ⚠ 装作业的**幂等口径**与 scripts/sync_unit_mac03.sh 同一套:
#   · plist 渲染结果与已装的一致、且作业已加载 ⇒ ⇒ **完全不动**(不重装、不 kickstart)
#   · 内容变了、或作业没加载 ⇒ ⇒ 才 bootout + bootstrap。
#   ⇒ ⇒ 连跑两次, 第二次一定零副作用。
#
# ⚠ 本脚本**不需要 sudo**: 落点是用户域 LaunchAgent(~/Library/LaunchAgents),
#   launchctl bootstrap gui/$(id -u) 在用户自己的 GUI 域里操作。
#   ⚠ 但 SSH 会话里 gui 域可能不可用 ⇒ ⇒ 装不上时明确报出需要人工执行的那条命令,
#     并以非 0 退出 —— 不假装成功。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOST="control-01"
JOB="com.fleetops.sync-fleet-repo"
MODE="push"
TS="$(date +%Y%m%d-%H%M%S)"
# ⚠ control-01 上**仓**的位置(相对它的 $HOME)⇒ ⇒ 仓里就有同步器与作业模板 ⇒ ⇒
#   目标机从**自己的仓副本**取真源(仓 = 真源, 机 = 部署产物)⇒ ⇒ 不另留第二份。
REMOTE_REPO_REL="${REMOTE_REPO_REL:-Project/fleet-ops}"
ENGINE_REL="tools/sync-fleet-repo.sh"
PLIST_REL="hosts/control-01/launchd/$JOB.plist"

while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE="check"; shift ;;
    --push)  MODE="push";  shift ;;
    --host)  HOST="$2"; shift 2 ;;
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

say() { printf '%s\n' "$*"; }
hr()  { printf '%s\n' "------------------------------------------------------------"; }

ssh_cmd() { ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" "$@"; }

remote_sha() {
  ssh_cmd "if [ -f '$1' ]; then shasum -a 256 '$1' | awk '{print \$1}'; else echo -; fi"
}

# ⚠ $HOME 必须在远端展开 ⇒ ⇒ 这里用单引号(本地不展开)。
# ⚠ $HOME 必须在**远端**展开 ⇒ ⇒ 单引号是刻意的(本地不展开)
# shellcheck disable=SC2016
REMOTE_HOME="$(ssh_cmd 'echo $HOME' | tail -n 1)"
if [ -z "$REMOTE_HOME" ]; then
  say "!! 连不上 $HOST(取不到远端 HOME) -- 先确认 ssh 别名与连通性"
  exit 2
fi
REMOTE_REPO="$REMOTE_HOME/$REMOTE_REPO_REL"
REMOTE_AGENTS="$REMOTE_HOME/Library/LaunchAgents"

# ---------- check 模式: 只读对账 ----------
if [ "$MODE" = "check" ]; then
  drift=0
  say "漂移检查: $HOST  vs  origin/main"
  hr
  if ! ssh_cmd "test -d '$REMOTE_REPO/.git'"; then
    say "  MISSING  仓副本不存在: $REMOTE_REPO"
    drift=1
  else
    # ⚠ 取**远端真实** main 的 sha ⇒ ⇒ 只读口径(ls-remote 不写任何本地引用)⇒ ⇒
    #   不依赖目标机上那个可能已经腐掉的 origin/main 引用。
    remote_main="$(ssh_cmd "cd '$REMOTE_REPO' && git ls-remote origin refs/heads/main 2>/dev/null | cut -c1-40" | tr -d '\n')"
    if [ -z "$remote_main" ]; then
      # 拿不到就退回「远端仓里的 origin/main 引用」—— 仍比 HEAD 与引用是否一致
      remote_main="$(ssh_cmd "cd '$REMOTE_REPO' && git rev-parse origin/main 2>/dev/null" | tr -d '\n')"
      say "  WARN     取不到远端真实 main(退回比本地 origin/main 引用)"
    fi
    local_head="$(ssh_cmd "cd '$REMOTE_REPO' && git rev-parse HEAD 2>/dev/null" | tr -d '\n')"
    behind="$(ssh_cmd "cd '$REMOTE_REPO' && git rev-list --count HEAD..origin/main 2>/dev/null" | tr -d '\n')"
    ahead="$(ssh_cmd "cd '$REMOTE_REPO' && git rev-list --count origin/main..HEAD 2>/dev/null" | tr -d '\n')"
    if [ -n "$remote_main" ] && [ "$local_head" = "$remote_main" ]; then
      say "  OK       仓副本 == origin/main (${local_head:0:12})"
    else
      say "  DRIFT    仓副本落后 $behind 个提交 / ahead $ahead  (HEAD=${local_head:0:12} 远端=${remote_main:0:12})"
      drift=1
    fi
    # ⚠ 派生工件与清单同源吗? ⇒ ⇒ 这正是「ssh 别名指向旧 IP」的判据。
    # ⚠⚠⚥ 必须用**带 tomllib 的解释器**: 目标机的 /usr/bin/python3 与裸 python3 都是 3.9
    #   ⇒ ⇒ 没有 tomllib ⇒ ⇒ inventory_gen.py 直接 ModuleNotFoundError
    #   ⇒ ⇒ 而那会被误读成「派生工件不同源」(实测 2026-12-11: 裸 python3 跑出来的正是假告警)。
    # ⇒ ⇒ 所以先探解释器; 探不到 ⇒ ⇒ 报「不可判」(§0.31 口径: 读不到 ≠ 没有)⇒ ⇒ 仍算漂移
    #   (巡检不许在「判不了」时假装没事 ⇒⇒ 不可判 ⇒⇒ 必须有人来看)。
    remote_py="$(ssh_cmd "for c in /opt/homebrew/bin/python3 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /usr/local/bin/python3 python3; do command -v \$c >/dev/null 2>&1 && \$c -c 'import tomllib' >/dev/null 2>&1 && echo \$c && break; done" | tr -d '\n')"
    if [ -z "$remote_py" ]; then
      say "  WARN     目标机上没有带 tomllib 的 python3 ⇒ ⇒ 判不了派生工件是否同源(不可判)"
      drift=1
    elif ssh_cmd "cd '$REMOTE_REPO' && '$remote_py' -B tools/inventory_gen.py --check >/dev/null 2>&1"; then
      say "  OK       派生工件与清单同源"
    else
      say "  DRIFT    派生工件与清单不同源 ⇒ ⇒ ssh 别名可能指向旧地址"
      drift=1
    fi
  fi
  # launchd 作业装了没
  if ssh_cmd "launchctl print gui/\$(id -u)/$JOB >/dev/null 2>&1"; then
    say "  LOADED   $JOB"
  else
    say "  MISSING  $JOB 未加载"
    drift=1
  fi
  # ⚠⚠⚥ ssh 生成段**是不是真的生效**(台账 §0.82 的教训):
  #   Include 落在 Host 块内部 ⇒⇒ 它自己的 Host 段**整段静默失效** ⇒⇒ 不报错
  #   ⇒⇒ 只看「ssh -G 有结果」会以为正常 ⇒⇒ 必须问 ssh 自己:
  #   「解析出来的 hostname == 生成段声明的 HostName 吗?」
  #   ⚠ 这个检查在**目标机上**跑(它要看目标机的 ~/.ssh/config 与 known_hosts)。
  #   ⚠ 工具读不到 ⇒⇒ 不可判 ⇒⇒ 也算漂移(不许假装没事)。
  if ssh_cmd "test -f '$REMOTE_REPO/tools/ssh_config_check.py'"; then
    if ssh_cmd "cd '$REMOTE_REPO' && '$remote_py' -B tools/ssh_config_check.py --config '$REMOTE_HOME/.ssh/config' --fleet generated/ssh_config.fleet --known-hosts '$REMOTE_HOME/.ssh/known_hosts'"; then
      say "  OK       ssh 生成段在本机真的生效(逐别名问过 ssh 自己)"
    else
      _rc=$?
      if [ "$_rc" = "2" ]; then
        say "  UNKNOWN  ssh 生成段检查**不可判**(目标机上读不到判据) ⇒⇒ 不许当没事"
      else
        say "  DRIFT    ssh 生成段在本机**没真正生效**(或 known_hosts 有适用缺口) ⇒⇒ 见上面的发现"
      fi
      drift=1
    fi
  else
    say "  WARN     目标机的仓副本里没有 tools/ssh_config_check.py ⇒⇒ 判不了生成段是否生效"
    drift=1
  fi
  hr
  if [ "$drift" = 0 ]; then
    say "结论: 无漂移"
  else
    say "结论: 有漂移(用 scripts/sync_control01.sh 收敛)"
  fi
  exit "$drift"
fi

# ---------- push 模式 ----------
say "同步 -> $HOST  (时间戳 $TS)"
hr

# ---------- 第一步: 同步器必须在目标机上(仓副本太旧 ⇒ 可能还没有它) ----------
# ⚠ 只在**缺失**时补 ⇒ ⇒ 绝不覆盖目标机上已有的那份(哪怕它更新)⇒ ⇒ 不制造倒退。
if ssh_cmd "test -f '$REMOTE_REPO/$ENGINE_REL'"; then
  say "  同步器已在目标机 ⇒ 不覆盖(仓副本自己会更新它)"
else
  # ⚠⚠⚠ 补的这一份必须与 **origin/main 逐字节一致** ⇒ ⇒ 否则同步器会把它判成
  #   「未跟踪 + 内容与上游不同」⇒ ⇒ **真·在途** ⇒ ⇒ **阻断** ⇒ ⇒ 反而把自己堵死。
  #   (实测形状: 补一份「比上游旧」的同步器 ⇒ ⇒ 第一次同步必然阻断。)
  want_blob="$(git -C "$REPO_ROOT" rev-parse "origin/main:$ENGINE_REL" 2>/dev/null || echo '')"
  if [ -z "$want_blob" ]; then
    say "  !! 本地仓里没有 origin/main 的 $ENGINE_REL ⇒ ⇒ 先把本机仓同步到 origin/main 再重跑"
    hr
    exit 1
  fi
  local_blob="$(git -C "$REPO_ROOT" hash-object "$ENGINE_REL" 2>/dev/null || echo '')"
  if [ "$want_blob" != "$local_blob" ]; then
    say "  !! 本地工作区那份与 origin/main 不一致 ⇒ ⇒ 补下去会把自己堵死 ⇒ ⇒ 先把本机仓同步到 origin/main"
    hr
    exit 1
  fi
  say "  同步器缺失 ⇒ 先补一份(与 origin/main 逐字节一致; 只补这一份, 不动别的)"
  ssh_cmd "mkdir -p '$REMOTE_REPO/$(dirname "$ENGINE_REL")'"
  scp -q -o BatchMode=yes -o ConnectTimeout=20 "$REPO_ROOT/$ENGINE_REL" "$HOST:$REMOTE_REPO/$ENGINE_REL"
  ssh_cmd "chmod 755 '$REMOTE_REPO/$ENGINE_REL'"
  say "  已补 $ENGINE_REL"
fi

# ---------- 第二步: 收敛仓副本(走仓内同步器 ⇒ ⇒ 它的闸全部生效) ----------
say "  跑仓内同步器(闸: 防回退 / 在途改动保护 / 写前备份 / 只快进)"
set +e
ssh_cmd "cd '$REMOTE_REPO' && /bin/sh tools/sync-fleet-repo.sh"
sync_rc=$?
set -e
case "$sync_rc" in
  0) say "  仓副本已收敛" ;;
  2) say "  !! 同步器**阻断**: 目标机上有真·在途改动 ⇒ ⇒ 已保护, 未覆盖"
     say "  !! ⇒ 需要人工裁决(在目标机上 git status 看是哪些路径)"
     say "  !! ⇒ 备份在 $REMOTE_HOME/.local/state/fleet-ops/repo-sync/backups/"
     hr
     exit 2 ;;
  3) say "  !! 同步器**阻断**: 目标机 HEAD 不在 origin/main 祖先链上(有人在目标机直接提交过)"
     hr; exit 3 ;;
  4|5|6) say "  !! 同步器失败(rc=$sync_rc) ⇒ ⇒ 详见目标机的输出与状态文件"
     hr; exit "$sync_rc" ;;
  *) say "  !! 同步器返回意外码 $sync_rc"; hr; exit 1 ;;
esac

# ---------- 第三步: 装 launchd 作业(真源 = 目标机自己仓副本里的模板) ----------
say "安装 launchd 作业 $JOB"
if ! ssh_cmd "test -f '$REMOTE_REPO/$PLIST_REL'"; then
  say "  !! 目标机的仓副本里没有 $PLIST_REL ⇒ ⇒ 先把仓同步好再重跑"
  hr
  exit 1
fi
ssh_cmd "mkdir -p '$REMOTE_AGENTS' '$REMOTE_HOME/Library/Logs/fleet-ops'"
rendered="/tmp/$JOB.plist"
# ⚠ $USER 同理: 必须由远端展开 ⇒ ⇒ 单引号是刻意的
# shellcheck disable=SC2016
ssh_cmd "sed -e 's|__HOME__|$REMOTE_HOME|g' -e 's|__USER__|$(ssh_cmd 'echo \$USER' | tail -n 1)|g' \
  '$REMOTE_REPO/$PLIST_REL'" > "$rendered"

new_sha="$(shasum -a 256 "$rendered" | awk '{print $1}')"
cur_sha="$(remote_sha "$REMOTE_AGENTS/$JOB.plist")"
changed=0
[ "$new_sha" = "$cur_sha" ] || changed=1
if [ "$changed" = 0 ] && ssh_cmd "launchctl print gui/\$(id -u)/$JOB >/dev/null 2>&1"; then
  say "  已一致且已加载 ⇒ 不动(幂等)"
  rm -f "$rendered"
else
  if [ "$changed" = 1 ]; then
    scp -q -o BatchMode=yes -o ConnectTimeout=20 "$rendered" "$HOST:/tmp/$JOB.plist"
  fi
  if ssh_cmd "set -e
      if [ '$changed' = 1 ]; then
        if [ -f '$REMOTE_AGENTS/$JOB.plist' ]; then cp -p '$REMOTE_AGENTS/$JOB.plist' '$REMOTE_AGENTS/$JOB.plist.bak-$TS'; fi
        cp /tmp/$JOB.plist '$REMOTE_AGENTS/$JOB.plist'
        chmod 644 '$REMOTE_AGENTS/$JOB.plist'
        rm -f /tmp/$JOB.plist
      fi
      launchctl bootout gui/\$(id -u)/$JOB 2>/dev/null || true
      launchctl bootstrap gui/\$(id -u) '$REMOTE_AGENTS/$JOB.plist'
      launchctl kickstart -k gui/\$(id -u)/$JOB 2>/dev/null || true
      echo ok"; then
    say "  已加载 $JOB"
  else
    say "  !! bootstrap 失败(这台机多半没有登录中的 GUI 会话, SSH 会话里 gui 域不可用)"
    say "  !! 需要人工在 $HOST 上执行:"
    say "     launchctl bootstrap gui/\$(id -u) $REMOTE_AGENTS/$JOB.plist"
    say "     launchctl kickstart -k gui/\$(id -u)/$JOB"
    hr
    exit 1
  fi
  rm -f "$rendered"
fi

hr
say "完成。"
say "验证: ssh $HOST 'launchctl print gui/\$(id -u)/$JOB | head -20'"
say "      ssh $HOST 'cd $REMOTE_REPO && git log --oneline -3'"
say "      ssh $HOST 'cat $REMOTE_HOME/.local/state/fleet-ops/repo-sync/state.json'"
say "      ssh $HOST 'tail -20 $REMOTE_HOME/Library/Logs/fleet-ops/repo-sync.log'"
