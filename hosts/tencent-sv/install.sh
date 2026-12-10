#!/usr/bin/env bash
# install.sh —— 把 hosts/tencent-sv/ 下的白名单脚本与 systemd unit 落到 tencent-sv 上。
#
# 幂等: 目标文件内容与源一致时不备份也不改动; 只有内容变化时才留一份 .bak-<时间戳>
#       备份, 便于回滚。
#
# 不可逆动作: 无。本脚本不禁用、不删除任何既有 unit, 只做「备份 + 落盘 + daemon-reload
#       + enable --now timer + 跑一次白名单 + 自检」。
#
# 副作用提示: 白名单脚本会删掉 YJ-FIREWALL-INPUT 里针对我们出口 IP 的两条 REJECT
#       (即解封), 并在 YJ-FIREWALL-INPUT 与 INPUT 链首各插入一条 tcp/22 ACCEPT。
#       这三步都可重复执行, 也可手工撤销(见 README 的回滚命令)。
#
# 用法:
#   sudo hosts/tencent-sv/install.sh            # 部署
#   sudo hosts/tencent-sv/install.sh --check    # 只读: 打印将要落盘的内容, 不写任何东西
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SRC="$REPO_ROOT/hosts/tencent-sv"
UNIT_DIR="/etc/systemd/system"
BIN_DIR="/usr/local/sbin"
MODE="apply"

while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE="check"; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [ ! -d "$SRC" ]; then
  echo "找不到源目录: $SRC" >&2
  exit 2
fi

if [ "$MODE" = "apply" ] && [ "$(id -u)" -ne 0 ]; then
  echo "落盘到 $UNIT_DIR / $BIN_DIR 需要 root, 请用 sudo 重新执行" >&2
  exit 2
fi

say() { printf '%s\n' "$*"; }
hr()  { printf '%s\n' "------------------------------------------------------------"; }

install_one() {
  local src="$1" dest="$2" mode="$3" backup=""
  if [ ! -f "$src" ]; then
    say "  缺少源文件: $src" >&2
    return 1
  fi
  if [ -f "$dest" ] && cmp -s "$src" "$dest"; then
    say "  = 已是最新: $dest"
    return 0
  fi
  if [ "$MODE" = "check" ]; then
    say "  将落盘: $dest"
    return 0
  fi
  if [ -f "$dest" ]; then
    backup="${dest}.bak-$(date +%Y%m%d-%H%M%S)"
    cp -a "$dest" "$backup"
    say "  备份旧文件: $backup"
  fi
  mkdir -p "$(dirname "$dest")"
  install -m "$mode" "$src" "$dest"
  say "  已落盘: $dest (mode $mode)"
}

hr
say "源目录: $SRC"
say "模式:   $MODE"
hr

say "白名单脚本"
install_one "$SRC/bin/fleet-ssh-allowlist.sh" "$BIN_DIR/fleet-ssh-allowlist.sh" 0755

say "systemd unit"
install_one "$SRC/systemd/fleet-ssh-allowlist.service" "$UNIT_DIR/fleet-ssh-allowlist.service" 0644
install_one "$SRC/systemd/fleet-ssh-allowlist.timer" "$UNIT_DIR/fleet-ssh-allowlist.timer" 0644

if [ "$MODE" = "check" ]; then
  hr
  say "只读检查结束, 未写任何东西"
  exit 0
fi

systemctl daemon-reload
systemctl enable --now fleet-ssh-allowlist.timer

hr
say "跑一次白名单(幂等):"
"$BIN_DIR/fleet-ssh-allowlist.sh" || say "  白名单脚本返回非 0(继续自检)" >&2

hr
say "sha256sum(源 vs 目标):"
sha256sum "$SRC/bin/fleet-ssh-allowlist.sh" "$BIN_DIR/fleet-ssh-allowlist.sh"
sha256sum "$SRC/systemd/fleet-ssh-allowlist.service" "$UNIT_DIR/fleet-ssh-allowlist.service"
sha256sum "$SRC/systemd/fleet-ssh-allowlist.timer" "$UNIT_DIR/fleet-ssh-allowlist.timer"

hr
say "systemctl is-active fleet-ssh-allowlist.timer:"
systemctl is-active fleet-ssh-allowlist.timer || echo unknown
say "systemctl is-enabled fleet-ssh-allowlist.timer:"
systemctl is-enabled fleet-ssh-allowlist.timer || echo unknown
say "systemctl list-timers fleet-ssh-allowlist.timer:"
systemctl list-timers fleet-ssh-allowlist.timer --no-pager 2>/dev/null | sed 's/^/  /' || true

hr
say "放行规则自检(期望: YJ-FIREWALL-INPUT 链首与 INPUT 链首各有一条 tcp/22 ACCEPT):"
iptables -S YJ-FIREWALL-INPUT 2>/dev/null | grep -F -- "39.144.78.132" | sed 's/^/  /' || true
iptables -S INPUT 2>/dev/null | grep -F -- "39.144.78.132" | sed 's/^/  /' || true
hr
