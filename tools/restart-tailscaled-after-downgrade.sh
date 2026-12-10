#!/usr/bin/env bash
# 降级 tailscaled 到 1.104.5 后重启，使其生效。
#
# 背景：tailscaled 1.106.4 在 macOS 上 serve 功能整体失效
#   - HTTP serve 全部 404（含最小案例）
#   - HTTPS serve 全部 000，日志报 `http: TLS handshake error ... no SNI ServerName`
#   - 官方 issue: tailscale#23024（v1.106 不与旧客户端兼容）、tailscale#10977（serve 残留 404）
# 对照：unit-mac-03 的 1.104.5 serve 完全正常。
#
# 前置：两台机器的 /opt/homebrew/bin/{tailscale,tailscaled} 已指向 1.104.5
#       （本脚本会先校验，不符则中止）
#
# 用法：bash tools/restart-tailscaled-after-downgrade.sh
# 影响：MBP 的 tailnet 断约 5-10 秒；unit-mac-04 经 SSH 重启，SSH 会话会断但自动恢复。

set -euo pipefail

WANT="1.104.5"
FAILED=0

check_link() {
  local host="$1" prefix="$2"
  local out
  if [ -n "$host" ]; then
    out=$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" 'readlink /opt/homebrew/bin/tailscaled' 2>/dev/null || true)
  else
    out=$(readlink /opt/homebrew/bin/tailscaled 2>/dev/null || true)
  fi
  printf '  %-14s tailscaled -> %s\n' "$prefix" "${out:-<missing>}"
  case "$out" in
    *"$WANT"*) return 0 ;;
    *) return 1 ;;
  esac
}

echo "=== 1) 校验 symlink 指向 $WANT ==="
check_link "" "MBP" || FAILED=1
check_link "unit-mac-04" "unit-mac-04" || FAILED=1
if [ "$FAILED" -ne 0 ]; then
  echo "中止：symlink 未指向 $WANT，先修正再运行本脚本。" >&2
  exit 1
fi

echo
echo "=== 2) 修正 serve target 为 IPv4（幂等）==="
# 教训：target 写 http://localhost:PORT 时，macOS 会优先解析到 IPv6 ::1，
# 而本地模型服务通常只监听 IPv4 127.0.0.1 ⇒ serve 返回 502。必须显式写 127.0.0.1。
serve_fix() {
  local host="$1"; shift
  local ts="/opt/homebrew/bin/tailscale"
  if [ -n "$host" ]; then
    ts="ssh -o BatchMode=yes -o ConnectTimeout=10 $host $ts --socket=/var/run/tailscale.brew.sock"
  fi
  local p
  for p in "$@"; do
    ${ts} serve --bg --http="$p" "http://127.0.0.1:$p" >/dev/null 2>&1 \
      && printf '  %-14s :%s -> 127.0.0.1:%s\n' "${host:-MBP}" "$p" "$p"
  done
}
serve_fix "" 8000 1234 11434 18080
serve_fix "unit-mac-04" 9000

echo
echo "=== 3) 重启 unit-mac-04 tailscaled ==="
echo "    （SSH 会断开，属正常；tailscaled 会在数秒内重新上线）"
ssh -t unit-mac-04 'sudo launchctl kickstart -k system/com.tailscale.tailscaled' || true
sleep 8

echo
echo "=== 3) 重启 MBP tailscaled ==="
echo "    （本机 tailnet 会断约 5-10 秒）"
sudo launchctl kickstart -k system/com.tailscale.brew
sleep 8

echo
echo "=== 4) 校验实际运行版本 ==="
for target in "" "unit-mac-04"; do
  if [ -n "$target" ]; then
    ver=$(ssh -o BatchMode=yes -o ConnectTimeout=15 "$target" '/opt/homebrew/bin/tailscale version 2>/dev/null | head -1' || echo "<无响应>")
    printf '  %-14s %s\n' "unit-mac-04" "$ver"
  else
    ver=$(/opt/homebrew/bin/tailscale version 2>/dev/null | head -1 || echo "<无响应>")
    printf '  %-14s %s\n' "MBP" "$ver"
  fi
done

echo
echo "=== 5) 校验 serve 是否真正加载 ==="
probe() {
  local host="$1" name="$2" port="$3" path="${4:-/v1/models}"
  local code
  if [ -n "$host" ]; then
    code=$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" \
      "curl -s --max-time 8 -o /dev/null -w '%{http_code}' http://$name:$port$path" 2>/dev/null || echo ERR)
  else
    code=$(curl -s --max-time 8 -o /dev/null -w '%{http_code}' "http://$name:$port$path" 2>/dev/null || echo ERR)
  fi
  printf '  %-26s %s\n' "$name:$port$path" "$code"
}

MBP_NAME="mobile-mac-01.starling-lungfish.ts.net"
U4_NAME="unit-mac-04.starling-lungfish.ts.net"
for p in 8000 1234 11434 18080; do probe "" "$MBP_NAME" "$p"; done
# 8888 是纯 http.server 对照: 用 / 路径, 其 200 证明"tailscaled 能反代任意本地服务"
probe "" "$MBP_NAME" 8888 "/"
probe "unit-mac-04" "$U4_NAME" 9000

echo
echo "期望：以上全部 200。若仍 404，请再运行本脚本一次（首轮重启时旧格式配置可能未被采纳）。"
echo "后续：tools/apply_tailscale_services.py --check   # 按 MagicDNS 名全量实测"

echo
echo "=== 6) 诊断: serve 502 时 tailscaled 在连哪里 ==="
TPID=$(pgrep -f "tailscaled --state" | head -1)
echo "  tailscaled PID=$TPID"
# 触发一次 502 请求，然后看 tailscaled 的出站连接
curl --noproxy '*' -s --max-time 6 -o /dev/null -w '  触发请求 code=%{http_code}\n' \
  "http://mobile-mac-01.starling-lungfish.ts.net:8000/v1/models" 2>/dev/null
lsof -a -p "$TPID" -iTCP -nP 2>/dev/null | tail -6 | sed 's/^/    /'
echo "  (若出现 127.0.0.1:7890 说明 serve 走了 Clash 代理；若出现 127.0.0.1:8000 说明直连)"
