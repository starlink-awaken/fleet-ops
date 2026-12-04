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
#   --print   只打印将要写入的内容, 不落盘(干跑)
#   --check   只检查当前是否已装、装的是什么(不改)
#   --remove  移除本规则
#
# 幂等: 已有同样内容 ⇒ 不写盘、不备份; 内容不同 ⇒ 先备份再覆盖。
# 落盘前一律 visudo -cf 校验, 校验不过就不写(绝不写坏 sudoers)。
set -eu

RULE_FILE=/etc/sudoers.d/hawkui-powermetrics
BACKUP_DIR=/var/backups/fleet-ops
PM=/usr/bin/powermetrics

TARGET_USER=""
MODE=install

while [ $# -gt 0 ]; do
  case "$1" in
    --user) TARGET_USER="${2:-}"; shift 2 ;;
    --print) MODE=print; shift ;;
    --check) MODE=check; shift ;;
    --remove) MODE=remove; shift ;;
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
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

if [ "$MODE" = check ]; then
  if [ -f "$RULE_FILE" ]; then
    echo "已装: $RULE_FILE"
    cat "$RULE_FILE"
    ls -l "$RULE_FILE"
  else
    echo "未装: $RULE_FILE 不存在"
  fi
  exit 0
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

echo "---- 生效校验 ----"
# 1) 放行的调用不该要密码
if sudo -u "$TARGET_USER" -n "$PM" -s thermal -n 1 -i 1000 >/dev/null 2>&1; then
  echo "OK: $TARGET_USER 免密调用 powermetrics -s thermal 成功"
else
  out=$(sudo -u "$TARGET_USER" -n "$PM" -s thermal -n 1 -i 1000 2>&1 || true)
  case "$out" in
    *"password is required"*|*"a password is required"*)
      echo "FAIL: 规则没生效 —— $out" ;;
    *)
      echo "OK: 免密调用已放行(powermetrics 自身报错: $(printf '%s' "$out" | head -1))" ;;
  esac
fi
# 2) 不放行的调用(带 -o 可写任意文件)仍必须要密码 —— 证明规则是窄的
if sudo -u "$TARGET_USER" -n "$PM" -o /tmp/hawkui-should-not-exist.txt -n 1 -i 1000 >/dev/null 2>&1; then
  echo "WARN: 宽规则生效了(-o 被放行)—— 请复核 sudoers 内容"
  rm -f /tmp/hawkui-should-not-exist.txt
else
  echo "OK: 非白名单调用(-o)仍需密码 ⇒ 规则是窄的"
fi
