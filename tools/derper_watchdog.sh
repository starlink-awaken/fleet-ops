#!/bin/sh
# derp-watchdog 母本(fleet 仓, 2026-11-07 收编) —— 自建 DERP 统一部署源。
# 部署: scp 本件到目标机 /usr/local/bin/derp-watchdog.sh, cron 行注入 DERP_DOMAIN, 例:
#   */5 * * * * DERP_DOMAIN=derp.fshwjw.top DERP_PORT=8443 /usr/local/bin/derp-watchdog.sh
# 能力(v2 事故加固 + 证书哨兵合并版):
#   - unit 漂移检测: ExecStart 缺 -a :8443 时 restart 无效, 立即报警等人工
#   - STUN 指纹探活(ts_stun.py, tailnode 指纹才响应) + HTTP 204 双探
#   - 有界重启: 连败 6 次 restart 无效则熔断, 防静默重启风暴
#   - 证书哨兵: 剩余 <14 天 WARN 记日志(acme cron/reloadcmd 断链的早期信号)
LOG=/var/log/derp-watchdog.log
STATE=/var/run/derp-watchdog.failures
DOM="${DERP_DOMAIN:-derp.fshwjw.top}"
PORT="${DERP_PORT:-8443}"
CERT="${DERP_CERT:-/etc/derper/${DOM}.crt}"
ts() { date "+%F %T"; }

if ! grep -q -- "-a :${PORT}" /etc/systemd/system/derper.service; then
  echo "$(ts) UNIT-DRIFT: ExecStart 缺 -a :${PORT}, restart 无效, 需人工修 unit" >> $LOG
  echo "unit-drift" > $STATE
  exit 1
fi
if command -v timeout >/dev/null 2>&1; then
  stun_ok=$(timeout 8s python3 /usr/local/bin/ts_stun.py 127.0.0.1 2>/dev/null)
else
  stun_ok=$(python3 /usr/local/bin/ts_stun.py 127.0.0.1 2>/dev/null)
fi
# 该探针必须直连本机 derper。继承 HTTPS_PROXY 时，--resolve 仍可能把请求送进代理，
# 读成 000 并触发无意义重启；--noproxy '*' 把本机健康面与上行代理彻底分开。
# IP + 自签证书要显式信任本机叶证书；公有 CA 证书继续走系统信任库。
cert_subject=$(openssl x509 -in "$CERT" -noout -subject 2>/dev/null || true)
cert_issuer=$(openssl x509 -in "$CERT" -noout -issuer 2>/dev/null || true)
cert_subject_value=${cert_subject#subject=}
cert_issuer_value=${cert_issuer#issuer=}
if [ -n "$cert_subject_value" ] && [ "$cert_subject_value" = "$cert_issuer_value" ]; then
  code=$(curl --noproxy '*' -s -m 6 --connect-timeout 3 -o /dev/null -w "%{http_code}" \
    --cacert "$CERT" --resolve "$DOM:$PORT:127.0.0.1" "https://$DOM:$PORT/generate_204")
else
  code=$(curl --noproxy '*' -s -m 6 --connect-timeout 3 -o /dev/null -w "%{http_code}" \
    --resolve "$DOM:$PORT:127.0.0.1" "https://$DOM:$PORT/generate_204")
fi
if [ "$stun_ok" = "ok" ] && [ "$code" = "204" ]; then
  # 证书哨兵: 自动续链路断裂会让 derper 吃旧证书 → 早期警告
  days=$(openssl x509 -enddate -noout -in "$CERT" 2>/dev/null \
    | awk -F= '{print $2}' | xargs -I{} date -d "{}" +%s 2>/dev/null \
    | awk -v now=$(date +%s) '{print int(($1-now)/86400)}')
  [ -n "$days" ] && [ "$days" -lt 14 ] && echo "$(ts) WARN: LE 证书仅剩 ${days}天, acme.sh 续期链路待查($DOM)" >> $LOG
  rm -f $STATE
  exit 0
fi
fails=$(cat $STATE 2>/dev/null | grep -oE "^[0-9]+" || echo 0)
fails=$((fails+1))
echo $fails > $STATE
if [ $fails -le 6 ]; then
  echo "$(ts) FAIL#$fails stun=$stun_ok http=$code -> restart derper" >> $LOG
  if command -v timeout >/dev/null 2>&1; then
    timeout 15s systemctl restart derper || true
  else
    systemctl restart derper || true
  fi
else
  echo "$(ts) FAIL#$fails stun=$stun_ok http=$code -> 已6次restart无效,暂停restart等人工介入" >> $LOG
fi
