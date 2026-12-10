#!/usr/bin/env bash
# shellcheck disable=SC2086
#   ↓ SC2086 是**有意**的: $SSH_OPTS 必须按空格拆成多个 ssh 参数
#     (如 --ssh-opt "-o HostName=1.2.3.4" ⇒ 拆成 "-o" 与 "HostName=1.2.3.4")。
#     引号包住反而会把整串当成一个参数, ssh 会拒绝。
# sync_omlx_volume.sh —— 把仓库里的 hosts/unit-mac-04/omlx/ 同步到 unit-mac-04 的外接卷,
#                      并把 launchd 作业装进**系统域 LaunchDaemon**(/Library/LaunchDaemons)。
#
# 为什么要它: 外接卷 /Volumes/Model 不在 git 里。换盘、重装、误删都会让 oMLX 的 CLI 与
#              配置整份消失(2026-12-05 实测: 卷上 CLI 的 shebang 与 build_cmd 都坏过,
#              修完仍只活在卷上)。这份脚本把"仓 = 真源, 卷 = 部署产物"变成可执行的事实。
#
# 用法:
#   scripts/sync_omlx_volume.sh --check          # 只比对漂移, 不写任何东西(退出码 1 = 有漂移)
#   scripts/sync_omlx_volume.sh                   # 同步文件 + 装/刷 launchd 作业 + 校验在跑
#   scripts/sync_omlx_volume.sh --render-gateway --secrets ~/.config/fleet-ops/omlx-secrets.env
#                                           # 额外把网关配置渲染成真身(填入云端 key)
#   scripts/sync_omlx_volume.sh --ssh-opt "-o HostName=100.106.3.109"
#                                           # 台账里的 tailnet_ip 过期时(节点重注册), 用现役 IP 连同一台机。
#                                           # ⚠ 别去手改 ~/.ssh/config: 那是本机私有的, 不该被仓内工具改。
#
# 密钥: 云端 Provider 的 api_key 永不进仓库。渲染用的密钥文件在机-local
#       (默认 ~/.config/fleet-ops/omlx-secrets.env), 格式 KEY=value 每行一条。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$REPO_ROOT/hosts/unit-mac-04/omlx"
HOST="unit-mac-04"
REMOTE_ROOT="/Volumes/Model/omlx"
MODE="push"
RENDER=0
LOAD_LAUNCHD=1
SECRETS="${OMLX_SECRETS:-$HOME/.config/fleet-ops/omlx-secrets.env}"
# 历史备份保留份数(0 = 全删)。部署每次都先 cp 一份 .bak-<时间戳> 回滚用,
# 但**从不清理** ⇒ 2026-12-06 实测卷上 bin/ 堆了 140 个 .bak-* 文件。
# 清理逻辑在 scripts/prune_omlx_backups.sh(唯一实现, 本脚本只负责下发与调用)。
KEEP_BACKUPS=3
# 额外的 ssh/scp 选项(可重复)。用途: 台账里的 tailnet_ip 过期时, 用 --ssh-opt "-o HostName=<现役 IP>"
# 连到同一台机 —— 别去手改 ~/.ssh/config, 那是本机私有的, 不该被仓内工具改。
SSH_OPTS=""

while [ $# -gt 0 ]; do
  case "$1" in
    --check)          MODE="check"; shift ;;
    --push)           MODE="push"; shift ;;
    --render-gateway) RENDER=1; shift ;;
    --secrets)        SECRETS="$2"; shift 2 ;;
    --ssh-opt)        SSH_OPTS="$SSH_OPTS $2"; shift 2 ;;
    --keep-backups)   KEEP_BACKUPS="$2"; shift 2 ;;
    --host)           HOST="$2"; shift 2 ;;
    --no-launchd)     LOAD_LAUNCHD=0; shift ;;
    -h|--help)        sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [ ! -d "$SRC" ]; then
  echo "找不到仓库副本: $SRC" >&2; exit 2
