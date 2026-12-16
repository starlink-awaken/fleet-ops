#!/bin/bash
# 统一维护 fleet 内 Mac 的 LM Studio / llmster。
#
# 关键教训（2026-12-16 实测）：
#   - LM Studio.app 绝不能用 tar/ditto 跨机分发 —— 会破坏代码签名，导致
#     `lms` 报 "No valid installation found"，GUI 进程虽起但 API server 不开。
#     app 必须每机用官方 DMG 安装。
#   - headless 能力由 llmster daemon 提供（新版 CLI f2451dc 依赖它）。llmster
#     是独立二进制+runtime，codesign 有效，可用 tar 从已装节点分发到同架构节点。
#
# 用法:
#   upgrade-lmstudio.sh llmster <源节点SSH> <目标节点...>   # 分发/修复 llmster（headless）
#   upgrade-lmstudio.sh check  <节点...>                    # 检查各机 app/llmster/API 状态
#   upgrade-lmstudio.sh dmg <官方DMG本地路径> <节点...>      # 从官方 DMG 安装 app（需人工下载 DMG）
set -euo pipefail
MODE="${1:?模式: llmster | check | dmg}"; shift

case "$MODE" in
  check)
    for T in "$@"; do
      echo "=== $T ==="
      ssh -o BatchMode=yes -o ConnectTimeout=12 -o ControlPath=none "$T" \
        'echo -n "app="; defaults read "/Applications/LM Studio.app/Contents/Info" CFBundleShortVersionString 2>/dev/null || echo NONE;
         echo -n "app_sign="; [ -z "$(codesign -v "/Applications/LM Studio.app" 2>&1)" ] && echo VALID || echo WARN;
         echo -n "llmster="; find -L ~/.lmstudio/llmster -maxdepth 3 -name llmster -type f 2>/dev/null | head -1 | xargs -n1 basename 2>/dev/null || echo NONE;
         echo -n "port1234="; lsof -nP -iTCP:1234 -sTCP:LISTEN 2>/dev/null | grep -c LISTEN || echo 0'
    done
    ;;

  llmster)
    SRC="${1:?源节点 SSH 目标（需已装 llmster）}"; shift
    TARGETS=("$@")
    echo "=== 从 $SRC 拉取 llmster runtime ==="
    TMP=$(mktemp -d /tmp/llmster-XXXX)
    ssh -o BatchMode=yes -o ConnectTimeout=12 -o ControlPath=none "$SRC" \
      "cd ~/.lmstudio && tar cf - llmster" | tar xf - -C "$TMP"
    BIN=$(find "$TMP/llmster" -maxdepth 3 -name llmster -type f | head -1)
    [ -n "$BIN" ] || { echo "源节点无 llmster 二进制"; exit 1; }
    VER=$("$BIN" --version 2>&1 | head -1)
    echo "llmster 版本: $VER"
    for T in "${TARGETS[@]}"; do
      echo "=== 分发 llmster → $T ==="
      tar cf - -C "$TMP" llmster | ssh -o BatchMode=yes -o ConnectTimeout=12 -o ControlPath=none "$T" \
        "cd ~/.lmstudio && tar xf - && \
         B=\$(find ~/.lmstudio/llmster -maxdepth 3 -name llmster -type f | head -1) && \
         printf '{\"path\":\"%s\",\"argv\":[],\"cwd\":\"%s\"}' \"\$HOME/.lmstudio/llmster/0.1.4-1/llmster\" \"\$(dirname \"\$B\")\" \
           > ~/.lmstudio/.internal/llmster-install-location.json && \
         rm -f ~/.lmstudio/.internal/llmster-pid.lock && \
         echo READY-\$(\"\$B\" --version 2>&1 | head -1)"
      # 启动 headless API server
      ssh -o BatchMode=yes -o ConnectTimeout=12 -o ControlPath=none "$T" \
        "~/.lmstudio/bin/lms server start 2>&1 | head -2; \
         sleep 3; echo -n 'API='; curl -s --noproxy '*' --max-time 5 http://127.0.0.1:1234/v1/models -o /dev/null -w '%{http_code}\n'"
    done
    rm -rf "$TMP"
    ;;

  dmg)
    DMG="${1:?官方 DMG 本地路径}"; shift
    [ -f "$DMG" ] || { echo "DMG 不存在: $DMG"; exit 1; }
    echo "=== 验证 DMG ==="
    hdiutil verify "$DMG" 2>&1 | tail -1
    for T in "$@"; do
      echo "=== 安装官方 DMG → $T ==="
      BNAME=$(basename "$DMG")
      scp -o BatchMode=yes -o ConnectTimeout=12 -o ControlPath=none "$DMG" "$T:/tmp/$BNAME" >/dev/null
      ssh -o BatchMode=yes -o ConnectTimeout=25 -o ControlPath=none "$T" \
        "MP=\$(hdiutil attach /tmp/$BNAME -nobrowse -noverify 2>/dev/null | /usr/bin/grep Volumes | awk -F'\\t' '{print \$3}' | head -1); \
         rm -rf '/Applications/LM Studio.app'; \
         /usr/bin/ditto \"\$MP/LM Studio.app\" '/Applications/LM Studio.app'; \
         hdiutil detach \"\$MP\" >/dev/null 2>&1; \
         xattr -dr com.apple.quarantine '/Applications/LM Studio.app' 2>/dev/null || true; \
         echo -n 'installed='; defaults read '/Applications/LM Studio.app/Contents/Info' CFBundleShortVersionString 2>/dev/null; \
         echo -n ' sign='; [ -z \"\$(codesign -v '/Applications/LM Studio.app' 2>&1)\" ] && echo VALID || echo WARN"
    done
    ;;
esac
echo "=== 完成 ==="
