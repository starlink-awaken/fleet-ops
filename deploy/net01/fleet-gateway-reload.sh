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

# ⚠ fail-closed（codex 第三轮 2.5）：原来写日志失败 `2>/dev/null || true` 全吞 ⇒
#   网关重载这种关键动作，日志写不进去却没有任何迹象。改为失败时 stderr 留痕
#   （systemd timer 的输出进 journal），仍不阻断主流程。
log() {
  if ! printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$LOG"; then
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "[WARN] 日志写入失败($LOG): $*" >&2
  fi
}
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

# 第一份 last-good：安装后首次运行时，当前生效配置就是已知良好。
# ⚠ fail-closed（codex 第四轮 2.5）：原来两次 cp 都 2>/dev/null||true 静默——
#   若两者都失败，last-good 缺失，--rollback 无安全网却毫无迹象。
#   改为：优先用当前生效配置，其次暂存；两者都失败则拒绝安装（无回滚保护）。
if [[ ! -f "$GOOD_FILE" ]]; then
    if ! cp "$CONF" "$GOOD_FILE" 2>/dev/null; then
        if ! cp "$STAGED" "$GOOD_FILE"; then
            log "FAIL 无法建立 last-good 基线 $GOOD_FILE，拒绝安装（无回滚保护）"
            echo "无法建立 $GOOD_FILE，中止（无回滚保护）" >&2
            exit 6
        fi
    fi
fi

BACKUP="$STATE_DIR/pre-apply.conf"
# ⚠ fail-closed（codex 第三轮 2.5）：原来 `cp ... 2>/dev/null || true` 把备份失败吞掉，
#   但下面 nginx -t 失败时回滚 **依赖这份备份**（line 99）。备份失败还继续装新配置
#   ⇒ 坏配置一旦校验失败将无备份可回滚。改为：备份失败则**装配置前就阻断**。
if ! cp "$CONF" "$BACKUP"; then
    log "FAIL 无法备份当前配置到 $BACKUP，拒绝安装新配置（避免校验失败时无回滚）"
    echo "无法备份 $CONF → $BACKUP，中止（无回滚保护）" >&2
    exit 6
fi

# 关键：只替换这一个文件，然后校验整份配置
if ! install -m 0644 -o root -g root "$STAGED" "$CONF" 2>/dev/null; then
    log "FAIL 无法写入 $CONF"
    exit 5
fi

if ! ERR=$(nginx -t 2>&1); then
    # 校验失败：立刻把刚装上去的坏配置换回来，绝不 reload
    # ⚠ fail-closed（codex 第四轮 2.5）：原来 [[ -f ]] && cp 未检查返回值，
    #   恢复失败仍记『已回滚』，给出不准确状态。改为检查恢复结果：
    #   恢复成功 → REJECT + exit 3；恢复失败 → CRITICAL 告警 + exit 8（需人工介入）。
    if [[ -f "$BACKUP" ]] && cp "$BACKUP" "$CONF"; then
        log "REJECT 校验失败，已回滚，nginx 继续跑旧配置: $(echo "$ERR" | tail -2 | tr '\n' ' ')"
        echo "$ERR" | tail -5 >&2
        exit 3
    else
        log "CRITICAL 校验失败且回滚失败，磁盘 $CONF 仍是坏配置，需人工介入: $(echo "$ERR" | tail -2 | tr '\n' ' ')"
        echo "CRITICAL 回滚失败，磁盘 $CONF 仍是不可用配置，需人工介入" >&2
        echo "$ERR" | tail -5 >&2
        exit 8
    fi
fi

# ⚠ fail-closed（codex 第四轮 2.5）：原来 cp GOOD_FILE 2>/dev/null||true 静默——
#   更新失败仍 reload 并写 applied hash，之后 --rollback 会取到缺失/陈旧的 last-good。
#   改为：更新失败则回滚到 pre-apply 备份、拒绝 reload（同步 applied hash 不写入）。
if ! cp "$CONF" "$GOOD_FILE"; then
    log "FAIL 无法更新 last-good $GOOD_FILE，回滚到 pre-apply 并拒绝 reload"
    if ! cp "$BACKUP" "$CONF"; then
        log "CRITICAL 无法更新 last-good 且回滚失败，磁盘 $CONF 仍是新配置，需人工介入"
        echo "CRITICAL 回滚失败，需人工介入" >&2
        exit 8
    fi
    echo "无法更新 last-good，已回滚到 pre-apply，中止 reload" >&2
    exit 7
fi

if systemctl reload nginx; then
    echo "$CUR" >"$HASH_FILE"
    log "RELOAD ok ${CUR:0:12}（校验通过，已生效）"
    exit 0
else
    log "FAIL reload 失败 ${CUR:0:12}"
    exit 4
fi
