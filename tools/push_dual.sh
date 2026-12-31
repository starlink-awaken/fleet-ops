#!/usr/bin/env bash
# push_dual.sh v2 — 告警双通道:Bark(APNs 到人主路)+ ntfy(内网归档,8080 直连)
# 用法: push_dual.sh "<title>" "<body>"   (notify.py run_external argv 直调)
# v2 变更(2026-12-17 21:55): ntfy 从 ssh(22)隧道改为 tailnet 8080 直发(ACL 已放行,
#   实测 curl /v1/health healthy:true)——去 ssh 依赖、时延减半。
# key 存 ~/.config/fleet-ops/bark.key(600);ntfy topic 含随机token即认证。
set -u
TITLE="${1:-fleet alert}"
BODY="${2:-}"
KEY_FILE="$HOME/.config/fleet-ops/bark.key"
NTFY_URL="http://100.111.221.105:8080/fleet-crit-c6049c9e"

# 1) ntfy(内网归档,JSON POST,中文无编码障碍)
NJSON=$(python3 -c "
import json,sys
print(json.dumps({'event':'message','topic':'fleet-crit-c6049c9e','title':sys.argv[1],
                  'message':sys.argv[2],'priority':5,'tags':['rotating_light']},ensure_ascii=False))" "$TITLE" "$BODY" 2>/dev/null) || NJSON=""
if [ -n "$NJSON" ]; then
  NRESP=$(curl -s -m 8 -X POST "$NTFY_URL" -H "Content-Type: application/json" -d "$NJSON" 2>&1) || NRESP=""
  case "$NRESP" in *'"id"'*) NTFY_TAG="NTFY_ACCEPTED";; *) NTFY_TAG="NTFY_FAIL(${NRESP:0:60})";; esac
else
  NTFY_TAG="NTFY_FAIL(encode)"
fi

# 2) Bark(到人主路)
if [ ! -f "$KEY_FILE" ]; then echo "$NTFY_TAG BARK_FAIL(no-keyfile)"; exit 1; fi
KEY=$(head -1 "$KEY_FILE" | tr -d '[:space:]')
ENC=$(python3 -c "import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1])+'/'+urllib.parse.quote(sys.argv[2]))" "$TITLE" "$BODY" 2>/dev/null) || { echo "$NTFY_TAG BARK_FAIL(encode)"; exit 1; }
RESP=$(curl -s -m 12 "https://api.day.app/${KEY}/${ENC}?group=fleet-ops&sound=birdsong&level=timeSensitive&isArchive=1" 2>&1)
if echo "$RESP" | grep -q '"code":200'; then
  echo "$NTFY_TAG BARK_ACCEPTED"; exit 0
else
  echo "$NTFY_TAG BARK_FAIL(${RESP:0:80})"; exit 1
fi
