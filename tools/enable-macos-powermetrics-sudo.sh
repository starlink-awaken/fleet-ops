#!/bin/sh
# 给指定用户装一条【窄】的 NOPASSWD sudo 规则: 只允许 /usr/bin/powermetrics 的三种固定调用。
#
# 为什么窄(而不是 "NOPASSWD: /usr/bin/powermetrics"):
#   powermetrics 有 -o|--output-file ⇒ 宽规则等价于"该用户可让 root 写任意文件"。
#   这里把参数逐条写死, 与 probes.d/hw_sensors.sh 的实际调用一一对应:
#     -s thermal -n 1 -i 1000   macOS 27 的热压力采样器(没有 CPU 温度采样器)
#     --sensors -n 1 -i 1000    旧版 macOS 的温度/风扇采样器
#     -s sensors -n 1 -i 1000   旧版别名
#   ⇒ 规则只放行这三条, 其它任何调用(尤其 -o)仍要密码。
#
# 用法:
#   sudo sh tools/enable-macos-powermetrics-sudo.sh [--user <name>] [--print]
#   sudo sh tools/enable-macos-powermetrics-sudo.sh --check     # 只看装了什么(不改)
#   sh       tools/enable-macos-powermetrics-sudo.sh --verify    # 只做功能校验(不改)
#   sudo sh tools/enable-macos-powermetrics-sudo.sh --remove
#
# 幂等: 已有同样内容 ⇒ 不写盘、不备份; 内容不同 ⇒ 先备份再覆盖。
# 落盘前一律 visudo -cf 校验, 校验不过就不写(绝不写坏 sudoers)。
#
# ── 校验口径(2026-12-04 修正: 旧版自检是假阳性) ───────────────────────────
#   旧版写的是 `sudo -u "$TARGET_USER" -n "$PM" ...` —— 那是把命令【降权成普通
#   用户】跑, powermetrics 必然回 "must be invoked as the superuser" ⇒ 无论规则
#   装没装都打印 OK; 而且以 root 运行时 sudo -u 本身不需要密码 ⇒ "非白名单调用
#   仍需密码"那条同样恒真(2026-12-04 16:41 三台机上它甚至真的建出了
#   /tmp/hawkui-should-not-exist.txt, 因为它是以用户身份跑的)。
#   ⇒ 现在改成【以目标用户身份申请提权】, 即探针的真实路径:
#       root 跑本脚本  → sudo -u <目标用户> sudo -n <命令>  (先降权, 再由目标用户申请提权)
#       目标用户自己跑 → sudo -n <命令>                     (少一层包装, 同一条路径)
#     一律带 -n: 规则没生效时立刻报 "a password is required", 不弹密码框。
#     证明不了就打印 FAIL/UNKNOWN, 绝不打印 OK。
set -eu

RULE_FILE=/etc/sudoers.d/hawkui-powermetrics
BACKUP_DIR=/var/backups/fleet-ops
PM=/usr/bin/powermetrics
SUDO_BIN=/usr/bin/sudo
EXPECTED_RULES=3

TARGET_USER=""
MODE=install

while [ $# -gt 0 ]; do
  case "$1" in
    --user) TARGET_USER="${2:-}"; shift 2 ;;
    --print) MODE=print; shift ;;
    --check) MODE=check; shift ;;
    --verify) MODE=verify; shift ;;
    --remove) MODE=remove; shift ;;
    -h|--help) sed -n '2,32p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [ -z "$TARGET_USER" ]; then
  TARGET_USER="${SUDO_USER:-$(id -un)}"
fi

rule_body() {
  printf '%s ALL=(root) NOPASSWD: %s -s thermal -n 1 -i 1000\n' "$TARGET_USER" "$PM"
  printf '%s ALL=(root) NOPASSWD: %s --sensors -n 1 -i 1000\n' "$TARGET_USER" "$PM"
  printf '%s ALL=(root) NOPASSWD: %s -s sensors -n 1 -i 1000\n' "$TARGET_USER" "$PM"
}

# 以目标用户身份申请提权执行一条命令(规则没生效 ⇒ 立刻失败, 不等密码)。
run_target_sudo() {
  if [ "$(id -u)" = "0" ]; then
    # root 上下文: 先降权到目标用户, 再由它申请提权到 root —— 测的正是
    # "目标用户能不能免密提权", 与探针真实路径一致。
    "$SUDO_BIN" -u "$TARGET_USER" "$SUDO_BIN" -n "$@"
  else
    "$SUDO_BIN" -n "$@"
  fi
}

# 输出里出现这些 ⇒ sudo 要密码 ⇒ 对应的那次提权【没被放行】
needs_password() {
  case "$1" in
    *"a password is required"*|*"password is required"*|\
    *"no tty present"*|*"a terminal is required"*|*"askpass"*) return 0 ;;
    *) return 1 ;;
  esac
}

# 当前上下文根本没有 OpenDirectory(bsexec / 无登录会话)⇒ 提权校验做不了,
# 这种情况下【不能】当成"规则没生效", 也不能当成"通过" —— 只报 UNKNOWN。
no_opendir() {
  printf '%s' "$1" | grep -qE 'unknown user|unable to set runas group'
}

# 规则内容核对(需要 root 才读得到: 0440 root:wheel)
check_rule_content() {
  echo "---- 规则内容核对($RULE_FILE) ----"
  if [ "$(id -u)" != "0" ]; then
    echo "SKIP: 非 root 读不了规则文件(0440 root:wheel) —— 内容核对需要 sudo"
    return 0
  fi
  if [ ! -f "$RULE_FILE" ]; then
    echo "FAIL: $RULE_FILE 不存在"
    return 1
  fi
  ls -l "$RULE_FILE"
  sed 's/^/     /' "$RULE_FILE"
  n=$(grep -c "NOPASSWD: $PM" "$RULE_FILE" || true)
  if [ "$n" = "$EXPECTED_RULES" ]; then
    echo "OK: $EXPECTED_RULES 条白名单规则齐全"
    return 0
  fi
  echo "FAIL: 期望 $EXPECTED_RULES 条白名单规则, 实到 $n 条"
  return 1
}

