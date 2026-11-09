#!/bin/sh
# DNS 污染哨兵(2026-11-09 google.com→104.244.42.197/Twitter IP 案后加):
# 探本地 Clash DNS(127.0.0.1:6053) 对敏感域的应答真实性。
# 无 6053 监听(未装 Clash 的机器)或无 dig → 本片段静默跳过, 不输出指标。
# 判污染(任一即 fail=1):
#   1. 敏感域解析为空/超时 —— 防污染防线死了(国外 DoH 全灭时国内 DoH 拒答)
#   2. 命中已知投毒特征段 —— GFW 经典假 IP(Twitter/Facebook 网段是最常见投毒值)
# 输出 dns_poison_fail: 0=健康 1=污染(与 thresholds "越大越糟" 语义一致)。
# 注意: 本片段与 sec_status.sh 拼在同一段远端 sh 里(collect.py 按字母序拼接), 禁用 exit。
PROBE_DOMAIN="www.google.com"
POISON_PREFIXES="104.244.4 31.13. 69.171. 157.240. 69.63. 66.220. 173.252."
#            ^twitter      ^facebook 系(FB/GFW 投毒最常见回值, 2026-11-09 实证 104.244.42.197)

if command -v dig >/dev/null 2>&1 \
   && (command -v nc >/dev/null 2>&1 && nc -z -w 2 127.0.0.1 6053 >/dev/null 2>&1); then
  fail=0
  ips=$(dig +short +time=3 +tries=1 @127.0.0.1 -p 6053 "$PROBE_DOMAIN" 2>/dev/null | grep -E '^[0-9]+\.' | head -3)
  if [ -z "$ips" ]; then
    fail=1   # 解析空: 防线死(真解不可达且拒答), 比污染更彻底的故障
  else
    for ip in $ips; do
      for p in $POISON_PREFIXES; do
        case "$ip" in "$p"*) fail=1; break 2 ;; esac
      done
    done
  fi
  echo "dns_poison_fail=$fail"
fi
