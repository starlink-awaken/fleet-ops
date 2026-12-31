#!/usr/bin/env bash
# push_dual.sh v2.1 — 告警双通道:Bark(APNs 到人主路)+ ntfy(内网归档,tailnet 8080 直连)
# 用法: push_dual.sh "<title>" "<body>"   (notify.py run_external argv 直调)
# v2.1(2026-12-31):
#   - curl 统一 --noproxy '*'，避免任何环境代理干扰 tailnet 或 api.day.app；
#   - ntfy 超时 8s→5s，串行最坏预算 5+12=17s 严格小于 notify.py 的 timeout=20s（消除 20.2s 临界超时误杀）；
#   - URL 路径段 quote(..., safe="")，标题/正文含 '/' 不再拆出多余路径段导致 Bark 400/404；
#   - 每次结果追加一行【零敏感字段】JSON 到 push_dual.log（只记 HTTP/curl 状态码，不记标题/正文/key/topic），
#     解决 notify.py 丢弃 stdout 后 push-rc1/push-error 无法归因的问题。
set -u
TITLE="${1:-fleet alert}"
BODY="${2:-}"
KEY_FILE="${PUSH_DUAL_BARK_KEY_FILE:-$HOME/.config/fleet-ops/bark.key}"
NTFY_URL="${PUSH_DUAL_NTFY_URL:-http://100.111.221.105:8080/fleet-crit-c6049c9e}"
LOG_FILE="${PUSH_DUAL_LOG_FILE:-$HOME/.local/state/fleet-ops/push_dual.log}"

record_log() {
  local rc="$1" nfy="$2" brk="$3"
  [ -n "$LOG_FILE" ] || return 0
  mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null || return 0
  printf '{"ts":%s,"rc":%s,"ntfy":"%s","bark":"%s"}\n' "$(date +%s)" "$rc" "$nfy" "$brk" >> "$LOG_FILE" 2>/dev/null || true
}

# 1) ntfy(JSON POST)
NJSON=$(python3 -c "
import json,sys
print(json.dumps({'event':'message','topic':'fleet-crit-c6049c9e','title':sys.argv[1],
                  'message':sys.argv[2],'priority':5,'tags':['rotating_light']},ensure_ascii=False))" "$TITLE" "$BODY" 2>/dev/null) || NJSON=""
if [ -n "$NJSON" ]; then
  NRAW=$(curl --noproxy '*' -s -m 5 -w $'\n%{http_code}' -X POST "$NTFY_URL" -H "Content-Type: application/json" -d "$NJSON" 2>/dev/null)
  NRC=$?
  NCODE="${NRAW##*$'\n'}"
  if [ "$NRC" -eq 28 ]; then
    NTFY_TAG="NTFY_TIMEOUT"
    NT_ST="timeout"
  elif [ "$NRC" -ne 0 ]; then
    NTFY_TAG="NTFY_FAIL(curl_${NRC})"
    NT_ST="curl_${NRC}"
  elif printf '%s' "$NRAW" | grep -q '"id"'; then
    NTFY_TAG="NTFY_ACCEPTED"
    NT_ST="accepted"
  else
    NTFY_TAG="NTFY_FAIL(http_${NCODE})"
    NT_ST="http_${NCODE}"
  fi
else
  NTFY_TAG="NTFY_FAIL(encode)"
  NT_ST="encode_err"
fi

# 2) Bark(到人主路)
if [ ! -f "$KEY_FILE" ]; then
  echo "$NTFY_TAG BARK_FAIL(no-keyfile)"
  record_log 1 "$NT_ST" "no_keyfile"
  exit 1
fi
KEY=$(head -1 "$KEY_FILE" | tr -d '[:space:]')
ENC=$(python3 -c "import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1],safe='')+'/'+urllib.parse.quote(sys.argv[2],safe=''))" "$TITLE" "$BODY" 2>/dev/null) || {
  echo "$NTFY_TAG BARK_FAIL(encode)"
  record_log 1 "$NT_ST" "encode_err"
  exit 1
}
BRAW=$(curl --noproxy '*' -s -m 12 -w $'\n%{http_code}' "https://api.day.app/${KEY}/${ENC}?group=fleet-ops&sound=birdsong&level=timeSensitive&isArchive=1" 2>/dev/null)
BRC=$?
BCODE="${BRAW##*$'\n'}"
if [ "$BRC" -eq 28 ]; then
  echo "$NTFY_TAG BARK_FAIL(timeout)"
  record_log 1 "$NT_ST" "timeout"
  exit 1
elif [ "$BRC" -ne 0 ]; then
  echo "$NTFY_TAG BARK_FAIL(curl_${BRC})"
  record_log 1 "$NT_ST" "curl_${BRC}"
  exit 1
elif printf '%s' "$BRAW" | grep -q '"code":200'; then
  echo "$NTFY_TAG BARK_ACCEPTED"
  record_log 0 "$NT_ST" "accepted"
  exit 0
else
  echo "$NTFY_TAG BARK_FAIL(http_${BCODE})"
  record_log 1 "$NT_ST" "http_${BCODE}"
  exit 1
fi
