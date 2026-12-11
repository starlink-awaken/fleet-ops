#!/bin/bash
# fleet-gateway 自动部署器 —— 让运维中枢自助上线 nginx 配置，不再需要人输 sudo。
#
# 为什么需要它：
#   nginx master 以 root 运行，/etc/nginx/conf.d 属 root:root 755，
#   `nginx -t` 与 reload 都必须 root。ops 用户 sudo 需密码 ⇒ 每次改配置都要人介入。
#
# 机制：**暂存 -> 拷贝 -> 校验 -> 失败回滚**
#   1. ops 只需把新配置写到 ~/gateway/fleet-gateway.conf （无需 root）
#   2. 本脚本（root，systemd timer 每分钟）发现暂存内容变了：
#        a. 备份当前已生效配置
#        b. 拷贝暂存 -> /etc/nginx/conf.d/
#        c. `nginx -t`
#            成功 -> reload，记录 hash
#            失败 -> **立刻恢复备份**，绝不 reload（nginx 继续跑旧配置）
#
# 为什么不用符号链接：Ubuntu 的 AppArmor 对 nginx 只放行 /etc/nginx/**，
#   链接到 /home/ops 下可能被拒。拷贝方式无此问题，且回滚路径更直接。
#
# 安全边界：
#   - 只处理 fleet-gateway.conf 一个文件，不碰 conf.d 下其他配置
#   - 校验失败不 reload，站点不会挂
#   - 保留 last-good 副本，可 --rollback
#   - 全部动作写日志
#
# 用法：
#   fleet-gateway-reload              # 有变更才动作（timer 调）
#   fleet-gateway-reload --force      # 强制重新校验并 reload
#   fleet-gateway-reload --status     # 查看状态（无需 root）
#   fleet-gateway-reload --rollback   # 回滚到 last-good

set -uo pipefail

STAGED="/home/ops/gateway/fleet-gateway.conf"
CONF="/etc/nginx/conf.d/fleet-gateway.conf"
STATE_DIR="/var/lib/fleet-gateway"
HASH_FILE="$STATE_DIR/last-applied.sha256"
GOOD_FILE="$STATE_DIR/last-good.conf"
LOG="/var/log/fleet-gateway-reload.log"
LOCK="/run/fleet-gateway-reload.lock"

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$LOG" 2>/dev/null || true; }
sha() { sha256sum "$1" 2>/dev/null | cut -d' ' -f1; }

if [[ "${1:-}" == "--status" ]]; then
    echo "staged    : $STAGED  $(sha "$STAGED" || echo 缺失)"
    echo "installed : $CONF    $(sha "$CONF" || echo 缺失)"
    echo "applied   : $(cat "$HASH_FILE" 2>/dev/null || echo 未记录)"
    echo "last-good : $(sha "$GOOD_FILE" || echo 无)"
    echo "timer     : $(systemctl is-active fleet-gateway-reload.timer 2>/dev/null || echo 未知)"
    echo "nginx     : $(systemctl is-active nginx 2>/dev/null)"
    echo "--- 最近 10 行日志 ---"
    tail -10 "$LOG" 2>/dev/null || echo "(无日志)"
    exit 0
fi

[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo "需要 root（timer 会自动以 root 运行）" >&2; exit 2; }

exec 9>"$LOCK" || exit 1
flock -n 9 || exit 0                     # 上一轮未结束，跳过本轮
mkdir -p "$STATE_DIR"

restore_good() {
    if [[ -f "$GOOD_FILE" ]]; then
        cp "$GOOD_FILE" "$CONF"
        log "RESTORE 已恢复 last-good ($(sha "$CONF"))"
    fi
}

if [[ "${1:-}" == "--rollback" ]]; then
    [[ -f "$GOOD_FILE" ]] || { echo "没有 last-good 可回滚" >&2; exit 1; }
    cp "$GOOD_FILE" "$STAGED"
    cp "$GOOD_FILE" "$CONF"
    log "ROLLBACK 已回滚到 last-good"
    exit 0
fi

[[ -f "$STAGED" ]] || exit 0             # 没有暂存内容，什么都不做

CUR=$(sha "$STAGED")
APPLIED=$(cat "$HASH_FILE" 2>/dev/null || echo "")
[[ "${1:-}" == "--force" || "$CUR" != "$APPLIED" ]] || exit 0

# 第一份 last-good：安装后首次运行时，当前生效配置就是已知良好
[[ -f "$GOOD_FILE" ]] || cp "$CONF" "$GOOD_FILE" 2>/dev/null || true
[[ -f "$GOOD_FILE" ]] || cp "$STAGED" "$GOOD_FILE" 2>/dev/null || true

BACKUP="$STATE_DIR/pre-apply.conf"
cp "$CONF" "$BACKUP" 2>/dev/null || true

# 关键：只替换这一个文件，然后校验整份配置
if ! install -m 0644 -o root -g root "$STAGED" "$CONF" 2>/dev/null; then
    log "FAIL 无法写入 $CONF"
    exit 5
fi

if ! ERR=$(nginx -t 2>&1); then
    # 校验失败：立刻把刚装上去的坏配置换回来，绝不 reload
    [[ -f "$BACKUP" ]] && cp "$BACKUP" "$CONF"
    log "REJECT 校验失败，已回滚，nginx 继续跑旧配置: $(echo "$ERR" | tail -2 | tr '\n' ' ')"
    echo "$ERR" | tail -5 >&2
    exit 3
fi

cp "$CONF" "$GOOD_FILE" 2>/dev/null || true

if systemctl reload nginx; then
    echo "$CUR" >"$HASH_FILE"
    log "RELOAD ok ${CUR:0:12}（校验通过，已生效）"
    exit 0
else
    log "FAIL reload 失败 ${CUR:0:12}"
    exit 4
fi