# 功能校验: 免密提权真跑通 + 非白名单调用仍要密码(证明规则是窄的)
verify_effective() {
  rc_all=0
  echo "---- 功能校验(以 $TARGET_USER 身份申请免密提权) ----"
  # 1) 白名单调用: 应免密提权成功, 且 powermetrics 以 root 身份跑通
  if out=$(run_target_sudo "$PM" -s thermal -n 1 -i 1000 2>&1); then
    echo "OK: $TARGET_USER 免密提权跑通 powermetrics -s thermal"
    printf '%s\n' "$out" | grep 'Current pressure level' | head -1 | sed 's/^/     /' || true
  elif needs_password "$out"; then
    echo "FAIL: 规则没生效(仍要密码) —— $(printf '%s\n' "$out" | head -1)"
    rc_all=1
  elif no_opendir "$out"; then
    echo "UNKNOWN: 当前上下文无法代表 $TARGET_USER 提权(缺 OpenDirectory, 如 bsexec/无登录会话) —— 请在普通登录会话里复验"
    rc_all=1
  else
    echo "FAIL: 免密提权后 powermetrics 未跑通 —— $(printf '%s\n' "$out" | head -1)"
    rc_all=1
  fi
  # 2) 非白名单调用(-o 能让 root 写任意文件): 必须仍要密码 ⇒ 规则是窄的
  if out2=$(run_target_sudo "$PM" -o /tmp/hawkui-should-not-exist.txt -n 1 -i 1000 2>&1); then
    echo "FAIL: 宽规则生效了(-o 被放行)—— 请复核 sudoers 内容"
    rc_all=1
  elif needs_password "$out2"; then
    echo "OK: 非白名单调用(-o)仍需密码 ⇒ 规则是窄的"
  elif no_opendir "$out2"; then
    echo "UNKNOWN: 当前上下文无法代表 $TARGET_USER 提权 —— 窄规则结论待普通登录会话复验"
    rc_all=1
  else
    echo "FAIL: 非白名单调用的结论不明 —— $(printf '%s\n' "$out2" | head -1)"
    rc_all=1
  fi
  rm -f /tmp/hawkui-should-not-exist.txt 2>/dev/null || true
  return $rc_all
}

if [ "$MODE" = check ]; then
  if [ -f "$RULE_FILE" ]; then
    echo "已装: $RULE_FILE"
    cat "$RULE_FILE" 2>/dev/null || echo "(内容不可读 —— 需要 root; 用 sudo sh $0 --check)"
    ls -l "$RULE_FILE"
  else
    echo "未装: $RULE_FILE 不存在"
  fi
  exit 0
fi

if [ "$MODE" = verify ]; then
  if [ "$(id -u)" != "0" ] && [ "$(id -un)" != "$TARGET_USER" ]; then
    echo "当前用户不是 $TARGET_USER 且不是 root —— 无法代表它做提权校验。" >&2
    echo "请用: sudo sh $0 --user $TARGET_USER --verify   (或由 $TARGET_USER 本人直接跑)" >&2
    exit 1
  fi
  rc=0
  check_rule_content || rc=1
  verify_effective || rc=1
  exit "$rc"
fi

if [ "$MODE" = remove ]; then
  if [ -f "$RULE_FILE" ]; then
    mkdir -p "$BACKUP_DIR"
    cp -a "$RULE_FILE" "$BACKUP_DIR/hawkui-powermetrics.$(date -u +%Y%m%dT%H%M%SZ).removed"
    rm -f "$RULE_FILE"
    echo "已移除 $RULE_FILE(备份在 $BACKUP_DIR)"
  else
    echo "未装, 无需移除"
  fi
  exit 0
fi

TMP_RULE=$(mktemp /tmp/hawkui-powermetrics.XXXXXX)
trap 'rm -f "$TMP_RULE"' EXIT
rule_body > "$TMP_RULE"
chmod 440 "$TMP_RULE"

if [ "$MODE" = print ]; then
  echo "---- 将写入 $RULE_FILE ----"
  cat "$TMP_RULE"
  echo "---- 校验 ----"
  visudo -cf "$TMP_RULE"
  exit 0
fi

if [ "$(id -u)" != "0" ]; then
  echo "需要 root(写 /etc/sudoers.d)。请用: sudo sh $0 --user $TARGET_USER" >&2
  exit 1
fi

if ! visudo -cf "$TMP_RULE" >/dev/null; then
  echo "规则校验不通过, 已放弃(没有写入任何东西):" >&2
  visudo -cf "$TMP_RULE" >&2 || true
  exit 1
fi

if [ -f "$RULE_FILE" ] && cmp -s "$TMP_RULE" "$RULE_FILE"; then
  echo "规则已是最新, 无需改动($RULE_FILE)"
else
  if [ -f "$RULE_FILE" ]; then
    mkdir -p "$BACKUP_DIR"
    cp -a "$RULE_FILE" "$BACKUP_DIR/hawkui-powermetrics.$(date -u +%Y%m%dT%H%M%SZ).bak"
    echo "已备份旧规则到 $BACKUP_DIR"
  fi
  install -o root -g wheel -m 440 "$TMP_RULE" "$RULE_FILE"
  echo "已安装 $RULE_FILE"
fi

rc=0
check_rule_content || rc=1
verify_effective || rc=1
exit "$rc"
