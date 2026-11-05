#!/bin/sh
# 离线候选；默认只说明计划，未来部署入口必须显式传 --sync。
set -u

if [ "$#" -eq 0 ]; then
  printf '%s\n' 'PLAN_ONLY'
  exit 0
fi
if [ "$#" -ne 1 ] || [ "$1" != '--sync' ]; then
  printf '%s\n' 'sync_state status=INVALID_ARGUMENT' >&2
  exit 2
fi

set -e
if [ -z "${FLEET_OPS_CONFIG:-}" ] && [ -z "${HOME:-}" ]; then
  printf '%s\n' 'sync_state status=CONFIG_UNAVAILABLE' >&2
  exit 2
fi
CONF="${FLEET_OPS_CONFIG:-${HOME:-}/.config/fleet-ops}"
if HUB=$(cat 2>/dev/null < "$CONF/hub"); then
  :
else
  printf '%s\n' 'sync_state status=CONFIG_UNAVAILABLE' >&2
  exit 2
fi
# hub 仅接受 SSH 别名，拒绝选项、空白、分隔符及远程命令片段。
case "$HUB" in
  ''|-*|*[!A-Za-z0-9_.-]*)
    printf '%s\n' 'sync_state status=CONFIG_INVALID' >&2
    exit 2
    ;;
esac
if [ -z "${FLEET_OPS_STATE:-}" ] && [ -z "${HOME:-}" ]; then
  printf '%s\n' 'sync_state status=DEST_UNAVAILABLE' >&2
  exit 2
fi
DEST="${FLEET_OPS_STATE:-${HOME:-}/.local/state/fleet-ops}"
if ! mkdir -p -- "$DEST" >/dev/null 2>&1; then
  printf '%s\n' 'sync_state status=DEST_UNAVAILABLE' >&2
  exit 2
fi

failed=0
required_failed=0
sync_file() {
  if rsync -a --timeout=10 -e 'ssh -o BatchMode=yes -o ConnectTimeout=8' -- \
    "$HUB:.local/state/fleet-ops/$1" "$DEST/$2" >/dev/null 2>&1; then
    rc=0
  else
    rc=$?
  fi
  printf 'sync_state leaf=%s required=%s rc=%s\n' "$2" "$3" "$rc"
  if [ "$rc" -ne 0 ]; then
    failed=1
    if [ "$3" = yes ]; then
      required_failed=1
    fi
  fi
  return 0
}

sync_file state.json state.json yes
for f in history.jsonl alerts.json v6_exposure.json drift.json jobs-all.jsonl; do
  sync_file "$f" "$f" no
done
# 保留本机 jobs.jsonl，将 hub 任务事件改名为 jobs-hub.jsonl。
sync_file jobs.jsonl jobs-hub.jsonl no

if [ "$required_failed" -ne 0 ]; then
  printf '%s\n' 'sync_state status=FAILED'
  exit 1
fi
if [ "$failed" -ne 0 ]; then
  printf '%s\n' 'sync_state status=PARTIAL'
  exit 1
fi
printf '%s\n' 'sync_state status=SUCCESS'
