#!/bin/bash
# VIP 安全撤除 —— 绕开 `tailscale serve --service=off` 的缺陷
#
# ## 为什么需要它
# 实测（2026-12-12）：`tailscale serve --service=svc:<name> off` 返回
#   error: failed to remove web serve: handler does not exist
# 对 svc:cockpit、svc:world-observatory 均复现。这是 serve 对 svc 的实现缺陷，
# 不是权限问题。⇒ **不能靠 CLI 的 off 下线 VIP**。
#
# ## 正确路径（按破坏性从小到大）
#   1) **停访问**：控制面 PUT 把 ports 改成 []（服务定义还在，只是没有端口）
#      —— 这是最可逆的，随时可以改回来
#   2) **删定义**：DELETE 服务（VIP IP 释放，不可逆但可重建）
#
# 本工具默认只做 1)，2) 需要显式 --delete。
#
# ## 安全闸（grilling Q9 共识：强制干跑 + 二次确认）
#   - 默认**干跑**，只打印将要做什么
#   - `--apply` 才执行，且必须用 `--confirm <服务全名>` 二次确认
#   - 执行前 dump 当前定义到本地文件（可回滚）
#   - 执行后验证：VIP 域名不再返回 200
#
# ## 用法
#   bash tools/vip-retire.sh svc:world-observatory                    # 干跑
#   bash tools/vip-retire.sh svc:world-observatory --apply \
#        --confirm svc:world-observatory                              # 真执行
#   bash tools/vip-retire.sh svc:world-observatory --apply \
#        --confirm svc:world-observatory --delete                     # 连定义一起删

set -uo pipefail

API="https://api.tailscale.com/api/v2/tailnet/-"
TSKEY="${TSKEY:-}"
STAMP=$(date +%Y%m%dT%H%M%SZ)
BACKUP_DIR="${HOME}/.local/state/fleet-ops/vip-backups"

usage() {
  sed -n '2,30p' "${BASH_SOURCE[0]}" | sed 's/^# \?//'
  exit 2
}

NAME=""; APPLY=0; CONFIRM=""; DO_DELETE=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply)    APPLY=1 ;;
    --confirm)  CONFIRM="${2:-}"; shift ;;
    --confirm=*) CONFIRM="${1#--confirm=}" ;;
    --delete)   DO_DELETE=1 ;;
    -h|--help)  usage ;;
    -*)         echo "未知参数: $1" >&2; usage ;;
    *)          NAME="$1" ;;
  esac
  shift
done

[[ -n "$NAME" ]] || usage
[[ "$NAME" == svc:* ]] || { echo "[FAIL] 服务名必须是全名 svc:<name>（短名无效）" >&2; exit 2; }
[[ -n "$TSKEY" ]] || { echo "[FAIL] 需要 TSKEY（Tailscale Admin API key）" >&2; exit 2; }

api() { # api <METHOD> <path> [body]
  local m="$1" p="$2" b="${3:-}"
  if [[ -n "$b" ]]; then
    curl -s --noproxy '*' --max-time 25 -X "$m" \
      -H "Authorization: Bearer $TSKEY" -H "Content-Type: application/json" \
      -d "$b" "$API$p" -w '\n%{http_code}'
  else
    curl -s --noproxy '*' --max-time 25 -X "$m" \
      -H "Authorization: Bearer $TSKEY" "$API$p" -w '\n%{http_code}'
  fi
}

echo "════ VIP 撤除 ════"
echo "  服务:   $NAME"
echo "  模式:   $( ((APPLY)) && echo "执行" || echo "干跑（默认）" )"
echo "  动作:   $( ((DO_DELETE)) && echo "改 ports 为空 + 删除服务定义" || echo "仅改 ports 为空（保留定义，可回滚）" )"
echo

echo "── 1) 读取当前定义 ──"
RESP=$(api GET "/services/$NAME")
CODE=$(printf '%s' "$RESP" | tail -1)
BODY=$(printf '%s' "$RESP" | sed '$d')
if [[ "$CODE" != "200" ]]; then
  echo "  [FAIL] 读取失败 HTTP $CODE: $(printf '%s' "$BODY" | head -c 160)" >&2
  exit 3
fi
echo "  $(printf '%s' "$BODY" | head -c 300)"

echo
echo "── 2) 备份到本地（可回滚）──"
mkdir -p "$BACKUP_DIR"
BK="$BACKUP_DIR/${NAME//:/_}-$STAMP.json"
printf '%s' "$BODY" > "$BK"
echo "  $BK"

if (( ! APPLY )); then
  echo
  echo "── 干跑结束 ──"
  echo "  将执行: PUT /services/$NAME   body.ports = []"
  (( DO_DELETE )) && echo "  然后:   DELETE /services/$NAME"
  echo
  echo "  真执行需要：--apply --confirm $NAME"
  echo "  ⚠ 这会**停止对该 VIP 的访问**（服务定义还在，可改回来）"
  exit 0
fi

if [[ "$CONFIRM" != "$NAME" ]]; then
  echo "  [FAIL] 二次确认不匹配。需要 --confirm $NAME（你给的是 '${CONFIRM}'）" >&2
  exit 4
fi

echo
echo "── 3) 执行：把 ports 置空 ──"
# PUT 更新已存在服务必须带 addrs（否则 400 addrs must contain 2 elements）
BODY_NEW=$(printf '%s' "$BODY" | python3 -c '
import sys, json
d = json.load(sys.stdin)
d["ports"] = []
print(json.dumps(d, ensure_ascii=False))
' 2>/dev/null)
if [[ -z "$BODY_NEW" ]]; then
  echo "  [FAIL] 构造请求体失败" >&2; exit 5
fi
RESP=$(api PUT "/services/$NAME" "$BODY_NEW")
CODE=$(printf '%s' "$RESP" | tail -1)
echo "  HTTP $CODE  $(printf '%s' "$RESP" | sed '$d' | head -c 200)"
[[ "$CODE" == "200" ]] || { echo "  [FAIL] 置空失败" >&2; exit 6; }

if (( DO_DELETE )); then
  echo
  echo "── 4) 删除服务定义 ──"
  RESP=$(api DELETE "/services/$NAME")
  CODE=$(printf '%s' "$RESP" | tail -1)
  echo "  HTTP $CODE"
  [[ "$CODE" == "200" ]] || { echo "  [FAIL] 删除失败（定义仍在，ports 已空）" >&2; exit 7; }
fi

echo
echo "── 5) 验证：域名不应再返回 200 ──"
SHORT="${NAME#svc:}"
HOST="${SHORT}.starling-lungfish.ts.net"
C=$(curl -s --noproxy '*' --max-time 12 -o /dev/null -w '%{http_code}' "http://$HOST/" 2>/dev/null)
echo "  http://$HOST/ -> $C"
if [[ "$C" == "200" ]]; then
  echo "  [WARN] 仍返回 200 —— 可能有其他宿主仍在代理，需人工排查" >&2
else
  echo "  [OK] 已不可访问（$C）"
fi

echo
echo "回滚: 用备份重建 ——"
echo "  PUT /services/$NAME   body = $(basename "$BK") 的内容（把 ports 改回原值）"
