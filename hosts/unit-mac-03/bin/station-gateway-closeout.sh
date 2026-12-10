#!/bin/sh
# station-gateway-closeout.sh —— 站网关判据的**收口**: 一次跑完「两侧证据」并落凭据
#
# 为什么需要它(2026-12-10 实测, 台账 §0.61):
#   §0.31 第三层(「站网关本身不可达」)要开, 需要**两侧**证据:
#     ① 「长跑零误报」= 生产样本流 station-gateway.jsonl 的 **24 小时**窗口
#        (观测器每 5 分钟一个样本 ⇒ 窗口从 2026-12-10T13:31:49 起, 满点 2026-12-11T13:31:49);
#     ② 「不漏报」= **负对照演练**(tools/station_gateway_rehearsal.py: 打 RFC 5737 保留地址
#        ⇒ 三个口径都报 fail ⇒ 证明探测链路真能报出不可达)。
#   ⚠⚠ 原来的断点: 演练产物落在 **/tmp/station-gw-rehearsal-20261210.json**
#     ⇒ ⇒ **重启即丢** ⇒ ⇒ 窗口填满那一刻如果产物没了, 判据评估器会退回「不可判定」
#     ⇒ ⇒ 第三层**永远开不了**, 而且**没有任何人/任何告警会发现**(它只是"没结论")。
#   ⇒⇒ 本脚本把收口做成: ① **当场重跑**一次演练(它是实时探针, 随时可跑)⇒ 产物永远是新鲜的;
#     ② 产物落到**耐久**状态目录(不是 /tmp)⇒ ⇒ 重启也不丢;
#     ③ 窗口不满 ⇒ ⇒ 判据评估器自己 fail-closed ⇒ ⇒ 本脚本照实报「未收口」并**退非 0**。
#
# ⚠ fail-closed: 结论不是 candidate ⇒ ⇒ 退非 0 且**不**留下凭据
#   ⇒ ⇒ 第三层告警面保持关闭 ⇒ ⇒ 绝不用半截数据开告警(§0.32「launchd 假 down」同族教训)。
#
# 约定: 只用 POSIX sh, 无 tab; 幂等(可重复跑); 只读生产样本 + 只写自己的两个产物文件。
#
# 用法:
#   station-gateway-closeout.sh              # 收口(演练 + 评估 + 落凭据)
#   station-gateway-closeout.sh --dry-run    # 只跑评估、不写凭据
set -u

REPO="${STATION_REPO:-$HOME/Project/fleet-ops}"
STATE_DIR="${STATION_STATE_DIR:-$HOME/.local/state/fleet-ops}"
PY="${STATION_PYTHON:-/opt/homebrew/bin/python3}"
REHEARSAL="$STATE_DIR/station-gateway-rehearsal.json"
CREDENTIAL="$STATE_DIR/station-gateway-criterion.json"
DRY_RUN=0

say() {
    printf '%s %s\n' "$(date '+%F %T')" "$*"
}

case "${1:-}" in
    --dry-run) DRY_RUN=1 ;;
    "") ;;
    *) say "用法: $0 [--dry-run]"; exit 2 ;;
esac

if [ ! -d "$REPO" ]; then
    say "仓库不在 $REPO ⇒⇒ 收口失败"
    exit 2
fi
if [ ! -x "$PY" ]; then
    say "解释器 $PY 不可用 ⇒⇒ 收口失败"
    exit 2
fi

mkdir -p "$STATE_DIR"
cd "$REPO" || exit 2

# ── ① 负对照演练(实时跑; 产物落**耐久**目录) ──────────────────────────────
say "演练(负对照 + 正对照)⇒⇒ $REHEARSAL"
if ! "$PY" -B tools/station_gateway_rehearsal.py --state "$REHEARSAL"; then
    say "演练未成立 ⇒⇒ 漏报侧**没有证据** ⇒⇒ 收口失败(第三层保持关闭)"
    exit 1
fi

# ── ② 判据评估(窗口不满 ⇒ 评估器自己判「不可判定」) ─────────────────────
if [ "$DRY_RUN" = "1" ]; then
    say "--dry-run ⇒⇒ 不写凭据"
    "$PY" -B tools/station_gateway_criterion.py --rehearsal "$REHEARSAL"
    exit $?
fi

say "判据评估 ⇒⇒ 凭据 $CREDENTIAL"
if ! "$PY" -B tools/station_gateway_criterion.py --rehearsal "$REHEARSAL" --decide "$CREDENTIAL"; then
    say "评估器退非 0 ⇒⇒ 证据不齐 ⇒⇒ 收口失败(第三层保持关闭)"
    exit 1
fi

# ⚠ 评估器退 0 **不等于**结论是 candidate(样本不足时它也退 0, 但不写凭据)
#   ⇒ ⇒ 这里以**凭据文件是否真的写出来**为准 ⇒ ⇒ 判据成立与否只看证据。
if [ ! -s "$CREDENTIAL" ]; then
    say "凭据没写出来 ⇒⇒ 结论不是 candidate(窗口未满/证据不齐)⇒⇒ 第三层保持关闭"
    exit 1
fi

say "收口完成 ⇒⇒ 第三层判据凭据已落盘 ⇒⇒ 告警面可以生效"
exit 0
