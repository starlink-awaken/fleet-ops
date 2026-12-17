#!/usr/bin/env bash
# push_dual.sh — 告警双通道推送:Bark(到人主路,走 APNs)+ ntfy(内网归档/多设备备用)
# 用法: push_dual.sh "<title>" "<body>"   (notify.py run_external argv 直调,不经 shell 模板)
# 成功判据: Bark=HTTP200&code=200 → 输出 BARK_ACCEPTED;ntfy 失败仅标 NTFY_FAIL 不影响退出码。
# key 存 ~/.config/fleet-ops/bark.key(chmod 600),不入库。
set -u
TITLE="${1:-fleet alert}"
BODY="${2:-}"
DIR="$(cd "$(dirname "$0")" && pwd)"
KEY_FILE="$HOME/.config/fleet-ops/bark.key"

# 1) ntfy(内网归档,尽力而为)
NTFY_OUT=$("$DIR/ntfy_push.sh" "$TITLE" "$BODY" 2>&1) || true
case "$NTFY_OUT" in *NTIFY_ACCEPTED*) NTFY_TAG="NTFY_ACCEPTED";; *) NTFY_TAG="NTFY_FAIL(${NTFY_OUT:0:60})";; esac

# 2) Bark(到人主路)
if [ ! -f "$KEY_FILE" ]; then echo "$NTFY_TAG BARK_FAIL(no-keyfile)"; exit 1; fi
KEY=$(head -1 "$KEY_FILE" | tr -d '[:space:]')
ENC=$(python3 -c "import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1])+'/'+'"'"''"'"' + urllib.parse.quote(sys.argv[2]))" "$TITLE" "$BODY" 2>/dev/null) || { echo "$NTFY_TAG BARK_FAIL(encode)"; exit 1; }
RESP=$(curl -s -m 12 "https://api.day.app/${KEY}/${ENC}?group=fleet-ops&sound=birdsong&level=timeSensitive&isArchive=1" 2>&1)
if echo "$RESP" | grep -q '"code":200'; then
  echo "$NTFY_TAG BARK_ACCEPTED"; exit 0
else
  echo "$NTFY_TAG BARK_FAIL(${RESP:0:80})"; exit 1
fi
