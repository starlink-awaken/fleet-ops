#!/bin/bash
# 统一升级 fleet 内 Mac 的 LM Studio。
# 策略：从版本最新的节点打包 app → 分发到其它节点（绕开公网 696MB 慢下载）。
# 用法: upgrade-lmstudio.sh <源节点SSH目标> <目标节点...>
# 例:   upgrade-lmstudio.sh xiamingxing@192.168.77.204 unit-mac-01 xiamingxing@192.168.77.200
set -euo pipefail
SRC="${1:?源节点 SSH 目标}"; shift
TARGETS=("$@")
APP="LM Studio.app"

echo "=== 从 $SRC 拉取最新版本 app ==="
TMP=$(mktemp -d /tmp/lm-app-XXXX)
ssh -o BatchMode=yes -o ConnectTimeout=12 -o ControlPath=none "$SRC" \
  "cd /Applications && tar cf - '$APP'" | tar xf - -C "$TMP"
VER=$(defaults read "$TMP/$APP/Contents/Info" CFBundleShortVersionString 2>/dev/null || echo UNKNOWN)
echo "源版本: $VER"

for T in "${TARGETS[@]}"; do
  echo "=== 分发 $VER → $T ==="
  tar cf - -C "$TMP" "$APP" | ssh -o BatchMode=yes -o ConnectTimeout=12 -o ControlPath=none "$T" \
    "cd /Applications && rm -rf '$APP' && tar xf - && \
     mkdir -p ~/.lmstudio/bin && \
     cp '/Applications/$APP/Contents/Resources/app/.webpack/lms' ~/.lmstudio/bin/lms && \
     chmod +x ~/.lmstudio/bin/lms && \
     echo DONE-\$(defaults read '/Applications/$APP/Contents/Info' CFBundleShortVersionString 2>/dev/null)"
done
rm -rf "$TMP"
echo "=== 全部完成 ==="
