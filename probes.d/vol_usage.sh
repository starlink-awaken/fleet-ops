#!/bin/sh
# 外置卷用量 —— 只读, 拿不到整行不输出。
#
# 只报【外置本地卷】: macOS 的 /Volumes 下混着系统卷(根盘 "Macintosh HD" 软链、
# "Recovery"、"com.apple.TimeMachine.localsnapshots")和网络挂载(AFP/SMB 的
# TimeMachine 目标盘)—— 报进去等于把"现场多出未登记卷"变成永远在响的假警报。
# 两道过滤:
#   1. diskutil 的 Internal=false(系统卷是内部盘)⇒ 只留外置盘;
#      VirtualOrPhysical=Physical ⇒ 再排掉磁盘映像(该键并非每台 macOS 都有,
#      缺这个键时按"非虚拟"处理, 不能因此把外置盘全滤掉)。
#   2. df 的设备名必须以 /dev/ 开头 ⇒ 网络挂载不是本地卷, 不算"卷"。
#
# 输出两行格式(两行都要, 用途不同):
#   vol_mounts=<BASE>:<used_pct>[,<BASE>:<used_pct>...]
#       该机【现场已挂载】的全部外置卷。这是全集 —— 台账里没登记的卷只有它
#       才看得见(交叉核对"现场有、表里无"), 所以它是 text 而不是逐卷数字。
#   vol_<BASE>_used_pct=<used_pct>
#       单卷数值。只有在 config/metrics.toml 注册过的键才会被采集器收下
#       (parse_probe 只保留注册过的键) ⇒ 想让某个卷进 state/history 就注册它。
#
# BASE = 挂载点 basename 大写化, 非字母数字一律换成 "_"(MODEL-STORE ⇒ MODEL_STORE)。
# 归一层(hawkui/domains.py)按【台账 mount 的 basename】派生同一个 key, 两边必然对得上。
#
# 有界: df 可能因外置盘 I/O 异常而阻塞(2026-11-07 在 MBP 上踩过 open() 挂死),
#   每次 df 最多等 5 秒, 超时放弃 —— 拿不到就整条不输出(面板显示"未采集"),
#   绝不用 0 冒充"没占满"; 挂起的外置盘不能拖垮整台机器的采集。
#
# ⚠ 绝不能用 exit —— 片段按字母序拼进同一段远端 sh(probes.d/derp_tcp.sh 踩过),
#   exit 会吞掉后面的片段。
_vol_used_pct() {
  # ⚠ 竞态修复(2026-12-16): 旧范式用 ${TMPDIR}/.fleet-vol-$$ —— 本函数在循环中
  #   每卷调用一次, 同一进程 $$ 相同 ⇒ 多次调用共享同一临时文件; 叠加孤儿看门狗
  #   (sleep 5; kill) 在 PID 复用时会误杀后续调用。改用 mktemp 唯一文件 + 看门狗
  #   校验文件仍在(正常完成已 rm ⇒ 不误杀), 消除同进程内与跨进程的双重竞态。
  _vt=$(mktemp "${TMPDIR:-/tmp}/.fleet-vol.XXXXXX" 2>/dev/null) || return 1
  df -Pk "$1" >"$_vt" 2>/dev/null &
  _vp=$!
  ( sleep 5; [ -f "$_vt" ] && kill -TERM "$_vp" 2>/dev/null ) >/dev/null 2>&1 &
  _vk=$!
  wait "$_vp" 2>/dev/null
  kill -TERM "$_vk" 2>/dev/null
  _vdev=$(awk 'NR==2{print $1}' "$_vt" 2>/dev/null)
  _vv=$(awk 'NR==2{for(i=1;i<=NF;i++) if($i ~ /%$/){gsub("%","",$i); print $i; exit}}' "$_vt" 2>/dev/null)
  rm -f "$_vt" 2>/dev/null
  # 设备名不是 /dev/* ⇒ 网络挂载(AFP/SMB/NFS) ⇒ 不是本地卷
  case "$_vdev" in
    /dev/*) ;;
    *) return 1 ;;
  esac
  [ -n "$_vv" ] || return 1
  printf '%s' "$_vv"
}

_vol_is_external() {
  case "$(uname -s)" in
    Darwin)
      # Internal=false ⇒ 外置; VirtualOrPhysical=Physical ⇒ 真盘(排除磁盘映像)。
      diskutil info -plist "$1" 2>/dev/null | tr -d ' \t' | awk '
        BEGIN { internal = 0; virtual = 0 }
        /<key>Internal<\/key>/{getline; internal = ($0 ~ /<false\/>/) ? 1 : 0}
        /<key>VirtualOrPhysical<\/key>/{getline; virtual = ($0 ~ /Physical<\/string>/) ? 0 : 1}
        END { if (internal == 1 && virtual == 0) print "ext" }'
      ;;
    Linux)
      # Linux 没有 diskutil: 按 df 的文件系统类型排除伪文件系统(内存盘/联接等)
      case "$2" in
        tmpfs|devtmpfs|overlay|squashfs|ramfs|proc|sysfs|devfs|autofs|cgroup*|debugfs|tracefs|mqueue) return 1 ;;
      esac
      printf 'ext'
      ;;
  esac
}

case "$(uname -s)" in
  Darwin)
    for _vp2 in /Volumes/*; do
      [ -d "$_vp2" ] || continue
      [ "$(_vol_is_external "$_vp2")" = "ext" ] || continue
      _vb=$(basename "$_vp2")
      _vk2=$(printf '%s' "$_vb" | tr '[:lower:]' '[:upper:]' | tr -c 'A-Z0-9' '_')
      [ -n "$_vk2" ] || continue
      _vpct=$(_vol_used_pct "$_vp2") || continue
      echo "vol_${_vk2}_used_pct=$_vpct"
      _vol_list="${_vol_list}${_vol_list:+,}${_vk2}:${_vpct}"
    done
    ;;
  Linux)
    for _vp2 in /media/* /media/*/* /mnt/*; do
      [ -d "$_vp2" ] || continue
      _vfs=$(df -PTk "$_vp2" 2>/dev/null | awk 'NR==2{print $2}')
      [ -n "$_vfs" ] || continue
      [ "$(_vol_is_external "$_vp2" "$_vfs")" = "ext" ] || continue
      _vb=$(basename "$_vp2")
      _vk2=$(printf '%s' "$_vb" | tr '[:lower:]' '[:upper:]' | tr -c 'A-Z0-9' '_')
      [ -n "$_vk2" ] || continue
      _vpct=$(_vol_used_pct "$_vp2") || continue
      echo "vol_${_vk2}_used_pct=$_vpct"
      _vol_list="${_vol_list}${_vol_list:+,}${_vk2}:${_vpct}"
    done
    ;;
esac
[ -n "$_vol_list" ] && echo "vol_mounts=$_vol_list"
