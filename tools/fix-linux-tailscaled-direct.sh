#!/usr/bin/env bash
# fix-linux-tailscaled-direct.sh — 移除 tailscaled 代理 drop-in，切直连并验收（失败自动回滚）
#
# 适用：直连控制面/DERP 正常的 Linux 节点，但 tailscaled 被 drop-in 里的 HTTP_PROXY/NO_PROXY
# 指向已失效代理（例如上游 192.168.77.2:17890 已不可达的 192.168.77.10:17890）导致 DERP Health 报错。
# 用法：
#   sudo bash fix-linux-tailscaled-direct.sh
#   sudo bash fix-linux-tailscaled-direct.sh --rollback /var/backups/tailscale-direct-XXXX
# 验证由 tailscaled 自身报告（Online=True 且 Health 为空，连续 3 次，最长 90 秒）；不通过则自动恢复原 drop-in。
set -u -o pipefail
DD=/etc/systemd/system/tailscaled.service.d
CLEAN_NAME="90-direct-clean.conf"

restore_from() {
  local bak="$1"
  [ -d "$bak" ] || { echo "备份目录不存在: $bak"; exit 1; }
  echo "== 回滚自 $bak =="
  mkdir -p "$DD"
  rm -f "$DD/$CLEAN_NAME"
  if [ -f "$bak/moved.list" ]; then
    while IFS= read -r fn; do
      [ -z "$fn" ] && continue
      if [ -f "$bak/files/$fn" ]; then
        cp -a "$bak/files/$fn" "$DD/$fn"
        echo "已恢复 $fn"
      fi
    done < "$bak/moved.list"
  fi
  systemctl daemon-reload
  systemctl restart tailscaled
  sleep 8
  tailscale status --json 2>/dev/null | python3 -c "import sys,json; d=json.load(sys.stdin); s=d.get('Self',{}); print('回滚后 Online=',s.get('Online'),'Health=',d.get('Health'))" || true
}

if [ "${1:-}" = "--rollback" ]; then
  [ $# -eq 2 ] || { echo "用法: $0 --rollback <备份目录>"; exit 2; }
  restore_from "$2"
  exit 0
fi

if [ "$(id -u)" -ne 0 ]; then echo "需 root 执行"; exit 2; fi

echo "== 1. 备份现有代理相关 drop-in =="
stamp=$(date -u +%Y%m%dT%H%M%SZ)
bak="/var/backups/tailscale-direct-$stamp"
mkdir -p "$bak/files"
: > "$bak/moved.list"
mkdir -p "$DD"
systemctl show tailscaled -p Environment > "$bak/env.before.txt" || true

for f in "$DD"/*.conf; do
  [ -e "$f" ] || continue
  fn=$(basename "$f")
  if grep -qiE 'HTTP_PROXY|HTTPS_PROXY|ALL_PROXY|NO_PROXY' "$f"; then
    cp -a "$f" "$bak/files/$fn"
    echo "$fn" >> "$bak/moved.list"
    mv "$f" "$bak/"
  fi
done
echo "备份目录: $bak"; cat "$bak/moved.list"

rollback_now() {
  echo "!! 验收失败，执行自动回滚"
  restore_from "$bak"
  exit 1
}

echo "== 2. 写入干净直连环境（显式清空代理变量）=="
cat > "$DD/$CLEAN_NAME" <<'EOF'
[Service]
Environment="HTTP_PROXY="
Environment="HTTPS_PROXY="
Environment="http_proxy="
Environment="https_proxy="
Environment="ALL_PROXY="
Environment="all_proxy="
EOF

echo "== 3. 重载并重启 tailscaled =="
systemctl daemon-reload
systemctl restart tailscaled || rollback_now

echo "== 4. 验收（最长 90 秒，连续 3 次 Online=True 且 Health=[]）=="
cons=0
start=$(date +%s)
while [ $(( $(date +%s) - start )) -lt 90 ]; do
  out=$(python3 - <<'PY'
import json, subprocess
p = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=8)
d = json.loads(p.stdout or "{}")
s = d.get("Self", {})
h = d.get("Health") or []
online = bool(s.get("Online"))
print(f"{1 if (online and not h) else 0} Online={online} Health={h} Relay={s.get('Relay')}")
PY
  )
  if [[ "$out" == 1* ]]; then
    cons=$((cons + 1))
  else
    cons=0
  fi
  envline=$(systemctl show tailscaled -p Environment)
  echo "[$cons] $out Env=$envline"
  if [ "$cons" -ge 3 ]; then
    echo "RESULT: PASS"
    echo "备份目录（回滚用）: $bak"
    echo "回滚命令: bash $0 --rollback $bak"
    exit 0
  fi
  sleep 10
done
rollback_now
