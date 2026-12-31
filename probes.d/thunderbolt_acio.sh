# shellcheck shell=sh
# Thunderbolt Bridge IP 激活时的 ACIO 固件重启速率（内核 panic 前兆，只读，无 exit）。
# 口径（2026-12-31 实测）：仅当 bridge0 为 UP 且绑定了非 169.254 的 IPv4 时才统计近 2m
# `ACIO FW IS READY` 次数并输出 tb_ip_acio_fw_2m；否则输出 0（不发网桥 IP 流量 ⇒ 无 NHI MMIO 风险，
# 同时避免中枢 mac-03 无桥 IP 但空闲固件低频重启造成误报）。超时/读不到整行不输出（不拿 0 冒充）。
case "$(uname -s)" in
  Darwin)
    if ifconfig bridge0 2>/dev/null | awk '/^bridge0:/ { if ($0 ~ /<UP,/) up=1 } /^[[:space:]]*inet / { if ($2 !~ /^169\.254\./) ip=1 } END { exit !(up && ip) }'; then
      _tt=$(mktemp "${TMPDIR:-/tmp}/.fleet-tbacio.XXXXXX" 2>/dev/null)
      if [ -n "$_tt" ]; then
        log show --last 2m --style compact --predicate 'eventMessage CONTAINS[c] "ACIO FW IS READY"' >"$_tt" 2>/dev/null &
        _tp=$!
        ( sleep 3; [ -f "$_tt" ] && kill -TERM "$_tp" 2>/dev/null ) >/dev/null 2>&1 &
        _tk=$!
        wait "$_tp" 2>/dev/null
        _trc=$?
        kill -TERM "$_tk" 2>/dev/null
        if [ "$_trc" = "0" ] && [ -f "$_tt" ]; then
          echo "tb_ip_acio_fw_2m=$(awk '/ACIO FW IS READY/ {n++} END {print n+0}' "$_tt")"
        fi
        rm -f "$_tt"
      fi
    else
      echo "tb_ip_acio_fw_2m=0"
    fi
    ;;
esac