fi

TS="$(date +%Y%m%d-%H%M%S)"

# 仓库相对路径 → 远端绝对路径
FILES=(
  "bin/omlx|$REMOTE_ROOT/bin/omlx"
  "bin/omlx-python-shim.sh|$REMOTE_ROOT/bin/omlx-python-shim.sh"
  "bin/omlx-autostart|$REMOTE_ROOT/bin/omlx-autostart"
  # ⚠ 必须与 omlx-autostart 同步下发 —— 代理缺了它会 fail-closed 拒绝一切加载
  #   (见 bin/omlx_loadplan.py 与 2026-12-05 unit-mac-04 七次内核 panic 的根因)。
  "bin/omlx_loadplan.py|$REMOTE_ROOT/bin/omlx_loadplan.py"
  "bin/omlx-embed-server|$REMOTE_ROOT/bin/omlx-embed-server"
  "bin/omlx-guard|$REMOTE_ROOT/bin/omlx-guard"
  "conf/models.json|$REMOTE_ROOT/conf/models.json"
)

# ⚠⚠⚥ 三个 runner 也要**纳入漂移比对**(2026-12-10 台账 §0.58 遗留三的根因):
#   这三个脚本装在**家目录**(launchd 能读 home, 但读不了外接卷)⇒⇒ 不在卷上,
#   所以它们**不在 FILES 里** —— 以前 push 会写、**check 从不查**
#   ⇒⇒ 结果「run-resident.sh 里写死了 72」这个漂移能潜伏四天没人知道
#   ⇒⇒ **只写不查 = 假的声明化**。这里把它们也列进来, check 与 push 同一份清单。
#   ⚠ 目标路径用 $HOME 展开 —— 本机与目标机是同一用户同一路径(见下面 plist 模板的 __HOME__)。
RUNNERS=(run-autostart.sh run-gateway.sh run-resident.sh)
RUNNER_DIR="\$HOME/.local/share/omlx"   # ⚠ 远端要用 $HOME, 不能用本机的

say() { printf '%s\n' "$*"; }
hr() { printf '%s\n' "------------------------------------------------------------"; }

# 会被部署脚本备份(因而需要清理)的目标。= FILES 的目标 + 网关配置 + authorized_keys。
PRUNE_TARGETS=()
for pair in "${FILES[@]}"; do PRUNE_TARGETS+=("${pair#*|}"); done
PRUNE_TARGETS+=("$REMOTE_ROOT/gateway/litellm-config.yaml")
# 家目录路径: 本机与目标机同一用户同一路径(下面 plist 模板的 __HOME__ 也是这么替的)。
PRUNE_TARGETS+=("$HOME/.ssh/authorized_keys")

