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
echo "=== 2) 重启 unit-mac-04 tailscaled ==="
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
echo "完成。下一步：在 fleet-ops 运行"
echo "  tools/apply_tailscale_services.py --apply    # 重新下发 serve"
echo "  tools/apply_tailscale_services.py --check    # 按 MagicDNS 名实测"
