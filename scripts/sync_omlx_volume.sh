#!/usr/bin/env bash
# sync_omlx_volume.sh —— 把仓库里的 hosts/unit-mac-04/omlx/ 同步到 unit-mac-04 的外接卷,
#                      并把 launchd 作业装进 ~/Library/LaunchAgents。
#
# 为什么要它: 外接卷 /Volumes/Model 不在 git 里。换盘、重装、误删都会让 oMLX 的 CLI 与
#              配置整份消失(2026-12-05 实测: 卷上 CLI 的 shebang 与 build_cmd 都坏过,
#              修完仍只活在卷上)。这份脚本把"仓 = 真源, 卷 = 部署产物"变成可执行的事实。
#
# 用法:
#   scripts/sync_omlx_volume.sh --check          # 只比对漂移, 不写任何东西(退出码 1 = 有漂移)
#   scripts/sync_omlx_volume.sh                   # 同步文件 + 装/刷 launchd 作业
#   scripts/sync_omlx_volume.sh --render-gateway --secrets ~/.config/fleet-ops/omlx-secrets.env
#                                           # 额外把网关配置渲染成真身(填入云端 key)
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

while [ $# -gt 0 ]; do
  case "$1" in
    --check)          MODE="check"; shift ;;
    --push)           MODE="push"; shift ;;
    --render-gateway) RENDER=1; shift ;;
    --secrets)        SECRETS="$2"; shift 2 ;;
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

say() { printf '%s\n' "$*"; }
hr() { printf '%s\n' "------------------------------------------------------------"; }

remote_sha() {  # 远端文件 sha256(不存在输出 "-")
  ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" \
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
  # launchd 作业单独查(远端是渲染后的, 本地是模板, 比 sha 没意义 ⇒ 比关键字段)
  for plist in com.omlx.autostart com.omlx.gateway; do
    if ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" \
         "launchctl print gui/\$(id -u)/$plist >/dev/null 2>&1"; then
      say "  LOADED  $plist"
    else
      say "  ABSENT  $plist  (launchd 作业未加载)"
      drift=1
    fi
  done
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
  scp -q -o BatchMode=yes -o ConnectTimeout=20 "$src" "$HOST:$tmp"
  ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" \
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
    scp -q -o BatchMode=yes -o ConnectTimeout=20 "$rendered" "$HOST:/tmp/.litellm-config.yaml"
    ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" \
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
ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" "mkdir -p ~/.local/share/omlx"
for r in run-autostart.sh run-gateway.sh run-resident.sh; do
  scp -q -o BatchMode=yes -o ConnectTimeout=20 "$SRC/launchd/$r" "$HOST:/tmp/$r"
  ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" \
    "install -m 755 /tmp/$r ~/.local/share/omlx/$r && unlink /tmp/$r"
  say "  写入 ~/.local/share/omlx/$r"
done

# ---------- launchd 作业 ----------
if [ "$LOAD_LAUNCHD" = 1 ]; then
  say "安装 launchd 作业"
  ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" "mkdir -p ~/Library/LaunchAgents ~/Library/Logs/omlx"

  JOBS="autostart gateway resident"

  # ① localhost 专用密钥 + authorized_keys 的 forced command 条目
  #    为什么要有: macOS TCC「可移除卷」—— launchd 派生的进程读不了外接卷内容,
  #    经 sshd 派生则不受限(实测 2026-12-05)。这条 key 只能跑指定的那个命令。
  for k in $JOBS; do
    ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" \
      "set -e
       f=~/.ssh/id_ed25519_omlx-$k
       [ -f \"\$f\" ] || ssh-keygen -t ed25519 -N '' -C omlx-localhost-$k -f \"\$f\" >/dev/null
       chmod 600 \"\$f\""
  done
  ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" \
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

  # ② plist
  for k in $JOBS; do
    plist="com.omlx.$k"
    sed -e "s|__HOME__|$HOME|g" -e "s|__OMLX_ROOT__|$REMOTE_ROOT|g" \
        "$SRC/launchd/$plist.plist" > "/tmp/$plist.plist"
    scp -q -o BatchMode=yes -o ConnectTimeout=20 "/tmp/$plist.plist" "$HOST:/tmp/$plist.plist"
    ssh -o BatchMode=yes -o ConnectTimeout=20 "$HOST" \
      "set -e
       cp /tmp/$plist.plist ~/Library/LaunchAgents/$plist.plist
       launchctl bootout gui/\$(id -u)/$plist 2>/dev/null || true
       launchctl bootstrap gui/\$(id -u) ~/Library/LaunchAgents/$plist.plist
       launchctl kickstart -k gui/\$(id -u)/$plist 2>/dev/null || true
       echo '  已加载 $plist'"
    rm -f "/tmp/$plist.plist"
  done
else
  say "  跳过 launchd 安装(--no-launchd)"
fi

hr
say "完成。"
say "验证: ssh $HOST 'lsof -nP -iTCP -sTCP:LISTEN | egrep \":(4000|9000)\"'"
say "      ssh $HOST 'curl -s http://127.0.0.1:9000/v1/models'"
say "      ssh $HOST 'curl -s http://127.0.0.1:4000/v1/models'"
