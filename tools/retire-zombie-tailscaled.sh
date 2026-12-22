#!/usr/bin/env bash
# 退役 macOS 上「僵尸」tailscaled launchd daemon。
#
# 背景(2026-12-21 实测, unit-mac-02):
#   · 真正在服务 tailnet 的是 **macOS 网络扩展** io.tailscale.ipn.macsys.network-extension
#     (systemextensionsctl = [activated enabled], 持有 UDP 41641, 节点身份在里面);
#   · 旧的 launchd daemon(/Library/LaunchDaemons/sh.brew.tailscale.plist)处于 **Logged out**
#     (无 node key), 只占一个陈旧的 /var/run/tailscaled.socket;
#   ⇒ 站点侧 `tailscale status` 会报 "Logged out" / BackendState=NeedsLogin —— 那是**误报**,
#     节点本身健康; 但它会污染 CLI 读数, 也会让 "tailscale ping" 打在一个死 daemon 上。
#   ⇒ 本脚本 **只退役 launchd daemon, 绝不碰网络扩展**。
#
# 用法:
#   tools/retire-zombie-tailscaled.sh                 # dry-run(默认, 只打印, 不改任何东西)
#   sudo tools/retire-zombie-tailscaled.sh --apply     # 实际退役(需要 root)
#   sudo tools/retire-zombie-tailscaled.sh --rollback /var/backups/fleet-ops/sh.brew.tailscale.plist.bak-<ts>
#
# 安全闸:
#   ① --apply 必须在 root 下跑(否则退 3, 打印可直接复制的 sudo 命令);
#   ② 退役前必须确认网络扩展在位且 [activated enabled] —— 否则**拒绝执行**(退 2);
#   ③ 退役前先备份 plist; 退役后校验 tailnet 地址仍挂在某个 utun 上 —— 否则**自动回滚**;
#   ④ 只动这一个 plist, 不碰 /Applications, 不调用 systemextensionsctl 改任何东西。
#
# 退出码: 0 = 成功/已是目标态 / 2 = 前置条件不满足(拒绝执行) / 3 = 用法或权限错。
set -uo pipefail

MODE="dry-run"
ROLLBACK_FROM=""

usage() { sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply) MODE="apply"; shift ;;
    --dry-run) MODE="dry-run"; shift ;;
    --rollback) MODE="rollback"; ROLLBACK_FROM="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: 未知参数: $1" >&2; exit 3 ;;
  esac
done

PLIST="${TS_LAUNCHD_PLIST:-}"
if [[ -z "$PLIST" ]]; then
  for cand in /Library/LaunchDaemons/sh.brew.tailscale.plist /Library/LaunchDaemons/com.tailscale.tailscaled.plist; do
    [[ -f "$cand" ]] && PLIST="$cand" && break
  done
fi
BACKUP_DIR="${TS_BACKUP_DIR:-/var/backups/fleet-ops}"

if [[ "$MODE" == "rollback" ]]; then
  [[ -n "$ROLLBACK_FROM" && -f "$ROLLBACK_FROM" ]] || { echo "ERROR: --rollback 需要一个存在的备份 plist 路径" >&2; exit 3; }
  [[ "$(id -u)" -eq 0 ]] || { echo "ERROR: --rollback 需要 root" >&2; exit 3; }
  TARGET="${TS_LAUNCHD_PLIST:-/Library/LaunchDaemons/sh.brew.tailscale.plist}"
  # label 取值顺序: 备份 plist -> 目标 plist -> 文件名兜底
  RLABEL=$(/usr/libexec/PlistBuddy -c 'Print :Label' "$ROLLBACK_FROM" 2>/dev/null || true)
  [[ -z "$RLABEL" && -f "$TARGET" ]] && RLABEL=$(/usr/libexec/PlistBuddy -c 'Print :Label' "$TARGET" 2>/dev/null || true)
  [[ -z "$RLABEL" ]] && RLABEL=$(basename "$ROLLBACK_FROM" .plist)
  echo "[rollback] 复位 $ROLLBACK_FROM -> $TARGET (label=$RLABEL)"
  # ⚠⚠ 2026-12-21 12:0x 真机实测教训(半回滚): --apply 刚 disable 过这个作业 ⇒
  #   直接 bootstrap 会被 launchd 拒绝(作业处于 disabled 状态) ⇒ 上一次回滚只复位了 plist、
  #   **作业没有回来**(现场变成「plist 在、作业没了」)。⇒ 回滚必须**先 enable 再 bootstrap**。
  cp -p "$ROLLBACK_FROM" "$TARGET" || { echo "❌ 复位 plist 失败" >&2; exit 1; }
  launchctl enable "system/$RLABEL" 2>/dev/null || echo "[rollback] enable 返回非 0(继续尝试 bootstrap)"
  if launchctl bootstrap system "$TARGET"; then
    echo "[rollback] 完成: 已 enable + bootstrap system/$RLABEL"
    # 清理与复位后 plist **内容一致**的 *.retired-* 残留(只删内容相同的那一个)
    for retired in "$TARGET".retired-*; do
      [[ -f "$retired" ]] || continue
      if cmp -s "$retired" "$TARGET"; then rm -f "$retired" && echo "[rollback] 已清理残留 $retired"; fi
    done
    exit 0
  fi
  echo "❌ bootstrap 失败 ⇒ 回滚未完成(plist 已复位, 作业未注册)" >&2
  exit 1
