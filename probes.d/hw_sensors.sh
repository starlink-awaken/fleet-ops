#!/bin/sh
# 硬件遥测: CPU 温度 + 风扇转速。只读, 无值整行不输出。
#
# 本片段是【硬件采样的唯一实现】, 两个消费方共用同一份代码:
#   1. 采集器: 随 PROBE 经 stdin 推到远端(零部署);
#   2. 面板直读: hawkui/hardware.py 把本文件原样送给远端执行。
#   ⇒ 两侧数值口径必然一致, 不会出现"采集器一个温度、面板另一个温度"。
#
# Linux: sensors -u 的 temp*_input / fan*_input。
#   温度取 temp*_input 的**中位数**, 与 collect.py 基础探针**逐字同一段算法**
#   (um870 这类 Mac 硬件跑 PVE 的 TC0G=99/103 是 Tjmax 阈值类读数非当前温度,
#   "取最大值"会被它主导; 中位数对单点极值鲁棒) ⇒ 采集器的 temp_c 口径不变。
#   风扇取各风扇实际转速的最大值; 有风扇读数就报(含 0=停转), 没有任何
#   fan*_input 行的机器(虚拟机/无风扇机型)整行不输出 ⇒ "没采到"不会伪装成 0。
#
# macOS: Apple Silicon 上任何 SMC 读数都要 root(实测: IOServiceOpen 成功但
#        IOConnectCallStructMethod 返回 0xE00002C2 kIOReturnNotPrivileged;
#        ioreg 无温度键、pmset -g therm 全空、brew 无 iStats/smc 包 ⇒ 三条
#        免 root 路都实测走不通)。唯一可行: powermetrics(sudo) ⇒ 需一次性授权
#        NOPASSWD sudo 规则(仅 /usr/bin/powermetrics 一个二进制, 见
#        docs/OBSERVATION-DOMAINS.md §5)。拿不到就整行不输出 —— 面板显示
#        "未采集", 绝不用 0 冒充正常值。
case "$(uname -s)" in
  Linux)
    echo "temp_c=$(sensors -u 2>/dev/null | awk -F'[: ]+' '/temp[0-9]+_input:/{v=$NF+0; if(v>0 && v<120) print v}' | sort -n | awk '{a[NR]=$1} END{if(NR>0) printf "%.0f", (NR%2)? a[int(NR/2)+1] : (a[NR/2]+a[NR/2+1])/2}')"
    sensors -u 2>/dev/null | awk -F'[: ]+' '
      /fan[0-9]+_input:/ { seen++; v = $NF + 0; if (v > max) max = v }
      END { if (seen > 0) print "fan_rpm=" int(max) }'
    ;;
  Darwin)
    out=$(sudo -n /usr/bin/powermetrics --sensors -n 1 -i 1000 2>/dev/null) \
      || out=$(sudo -n /usr/bin/powermetrics -s sensors -n 1 -i 1000 2>/dev/null) \
      || out=""
    # ⚠ 绝不能用 exit —— 片段是按字母序拼进同一段远端 sh 的, exit 会吞掉后面的片段
    #   (probes.d/derp_tcp.sh 与 dns_poison.sh 都踩过这条, 记在案上)。拿不到就整段跳过。
    if [ -n "$out" ]; then
      t=$(printf '%s\n' "$out" | awk -F': ' '/CPU (die )?temperature/ {print $2}' | awk '{print $1}' | head -1)
      [ -n "$t" ] && echo "temp_c=$(printf '%.0f' "$t" 2>/dev/null)"
      f=$(printf '%s\n' "$out" | awk -F': ' '/Fan [0-9]+ speed/ {print $2}' | awk '{print $1}' | sort -n | tail -1)
      [ -n "$f" ] && echo "fan_rpm=$f"
    fi
    ;;
esac
