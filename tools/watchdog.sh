#!/bin/sh
# 外部看门狗:部署在一台公网 VPS 上,盯"心跳是否还在到达"。回答"整个家/实验网都断了怎么办"。
#
# 工作方式:
#   hub 上的 `heartbeat.py beat NAME --push <本 VPS 的 ssh 别名>` 会把心跳文件写到本机 ~/.fleet-ops/hb/NAME.json。
#   本脚本由 cron 每 5 分钟跑一次,按文件 mtime 判断是否超时,超时则推送一条消息。
#
# 配置(都在 VPS 本机、不入仓):
#   ~/.fleet-ops/watchdog.conf   每行 `名字=TTL秒`,例如  fleet-collect=600 ;未列出的名字用 DEFAULT_TTL
#   ~/.fleet-ops/push-url        推送 URL,其中 {msg} 会被替换为 URL 编码后的消息
#
# 部署示例(crontab -e):  */5 * * * * $HOME/.fleet-ops/watchdog.sh >>$HOME/.fleet-ops/watchdog.log 2>&1
#
# 2026-12-21: DERP 906 外部探针复用本看门狗的既有调度，不另建 cron。
# 2026-12-22: 多 Region 观察器只提供显式开关，默认关闭，避免形成第二套告警链。
set -eu

BASE="${HOME}/.fleet-ops"
HB="${BASE}/hb"
CONF="${BASE}/watchdog.conf"
URLFILE="${BASE}/push-url"
DEFAULT_TTL=900
GRACE_NUM=3   # 超时倍数 = GRACE_NUM/2 = 1.5,与 config/heartbeats.toml 的 grace 一致
REPEAT_AFTER=3600

# Fleet Ops 采集器的独立心跳文件。它不在 $HB 目录中,但仍由同一看门狗负责。
FLEET_HB="${FLEET_HB:-/var/lib/work-agent-fleet-heartbeat/state.json}"
# DERP 906 外部探针为可选增强面。缺少副本时不影响原有心跳看门狗。
DERP_OBSERVER="${DERP_OBSERVER:-${BASE}/derp-external-watchdog.py}"
DERP_STATE="${DERP_STATE:-/var/lib/fleet-ops/derp-external-watchdog.json}"
DERP_PYTHON="${DERP_PYTHON:-/usr/bin/python3}"
# 多 Region 观察器是预备接入口。只有明确设置 DERP_MULTI_ENABLE=1 才运行。
DERP_MULTI_ENABLE="${DERP_MULTI_ENABLE:-0}"
DERP_MULTI_OBSERVER="${DERP_MULTI_OBSERVER:-${BASE}/derp-multi-external-watchdog.py}"
DERP_MULTI_STATE="${DERP_MULTI_STATE:-/var/lib/fleet-ops/derp-multi-external-watchdog.json}"
DERP_MULTI_CONFIG="${DERP_MULTI_CONFIG:-${BASE}/derp_map.toml}"

[ -r "$URLFILE" ] || { echo "$(date -u +%FT%TZ) 缺少 $URLFILE,无法推送" >&2; exit 3; }

now=$(date +%s)

ttl_for() {
  t=""
  [ -r "$CONF" ] && t=$(awk -F= -v n="$1" '$1==n {print $2; exit}' "$CONF")
  echo "${t:-$DEFAULT_TTL}"
}

mtime_of() {
  stat -c %Y "$1" 2>/dev/null || stat -f %m "$1"
}

push() {
  url=$(cat "$URLFILE")
  case "$url" in
    *"{msg}"*)  # 旧 GET 模板格式: {msg} 逐字节百分号编码后替换。tr -s 压缩空白: BSD 与 GNU 的 od 前导空格数不同
      enc=$(printf '%s' "$1" | od -An -v -tx1 | tr -d '\n' | tr -s ' ' | sed 's/ *$//; s/ /%/g')
      curl -fsS --max-time 15 "$(printf '%s' "$url" | sed "s|{msg}|${enc}|")" >/dev/null ;;
    *)  # POST 格式(2026-11-04): 文件内容是纯 topic URL。ntfy 对部分出口 IP 禁 GET 发布(tencent-sv 实测 404), POST 稳定
      curl -fsS --max-time 15 -H "Title: fleet-watchdog" -H "Priority: high" \
           -H "Tags: rotating_light" --data-binary "$1" "$url" >/dev/null ;;
  esac
}

for f in "$HB"/*.json "$FLEET_HB"; do
  if [ "$f" = "$FLEET_HB" ]; then
    name=fleet-collect
  else
    [ -e "$f" ] || continue
    name=$(basename "$f" .json)
    [ "$name" != fleet-collect ] || continue
  fi
  ttl=$(ttl_for "$name")
  limit=$(( ttl * GRACE_NUM / 2 ))
  if [ "$f" = "$FLEET_HB" ] && { [ ! -f "$f" ] || [ -L "$f" ]; }; then
    age=$(( limit + 1 ))
  else
    seen=$(mtime_of "$f") || seen=0
    age=$(( now - seen ))
  fi
  marker="${BASE}/.alerted-${name}"
  if [ "$age" -gt "$limit" ]; then
    last=0
    [ -e "$marker" ] && last=$(mtime_of "$marker")
    if [ $(( now - last )) -ge "$REPEAT_AFTER" ]; then
      push "[CRIT] 心跳失联: ${name} 已 ${age}s 未到达(上限 ${limit}s)" && touch "$marker"
      echo "$(date -u +%FT%TZ) ALERT ${name} age=${age}"
    fi
  elif [ -e "$marker" ]; then
    push "[恢复] 心跳恢复: ${name}" && rm -f "$marker"
    echo "$(date -u +%FT%TZ) RECOVER ${name}"
  fi
done

# 复用既有 5 分钟看门狗调度,从独立故障域验证 DERP 906 的 HTTPS+证书+STUN。
# 探针失败只记录并交给探针自己的状态/告警逻辑,不阻断原有心跳检查。
if [ -x "$DERP_OBSERVER" ]; then
  if ! "$DERP_PYTHON" "$DERP_OBSERVER" \
      --state "$DERP_STATE" \
      --push-url "$URLFILE" \
      >> "${BASE}/derp-external-watchdog.log" 2>&1; then
    echo "$(date -u +%FT%TZ) DERP906 external probe failed" >> "${BASE}/watchdog.log"
  fi
fi

# 多 Region 观察器不改变既有 906 探针，也不自动启用。
# 启用时必须由部署方同时提供观察器副本、DERP SSOT 和推送地址。
if [ "$DERP_MULTI_ENABLE" = "1" ]; then
  if [ ! -x "$DERP_MULTI_OBSERVER" ]; then
    echo "$(date -u +%FT%TZ) DERP multi-region observer missing: $DERP_MULTI_OBSERVER" >> "${BASE}/watchdog.log"
  elif ! "$DERP_PYTHON" "$DERP_MULTI_OBSERVER" \
      --config "$DERP_MULTI_CONFIG" \
      --state "$DERP_MULTI_STATE" \
      --push-url "$URLFILE" \
      >> "${BASE}/derp-multi-external-watchdog.log" 2>&1; then
    echo "$(date -u +%FT%TZ) DERP multi-region external probe failed" >> "${BASE}/watchdog.log"
  fi
fi