remote_sha() {  # 远端文件 sha256(不存在输出 "-")
  ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
    "if [ -f '$1' ]; then shasum -a 256 '$1' | awk '{print \$1}'; else echo -; fi"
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
  # ⚠⚠⚥ 三个 runner 的漂移(2026-12-10 补: 以前只写不查 ⇒⇒ 漂移能潜伏四天)。
  #   ⚠ 它们装在**家目录** ⇒⇒ 目标路径是 $HOME/.local/share/omlx/ ⇒⇒ 远端要用 $HOME 展开。
  for r in "${RUNNERS[@]}"; do
    local_sha="$(shasum -a 256 "$SRC/launchd/$r" | awk '{print $1}')"
    rem_sha="$(ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
      "if [ -f \"$RUNNER_DIR/$r\" ]; then shasum -a 256 \"$RUNNER_DIR/$r\" | awk '{print \$1}'; else echo -; fi" 2>/dev/null)"
    if [ "$rem_sha" = "$local_sha" ]; then
      say "  OK      launchd/$r"
    else
      say "  DRIFT   launchd/$r   本地 ${local_sha:0:12}  远端 ${rem_sha:0:12}"
      drift=1
    fi
  done
  # 网关 fallback 级联的漂移(2026-12-06 F26 收敛后新增)。
  # ⚠ 为什么单独比这一段而不是整份文件: 卷上那份是**渲染后**的, 里面是真 key
  #   (NVIDIA / ZHIPU / LONGCAT) ⇒ 比 sha 没意义, 也不该把真值拉回本机。
  #   但 **fallback 块不含任何密钥** ⇒ 可以只比这一段, 让"模板改了但机器上没生效"能被查出来。
  #   这段一旦漂移, 后果是【一次推理连续加载多个本地模型】(实测 68 GB 权重 ⇒ swap 94%)。
  gw_tpl="$(awk '/^  fallbacks:/{f=1} f&&/^  [a-z_]+:/&&!/fallbacks/{f=0} f&&/^ *-/{print}' \
            "$SRC/gateway/litellm-config.template.yaml" 2>/dev/null \
            | sed 's/[[:space:]]*#.*//' | tr -d '[:space:]')"
  gw_live="$(ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
    "awk '/^  fallbacks:/{f=1} f&&/^  [a-z_]+:/&&!/fallbacks/{f=0} f&&/^ *-/{print}' '$REMOTE_ROOT/gateway/litellm-config.yaml' 2>/dev/null \
     | sed 's/[[:space:]]*#.*//' | tr -d '[:space:]'" 2>/dev/null)"
  if [ -z "$gw_live" ]; then
    say "  DRIFT   网关 fallback 块: 机器上读不到(卷上配置不在?) ⇒ 无法确认级联已收敛"
    drift=1
  elif [ "$gw_live" = "$gw_tpl" ]; then
    say "  OK      网关 fallback 块与模板一致"
  else
    say "  DRIFT   网关 fallback 块与模板不一致 ⇒ 机器上跑的还是旧级联(会连着加载多个本地模型)"
    drift=1
  fi
  # launchd 作业单独查(远端是渲染后的, 本地是模板, 比 sha 没意义 ⇒ 比关键字段)
  # ⚠ "已加载"不等于"在跑": 2026-12-06 三个作业都 LOADED, 但全部 spawn 失败
  #   (last exit code = 78: EX_CONFIG), 服务栈整个是暗的 ⇒ 必须看 PID 与退出码。
  # ⚠ 先探 sudo 凭据 —— macOS 的 sudo 票据默认 5 分钟过期(/var/db/sudo/ts),
  #   没有票据时 `sudo -n launchctl` 会返回空 ⇒ **不能误报成"作业不在"**。
  if ! ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" 'sudo -n true' 2>/dev/null; then
    say "  SKIP    launchd 作业状态: $HOST 上没有可用的 sudo 票据(默认 5 分钟过期)"
    say "          先跑一次 ssh $HOST 'sudo -v' 再重试本检查"
  else
  for plist in com.omlx.autostart com.omlx.gateway com.omlx.resident; do
    row="$(ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
      "sudo -n launchctl list | awk -v l=$plist '\$3==l {print \$1, \$2}'")"
    if [ -z "$row" ]; then
      say "  ABSENT  system/$plist  (系统域作业未加载 ⇒ 该服务在无图形登录时是暗的)"
      drift=1
    else
      pid="${row%% *}"; last="${row##* }"
      if [ "$pid" = "-" ]; then
        say "  DARK    system/$plist  (已加载但没在跑, 上次退出码 $last ⇒ 该服务是暗的)"
        drift=1
      else
        say "  OK      system/$plist  pid=$pid (上次退出码 $last)"
      fi
    fi
  done

  # 日志目录属主 —— 2026-12-06 三个作业全灭的根因:
  #   launchd 在**降权到 UserName 之后**才打开 StandardOutPath/StandardErrorPath。
  #   目录若是 root:wheel 0755, 登录用户在 other 位只有 r-x ⇒ open() EACCES ⇒ EX_CONFIG。
  logown="$(ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
    "stat -f '%Su:%Sg %Lp' /var/log/omlx 2>/dev/null || echo MISSING")"
  ruser="$(ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" 'id -un')"
  if [ "$logown" = "MISSING" ]; then
    say "  BADLOG  /var/log/omlx 不存在 ⇒ launchd 开不了日志文件 ⇒ 作业会 EX_CONFIG"
    drift=1
  elif [ "${logown%%:*}" != "$ruser" ]; then
    say "  BADLOG  /var/log/omlx 属主=$logown (期望属主 $ruser) ⇒ launchd 降权后开不了日志文件 ⇒ EX_CONFIG"
    drift=1
  else
    say "  OK      /var/log/omlx 属主=$logown"
  fi
  fi   # sudo 凭据可用
  # 日志体积 —— launchd 不轮转标准输出, 这里报一下(部署时会被顺手续掉)
  logsz="$(ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
    "du -sk /var/log/omlx 2>/dev/null | awk '{print \$1}'")"
  say "  INFO    /var/log/omlx 体积=${logsz:-?} KB (部署时 >32768 KB 会自动归档一份 .1)"
  # 历史备份份数 —— 只报, 不算漂移(备份多不是"不一致"), 但要让人看得见。
  bakn="$(ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
    "find '$REMOTE_ROOT' -maxdepth 2 -name '*.bak-*' 2>/dev/null | wc -l | tr -d ' '")"
  say "  INFO    卷上历史备份 *.bak-* 共 ${bakn:-?} 份(部署时按 --keep-backups 保留最近 $KEEP_BACKUPS 份)"
  hr
  if [ "$drift" = 0 ]; then say "结论: 无漂移"; else say "结论: 有漂移(用 scripts/sync_omlx_volume.sh --push 收敛)"; fi
  exit "$drift"