fi

if [[ -z "$PLIST" || ! -f "$PLIST" ]]; then
  echo "✅ 没找到 tailscaled launchd plist ⇒ 已是目标态(可能已退役)"
  exit 0
fi

LABEL=$(/usr/libexec/PlistBuddy -c 'Print :Label' "$PLIST" 2>/dev/null || basename "$PLIST" .plist)

echo "=== 目标 ==="
echo "plist : $PLIST"
echo "label : $LABEL"
echo "mode  : $MODE"
echo "--- 当前 launchd 作业 ---"
launchctl print "system/$LABEL" 2>&1 | egrep 'state =|active count' | head -3
echo "--- 当前 tailscaled 进程 ---"
ps -Ao pid,user,lstart,command | grep '[t]ailscaled' | head -3
echo "--- 网络扩展(必须 [activated enabled]) ---"
systemextensionsctl list 2>/dev/null | grep -i 'io.tailscale.ipn' || echo '(没有网络扩展)'

if [[ "$MODE" == "dry-run" ]]; then
  echo "=== dry-run: 将要做的动作(未执行) ==="
  echo "1) backup  $PLIST -> $BACKUP_DIR/$(basename "$PLIST").bak-<UTC 时间戳>"
  echo "2) launchctl bootout system/$LABEL"
  echo "3) launchctl disable system/$LABEL   # 防 brew services 复活"
  echo "4) mv $PLIST $PLIST.retired-<UTC 时间戳>"
  echo "5) 校验 tailnet 地址仍挂在 utun 上; 不在则自动回滚"
  exit 0
fi

[[ "$(id -u)" -eq 0 ]] || { echo "ERROR: --apply 需要 root" >&2; echo "请改用: sudo $0 --apply" >&2; exit 3; }

SE_LINE=$(systemextensionsctl list 2>/dev/null | grep -i 'io.tailscale.ipn' | head -1)
if [[ -z "$SE_LINE" ]] || [[ "$SE_LINE" != *"activated enabled"* ]]; then
  echo "❌ 前置条件不满足: macOS 网络扩展不在位或未 enabled" >&2
  echo "   看到的是: ${SE_LINE:-(无)}" >&2
  echo "   ⇒ 本机真正在服务 tailnet 的可能不是它 ⇒ **拒绝退役**(避免把真节点打死)" >&2
  exit 2
fi

TS_IP=$(ifconfig 2>/dev/null | awk '/inet 100\./{split($2,a,"/"); print a[1]; exit}')
echo "=== 执行退役 ==="
echo "tailnet 地址(退役前) = ${TS_IP:-未取到}"

mkdir -p "$BACKUP_DIR"
TS=$(date -u +%Y%m%dT%H%MZ)
BAK="$BACKUP_DIR/$(basename "$PLIST").bak-$TS"
cp -p "$PLIST" "$BAK" && echo "[1/4] 已备份: $BAK" || { echo "❌ 备份失败, 中止" >&2; exit 1; }

if launchctl bootout "system/$LABEL"; then
  echo "[2/4] 已 bootout system/$LABEL"
else
  echo "❌ bootout 失败 ⇒ 已中止(plist 未动, 现场不变)" >&2
  exit 1
fi

launchctl disable "system/$LABEL" 2>/dev/null && echo "[3/4] 已 disable system/$LABEL(防复活)" || echo "[3/4] disable 未生效(非致命)"

mv "$PLIST" "$PLIST.retired-$TS" && echo "[4/4] plist 已退役: $PLIST.retired-$TS" || echo "[4/4] 移动 plist 失败(bootout 已生效)"

echo "=== 退役后校验 ==="
launchctl print "system/$LABEL" 2>&1 | head -2
ps -Ao pid,user,lstart,command | grep '[t]ailscaled' | head -3
AFTER=$(ifconfig 2>/dev/null | grep -c "inet ${TS_IP:-__none__}")
if [[ -n "$TS_IP" && "$AFTER" -lt 1 ]]; then
  echo "❌ tailnet 地址 $TS_IP 不在接口上 ⇒ 自动回滚" >&2
  cp -p "$BAK" "$PLIST" && launchctl bootstrap system "$PLIST" && echo "[rollback] 已复位并 bootstrap" >&2
  exit 1
fi
echo "✅ 退役完成, tailnet 地址 $TS_IP 仍在位"
echo "回滚方式: sudo $0 --rollback $BAK"
exit 0