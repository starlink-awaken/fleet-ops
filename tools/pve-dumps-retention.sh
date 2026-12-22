#!/bin/bash
# NAS 侧 pve-dumps 保留策略（append-only 恢复链的修剪）
#
# 背景（2026-12-22 实测）:
#   PVE exec-host-01 每天 03/09/15 三班 vzdump，经 nas-dump-pusher.sh 推送到
#   NAS /home/xiamingxing/pve-dumps/。NAS 侧只增不减 ⇒ 已 19G / 148 文件，
#   最老 2026-11-26（26 天）。PVE 本地有 keep-last，但那只作用于 PVE 本地，
#   NAS 副本从不需要清理。
#
# 策略（保守，双阈值取「更宽松」的那个 ⇒ 不误删）:
#   ① 每个 vmid 按"备份类型 + 时间戳"分组，保留最近 KEEP 份；
#   ② 同时保护最近 KEEP_DAYS 天内产生的备份（无论份数）；
#   两条都满足才删 ⇒ 既控制总量，又不砍掉近期可用的恢复点。
#
#   文件名格式: vzdump-{qemu|lxc}-{vmid}-{YYYY_MM_DD-HH_MM_SS}.vma.zst
#              / .tar.zst / .log / .sha256
#
# 用法:
#   bash pve-dumps-retention.sh                # dry-run，只列清单
#   bash pve-dumps-retention.sh --apply        # 真正删除（删前逐项打印）
#   KEEP=10 KEEP_DAYS=14 bash pve-dumps-retention.sh
#
# 安全边界:
#   - 默认 dry-run，必须显式 --apply 才删
#   - 只删 pve-dumps/dump/ 下形如 vzdump-* 的文件，绝不碰别的
#   - 按 vmid+类型 分组计数，不按全目录全局计数（避免某台机被误清光）
#   - 最近 KEEP_DAYS 天内的备份永删
#   - 删除前打印每个文件的路径与大小；--apply 时逐条 rm
set -uo pipefail

DUMP_DIR="${PVE_DUMPS_DIR:-/home/xiamingxing/pve-dumps/dump}"
KEEP="${KEEP:-10}"
KEEP_DAYS="${KEEP_DAYS:-14}"
APPLY=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    *) echo "未知参数: $arg" >&2; exit 2 ;;
  esac
done

if [ ! -d "$DUMP_DIR" ]; then
  echo "目录不存在: $DUMP_DIR" >&2
  exit 3
fi

# 用 vmid 分组：从文件名提取 vzdump-(qemu|lxc)-<vmid>-<ts>.<ext>
# 每组保留 KEEP 份（按时间戳倒序），其余列为待删
list_groups() {
  python3 - "$DUMP_DIR" "$KEEP" "$KEEP_DAYS" "$APPLY" <<'PY'
import os, re, sys, time
from collections import defaultdict
from pathlib import Path

dump_dir, keep, keep_days, apply = (
    sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4] == "1"
)
pattern = re.compile(r"^vzdump-(qemu|lxc)-(\d+)-(\d{4}_\d{2}_\d{2})-(\d{2}_\d{2}_\d{2})\.(.+)$")

now = time.time()
cutoff = now - keep_days * 86400

groups = defaultdict(list)
for p in sorted(Path(dump_dir).iterdir()):
    if not p.is_file():
        continue
    m = pattern.match(p.name)
    if not m:
        continue
    kind, vmid, day, clock, ext = m.groups()
    groups[(kind, vmid)].append((f"{day}-{clock}", p, ext))

total_bytes = 0
for (kind, vmid), items in sorted(groups.items()):
    # 同一时刻会有 .vma.zst / .log / .sha256 三件套 ⇒ 按时间戳分组
    by_ts = defaultdict(list)
    for ts, path, ext in items:
        by_ts[ts].append(path)
    ordered = sorted(by_ts.items(), key=lambda kv: kv[0], reverse=True)

    keep_ts = set(ts for ts, _ in ordered[:keep])
    drop_ts = []
    recent = 0
    for ts, paths in ordered[keep:]:
        # ⚠ 判「近期」用**文件名里的备份时间**，不用 mtime：
        #   pusher 是 `cat | ssh cat > file` 流式落盘，NAS 端 mtime 全部变成
        #   「推送时刻」（实测 23 份 lxc 的 mtime 都是 12-19），拿 mtime 判会把
        #   一个月前的旧备份全当「今天刚做的」而永不清理。
        m = pattern.match(sorted(paths)[0].name)
        if not m:
            continue
        day, clock = m.group(3), m.group(4)
        try:
            ts_epoch = time.mktime(time.strptime(f"{day}-{clock}", "%Y_%m_%d-%H_%M_%S"))
        except ValueError:
            continue
        if ts_epoch >= cutoff:
            recent += 1          # 近期备份：即使超份数也保留
            continue
        drop_ts.append((ts, paths))

    print(f"[{kind} {vmid}] 共 {len(ordered)} 次备份 ⇒ 保留 {len(keep_ts)} 份 + 近期保护 {recent} 次，待删 {len(drop_ts)}")
    for ts, paths in drop_ts:
        for path in sorted(paths):
            size = path.stat().st_size
            total_bytes += size
            print(f"  DEL {path.name}  ({size/1048576:.1f} MB)")
            if apply:
                path.unlink()
                print("      已删除")
print(f"\n待删/已删总计: {total_bytes/1048576/1024:.2f} GB  (KEEP={keep}, KEEP_DAYS={keep_days}, apply={apply})")
PY
}

list_groups