fi

# ---------- push 模式 ----------
say "同步 → $HOST:$REMOTE_ROOT   (时间戳 $TS)"
hr

for pair in "${FILES[@]}"; do
  rel="${pair%%|*}"; dst="${pair#*|}"
  src="$SRC/$rel"
  [ -f "$src" ] || { say "  跳过(仓库里没有): $rel"; continue; }
  tmp="/tmp/.omlx-sync-${TS}-$(basename "$dst")"
  scp -q -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$src" "$HOST:$tmp"
  ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
    "set -e
     mkdir -p \"\$(dirname '$dst')\"
     if [ -f '$dst' ]; then cp -p '$dst' '$dst.bak-$TS'; fi
     cat '$tmp' > '$dst'
     rm -f '$tmp'
     case '$dst' in */bin/*) chmod +x '$dst' ;; esac
     echo ok"
  say "  写入 $dst"
done

# ---------- 网关配置渲染(可选) ----------
if [ "$RENDER" = 1 ]; then
  if [ ! -f "$SECRETS" ]; then
    say "  !! 缺密钥文件 $SECRETS —— 网关配置未渲染(卷上现状保留)"
  else
    tpl="$SRC/gateway/litellm-config.template.yaml"
    rendered="$(mktemp)"
    SECRETS_FILE="$SECRETS" python3 - "$tpl" "$rendered" <<'PY'
import os, re, sys
tpl, out = sys.argv[1], sys.argv[2]
env = {}
for line in open(os.environ["SECRETS_FILE"]):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    env[k.strip()] = v.strip().strip('"').strip("'")
text = open(tpl).read()
missing = []
def sub(m):
    key = m.group(1)
    if key not in env:
        missing.append(key)
        return m.group(0)
    return env[key]
text = re.sub(r"\$\{([A-Z0-9_]+)\}", sub, text)
if missing:
    sys.exit("密钥文件缺这些变量: " + ", ".join(sorted(set(missing))))
open(out, "w").write(text)
print("  已渲染网关配置(密钥来自 %s)" % os.environ["SECRETS_FILE"])
PY
    dst="$REMOTE_ROOT/gateway/litellm-config.yaml"
    # ⚠ 必须先确认渲染结果非空 —— 曾经在这里踩过坑:
    #   远端用 `cat > file` 收内容, 但 ssh 的 stdin 是空的 ⇒ 文件被写成 0 字节,
    #   litellm 起不来报 "Config cannot be None or Empty"。改用 scp 落临时文件再搬运。
    if [ ! -s "$rendered" ]; then
      say "  !! 渲染结果为空, 中止(不写卷)"
      rm -f "$rendered"
      exit 1
    fi
    scp -q -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$rendered" "$HOST:/tmp/.litellm-config.yaml"
    ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
      "set -e
       mkdir -p \"\$(dirname '$dst')\"
       if [ -f '$dst' ]; then cp -p '$dst' '$dst.bak-$TS'; fi
       cat /tmp/.litellm-config.yaml > '$dst'
       rm -f /tmp/.litellm-config.yaml
       chmod 600 '$dst'
       sz=\$(wc -c < '$dst' | tr -d ' ')
       [ \"\$sz\" -gt 0 ] || { echo '远端写入后为空, 中止' >&2; exit 1; }
       echo \"  远端落盘 \$sz 字节\""
    rm -f "$rendered"
    say "  写入 $dst (备份 *.bak-$TS)"
  fi
else
  say "  跳过网关配置渲染(用 --render-gateway 才会写; 卷上那份含真 key, 不动)"
fi

# ---------- 启动脚本(装在 home 目录: launchd 能读 home, 但读不了外接卷) ----------
# 这三个 runner 与 launchd 无关(任何时候都该是最新的), 所以放在 launchd 分支之外。
say "写入启动脚本"
ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" "mkdir -p ~/.local/share/omlx"
for r in "${RUNNERS[@]}"; do
  scp -q -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$SRC/launchd/$r" "$HOST:/tmp/$r"
  ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
    "install -m 755 /tmp/$r ~/.local/share/omlx/$r && unlink /tmp/$r"
  say "  写入 ~/.local/share/omlx/$r"
done

# ---------- launchd 作业 ----------
if [ "$LOAD_LAUNCHD" = 1 ]; then
  # ⚠ sudo 凭据预检 —— macOS 的 sudo 票据默认 5 分钟过期(在 /var/db/sudo/ts),
  #   `sudo -n` 只在票据还在时可用; 票据没了, 下面装作业这步必然中途失败。
  #   ⇒ 先探一次: 没票据就把**文件同步做完**并明确报出怎么续, 而不是让人在半路
  #   看到一句 "sudo: a password is required"。
  if ! ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" 'sudo -n true' 2>/dev/null; then
    say "!! $HOST 上没有可用的 sudo 票据(默认 5 分钟过期) —— 本次只同步文件, 跳过 launchd 安装"
    say "   先跑一次: ssh $HOST 'sudo -v'   (交互输密码, 票据随后 5 分钟内有效), 再重跑本脚本"
    LOAD_LAUNCHD=0
  fi
fi

if [ "$LOAD_LAUNCHD" = 1 ]; then
  say "安装 launchd 作业"
  JOBS="autostart gateway resident"

  # ① localhost 专用密钥 + authorized_keys 的 forced command 条目
  #    为什么要有: macOS TCC「可移除卷」—— launchd 派生的进程读不了外接卷内容,
  #    经 sshd 派生则不受限(实测 2026-12-05)。这条 key 只能跑指定的那个命令。
  for k in $JOBS; do
    ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
      "set -e
       f=~/.ssh/id_ed25519_omlx-$k
       [ -f \"\$f\" ] || ssh-keygen -t ed25519 -N '' -C omlx-localhost-$k -f \"\$f\" >/dev/null
       chmod 600 \"\$f\""
  done
  ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
    "set -e
     AK=~/.ssh/authorized_keys
     TS='$TS'
     [ -f \"\$AK\" ] && cp -p \"\$AK\" \"\$AK.bak-\$TS\" || true
     touch \"\$AK\"; chmod 600 \"\$AK\"
     grep -v 'omlx-localhost-' \"\$AK\" > \"\$AK.tmp\" || true
     mv \"\$AK.tmp\" \"\$AK\"
     {
       for k in $JOBS; do
         printf 'command=\"~/.local/share/omlx/run-%s.sh\",from=\"127.0.0.1,::1\",restrict ' \"\$k\"
         awk '{print \$1\" \"\$2\" omlx-localhost-'\"\$k\"'\"}' ~/.ssh/id_ed25519_omlx-\$k.pub
       done
     } >> \"\$AK\"
     ssh-keyscan -H localhost 127.0.0.1 2>/dev/null >> ~/.ssh/known_hosts 2>/dev/null || true
     echo '  authorized_keys 已装 forced command 条目'"
  say "  写入 authorized_keys(forced command, 仅限 127.0.0.1/::1)"

  # ② plist —— 装成【系统域 LaunchDaemon】(2026-12-06 起)
  #    为什么不是 LaunchAgent(图形域): gui/<uid> 域只在**有图形登录会话**时存在。
  #    2026-12-06 实测: 机器 23:47 重启后只有 SSH 会话, /dev/console 属主是 root
  #    ⇒ gui/501 域不存在 ⇒ bootstrap 直接报 "Domain does not support specified
  #    action"(125)⇒ 整个 oMLX 服务栈(:9000 代理 / :4000 网关 / 常驻模型)在无人
  #    登录桌面时是**暗的**。这与 Tailscale 当初"App Store 版依赖图形登录"同一种病
  #    (计划 D3)⇒ 同样改成常驻的系统级作业(参照用户已跑通的
  #    /Library/LaunchDaemons/com.tailscale.tailscaled.plist)。
  #    UserName 指向登录用户: 作业只经 localhost ssh 把真实进程拉起来, 用的是该用户
  #    ~/.ssh 里那把 forced-command 私钥与 authorized_keys 条目; 跑成 root 读不到。
  REMOTE_USER="$(ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" 'id -un')"
  REMOTE_GROUP="$(ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" 'id -gn')"

  # ② 日志目录 —— 必须归作业的 UserName 所有(2026-12-06 真机教训)
  #    launchd 在**降权到 UserName 之后**才打开 StandardOutPath/StandardErrorPath。
  #    目录若是 root:wheel 0755, 登录用户在 other 位只有 r-x ⇒ open() EACCES
  #    ⇒ launchd 报 "last exit code = 78: EX_CONFIG" + "job state = spawn failed",
  #    而且**日志文件根本不会被创建**(目录空 = 铁证)。
  ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
    "sudo -n install -d -m 0755 -o '$REMOTE_USER' -g '$REMOTE_GROUP' /var/log/omlx"
  say "  /var/log/omlx 属主=$REMOTE_USER:$REMOTE_GROUP (launchd 降权后才开日志文件)"

  for k in $JOBS; do
    plist="com.omlx.$k"
    sed -e "s|__HOME__|$HOME|g" -e "s|__OMLX_ROOT__|$REMOTE_ROOT|g" \
        -e "s|__USER__|$REMOTE_USER|g" \
        "$SRC/launchd-daemon/$plist.plist" > "/tmp/$plist.plist"
    scp -q -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "/tmp/$plist.plist" "$HOST:/tmp/$plist.plist"
    ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
      "set -e
       sudo -n install -m 644 /tmp/$plist.plist /Library/LaunchDaemons/$plist.plist
       sudo -n launchctl bootout system/$plist 2>/dev/null || true
       sudo -n launchctl bootstrap system /Library/LaunchDaemons/$plist.plist
       sudo -n launchctl kickstart -k system/$plist 2>/dev/null || true
       # 撤掉图形域副本: 否则用户下次登录桌面会再起一份, 与系统域抢 9000/4000 端口
       launchctl bootout gui/\$(id -u)/$plist 2>/dev/null || true
       rm -f ~/Library/LaunchAgents/$plist.plist
       echo '  已装 system/$plist'"
    rm -f "/tmp/$plist.plist"
  done

  # ④ 日志轮转 —— launchd 不管标准输出的体积(网关每个请求一行 INFO),
  #    长期会涨。阈值 32 MB, 只留一份 .1 归档。
  #    放在部署流程里顺手做一次, 不为此新增常驻作业。
  ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
    "sudo -n sh -c 'for f in /var/log/omlx/*.out /var/log/omlx/*.err; do [ -f \"\$f\" ] || continue; if [ \"\$(wc -c < \"\$f\")\" -gt 33554432 ]; then mv -f \"\$f\" \"\$f.1\"; fi; done'"
  say "  日志轮转(阈值 32 MB)"

  # ⑤ 装完当场验 —— "已装"不等于"在跑"(2026-12-06 就是三个都 LOADED 但全灭)
  #    launchctl list 第一列 PID 非空 = 真在跑; 第二列 = 上次退出码。
  say "校验作业状态(system 域)"
  for k in $JOBS; do
    plist="com.omlx.$k"
    row="$(ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
      "sudo -n launchctl list | awk -v l=$plist '\$3==l {print \$1, \$2}'")"
    pid="${row%% *}"; last="${row##* }"
    [ -n "$row" ] || { pid="-"; last="?"; }
    if [ -n "$pid" ] && [ "$pid" != "-" ]; then
      say "  OK      $plist  pid=$pid (上次退出码 $last)"
    else
      say "  !!      $plist 未在运行 (上次退出码 $last)"
      if [ "$last" = "78" ]; then
        say "          78 = EX_CONFIG ⇒ 多半是 /var/log/omlx 属主不对(launchd 降权后开不了日志文件)"
      fi
      ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
        "sudo -n tail -n 15 /var/log/omlx/launchd-$k.err 2>/dev/null" || true
    fi
  done
else
  say "  跳过 launchd 安装(--no-launchd)"
fi

# ---------- 历史备份清理 ----------
# 放在**最后**: authorized_keys 的备份是 launchd 分支里产生的, 早一步清会漏掉。
# 清理逻辑是 scripts/prune_omlx_backups.sh(唯一实现) —— 下发到远端再跑, 不复制一份。
if [ "$KEEP_BACKUPS" -ge 0 ] 2>/dev/null; then
  prune_tmp="/tmp/.prune-omlx-backups-${TS}.sh"
  scp -q -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$REPO_ROOT/scripts/prune_omlx_backups.sh" "$HOST:$prune_tmp"
  prune_args=""
  for t in "${PRUNE_TARGETS[@]}"; do prune_args="$prune_args --target $t"; done
  # $HOME 在远端要展开成远端用户的家目录 ⇒ 传 "~/.ssh/authorized_keys" 字面量让远端自己展开。
  ssh -o BatchMode=yes -o ConnectTimeout=20 $SSH_OPTS "$HOST" \
    "chmod +x '$prune_tmp' && '$prune_tmp' --keep $KEEP_BACKUPS$prune_args; rc=\$?; rm -f '$prune_tmp'; exit \$rc"
  say "  历史备份已按 --keep-backups $KEEP_BACKUPS 收敛"
else
  say "  !! --keep-backups 非法(应为非负整数), 跳过备份清理"
fi

hr
say "完成。"
say "验证: ssh $HOST 'sudo -n launchctl list | grep omlx'"
say "      ssh $HOST 'lsof -nP -iTCP -sTCP:LISTEN | egrep \":(4000|9000)\"'"
say "      ssh $HOST 'curl -s http://127.0.0.1:4000/v1/models'"
say "      ssh $HOST 'curl -s http://127.0.0.1:9000/coding/v1/models'   # :9000 的 API 是 /<key>/v1/... (按需自启代理)"
