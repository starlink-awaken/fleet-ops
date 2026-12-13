#!/bin/bash
# 安装网关只读就绪自检（gateway_readiness）为 systemd 服务 —— 一次 sudo，长期自愈。
#
# ## 为什么需要
# 网关加 basic auth 后，独立复核方没有密码就无法验证后端存活
# （实测复核包有 7 项只能标 UNK）。
# `/readiness` 端点只返回 http 状态码，不含业务数据 ⇒ 可以免认证。
#
# ## 为什么用 systemd 而不是 cron
# `ops` 用户没有 crontab；而服务需要 KeepAlive（崩了自动重启）。
#
# ## 用法（需要 sudo，一次）
#     sudo bash /home/ops/gateway/install-readiness.sh
#
# ## 回滚
#     sudo systemctl disable --now gateway-readiness.service
#     sudo rm /etc/systemd/system/gateway-readiness.service
#     sudo systemctl daemon-reload

set -euo pipefail
[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo "请用 sudo: sudo bash $0" >&2; exit 2; }

SRC="/home/ops/gateway/gateway_readiness.py"
UNIT="/etc/systemd/system/gateway-readiness.service"

[[ -f "$SRC" ]] || { echo "[FAIL] 缺少 $SRC" >&2; exit 3; }

echo "== 1/4 校验脚本可执行 =="
/usr/bin/python3 -c "import ast;ast.parse(open('$SRC').read())" || { echo "[FAIL] 脚本语法错误" >&2; exit 4; }
echo "   语法 OK"

echo "== 2/4 写 systemd 单元 =="
cat > "$UNIT" <<'UNIT_EOF'
[Unit]
Description=Gateway read-only readiness probe (no-auth, for independent review)
Documentation=file:/home/ops/gateway/gateway_readiness.py
After=network.target nginx.service

[Service]
Type=simple
User=ops
Group=ops
WorkingDirectory=/home/ops/gateway
ExecStart=/usr/bin/python3 /home/ops/gateway/gateway_readiness.py --port 18640 --host 127.0.0.1
Restart=always
RestartSec=5
# 只读探测：不需要写权限
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadOnlyPaths=/home/ops/gateway
StandardOutput=append:/var/log/gateway-readiness.log
StandardError=append:/var/log/gateway-readiness.log

[Install]
WantedBy=multi-user.target
UNIT_EOF
echo "   -> $UNIT"

echo "== 3/4 启动 =="
systemctl daemon-reload
systemctl enable --now gateway-readiness.service
sleep 2
echo "   $(systemctl is-active gateway-readiness.service)"
echo "   已用端口: $(ss -tln 2>/dev/null | grep -c ':18640' || echo 0)"

echo "== 4/4 自检 =="
CODE=$(curl -s --max-time 10 -o /tmp/rd.json -w '%{http_code}' http://127.0.0.1:18640/readiness 2>/dev/null || echo ERR)
echo "   /readiness -> $CODE"
if [ "$CODE" = "200" ]; then
    /usr/bin/python3 -c '
import json
d = json.load(open("/tmp/rd.json"))
print("   backends %s/%s verdict=%s" % (d["backends_alive"], d["backends_total"], d["verdict"]))
' 2>/dev/null || true
    echo
    echo "完成。复核方可直接访问（无需凭据）："
    echo "  https://100.127.82.84:8443/readiness"
else
    echo "[WARN] /readiness 未就绪，请查 /var/log/gateway-readiness.log" >&2
fi
