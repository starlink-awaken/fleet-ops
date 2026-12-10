#!/bin/sh
# 硬件遥测: CPU 温度 + 风扇转速(macOS: 热压力级别)。只读, 无值整行不输出。
#
# 本片段是【硬件采样的唯一实现】, 两个消费方共用同一份代码:
#   1. 采集器: 随 PROBE 经 stdin 推到远端(零部署);
#   2. 面板直读: hawkui/direct.py 把本文件原样送给远端执行。
#   ⇒ 两侧数值口径必然一致, 不会出现"采集器一个温度、面板另一个温度"。
#
# Linux: sensors -u 的 temp*_input / fan*_input。
#   温度取 temp*_input 的**中位数**, 与 collect.py 基础探针**逐字同一段算法**
#   (um870 这类 Mac 硬件跑 PVE 的 TC0G=99/103 是 Tjmax 阈值类读数非当前温度,
#   "取最大值"会被它主导; 中位数对单点极值鲁棒) ⇒ 采集器的 temp_c 口径不变。
#   风扇取各风扇实际转速的最大值; 有风扇读数就报(含 0=停转), 没有任何
#   fan*_input 行的机器(虚拟机/无风扇机型)整行不输出 ⇒ "没采到"不会伪装成 0。
#
# macOS: ⚠ 2026-12-04 实测结论(macOS 27.0/27.2, Apple Silicon)——
#   1. powermetrics 在 macOS 26+ **移除了 sensors/smc 采样器**
#      (--sensors → "unrecognized option"; -s sensors → "unrecognized sampler"),
#      即使是 root 也只输出功率/频率/驻留, **没有 CPU 温度、没有风扇转速**;
#   2. SMC 直读(自研 ctypes reader)即使 root 也被拒:
#      IOConnectCallStructMethod → 0xE00002C2 kIOReturnNotPrivileged;
#   3. ioreg 无温度键(只有无值的 AppleEmbeddedNVMeTemperatureSensor 对象);
#      pmset -g therm 报 0xe00002bc; brew 无 iStats/smc 包。
#   ⇒ macOS 上【CPU 温度与风扇转速无接口可取】, 唯一的热信号是 powermetrics
#     thermal 采样器的**热压力级别**(Nominal/Fair/Serious/Critical)⇒ 输出
#     therm_pressure=0/1/2/3(与 Apple 的 thermalState 枚举同义: 名义/尚可/严重/危急)。
#   ⇒ 温度类指标拿不到就整行不输出 —— 面板显示"未采集", 绝不用 0 冒充正常值。
#   ⇒ powermetrics 需 root: 一次性 NOPASSWD 规则(仅 /usr/bin/powermetrics 三种
#     固定调用, 见 tools/enable-macos-powermetrics-sudo.sh)。没授权 ⇒ sudo -n 失败
#     ⇒ 整条不输出(不等于"温度正常")。
case "$(uname -s)" in
  Linux)
    echo "temp_c=$(sensors -u 2>/dev/null | awk -F'[: ]+' '/temp[0-9]+_input:/{v=$NF+0; if(v>0 && v<120) print v}' | sort -n | awk '{a[NR]=$1} END{if(NR>0) printf "%.0f", (NR%2)? a[int(NR/2)+1] : (a[NR/2]+a[NR/2+1])/2}')"
    sensors -u 2>/dev/null | awk -F'[: ]+' '
      /fan[0-9]+_input:/ { seen++; v = $NF + 0; if (v > max) max = v }
      END { if (seen > 0) print "fan_rpm=" int(max) }'
    ;;
  Darwin)
    # ⚠ 绝不能用 exit —— 片段是按字母序拼进同一段远端 sh 的, exit 会吞掉后面的片段
    #   (probes.d/derp_tcp.sh 与 dns_poison.sh 都踩过这条, 记在案上)。拿不到就整段跳过。
    # 旧版 macOS 的温度/风扇(macOS 27 已无此采样器, 留着是为兼容老机器)。
    # ⚠ 两种调用形态必须分开写: 早先是一个循环 `for _form in "--sensors" "-s sensors"`
    #   + 不加引号的 $_form(第二种形态是两个词, 加引号会被当成一个参数)——
    #   那种写法 shellcheck 报 SC2086, 现在拆成两条显式命令, 行为完全一致。
    _out=$(sudo -n /usr/bin/powermetrics --sensors -n 1 -i 1000 2>/dev/null) || _out=""
    if [ -z "$_out" ]; then
      _out=$(sudo -n /usr/bin/powermetrics -s sensors -n 1 -i 1000 2>/dev/null) || _out=""
    fi
    if [ -n "$_out" ]; then
      t=$(printf '%s\n' "$_out" | awk -F': ' '/CPU (die )?temperature/ {print $2}' | awk '{print $1}' | head -1)
      [ -n "$t" ] && echo "temp_c=$(printf '%.0f' "$t" 2>/dev/null)"
      f=$(printf '%s\n' "$_out" | awk -F': ' '/Fan [0-9]+ speed/ {print $2}' | awk '{print $1}' | sort -n | tail -1)
      [ -n "$f" ] && echo "fan_rpm=$f"
    fi
    # 热压力级别(macOS 27 上唯一可取的热信号)
    _tout=$(sudo -n /usr/bin/powermetrics -s thermal -n 1 -i 1000 2>/dev/null) || _tout=""
    _lvl=$(printf '%s\n' "$_tout" | awk -F': ' '/Current pressure level/ {print $2}' | head -1)
    case "$_lvl" in
      Nominal)  echo "therm_pressure=0" ;;
      Fair)     echo "therm_pressure=1" ;;
      Serious)  echo "therm_pressure=2" ;;
      Critical) echo "therm_pressure=3" ;;
    esac
    ;;
esac
