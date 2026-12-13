#!/bin/bash
# 安装网关只读就绪自检（gateway_readiness）—— **不需要 sudo**。
#
# ## 为什么需要
# 网关加 basic auth 后，独立复核方没有密码就无法验证后端存活
# （实测复核包有 7 项只能标 UNK）。
# `/readiness` 只返回 http 状态码，不含业务数据 ⇒ 可以免认证。
#
# ## 为什么用 `systemd --user` 而不是系统服务
# 实测：`ops` 用户**没有 crontab**，但 `systemctl --user` 可用，
# 且 `loginctl enable-linger ops` **无需 sudo** 即可开启（已开启）。
# ⇒ 用 user service 就能做到「重启后自动起 + 崩了自动重启」，且不用提权。
#
# ## 用法
#     bash /home/ops/gateway/install-readiness.sh
#
# ## 回滚
#     systemctl --user disable --now gateway-readiness.service
#     rm ~/.config/systemd/user/gateway-readiness.service
#     systemctl --user daemon-reload

set -uo pipefail

SRC="/home/ops/gateway/gateway_readiness.py"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT="$UNIT_DIR/gateway-readiness.service"

[ -f "$SRC" ] || { echo "[FAIL] 缺少 $SRC" >&2; exit 3; }

echo "== 1/5 校验脚本 =="
/usr/bin/python3 -c "import ast;ast.parse(open('$SRC').read())" || { echo "[FAIL] 语法错误" >&2; exit 4; }
echo "   语法 OK"

echo "== 2/5 确保 linger（登出后服务仍运行）=="
CUR=$(loginctl show-user "$(id -un)" --property=Linger 2>/dev/null | cut -d= -f2)
if [ "$CUR" = "yes" ]; then
    echo "   Linger 已开启"
else
    loginctl enable-linger "$(id -un)" 2>/dev/null && echo "   已开启 Linger" \
        || { echo "   [WARN] 开不了 Linger ⇒ 登出后服务会停；可让管理员执行" >&2; \
             echo "          sudo loginctl enable-linger $(id -un)" >&2; }
fi

echo "== 3/5 写 user 单元 =="
mkdir -p "$UNIT_DIR"
cat > "$UNIT" <<'UNIT_EOF'
[Unit]
Description=Gateway read-only readiness probe (no-auth, for independent review)
After=network.target

[Service]
Type=simple
WorkingDirectory=/home/ops/gateway
ExecStart=/usr/bin/python3 /home/ops/gateway/gateway_readiness.py --port 18640 --host 127.0.0.1
Restart=always
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
StandardOutput=append:/home/ops/gateway/readiness.log
StandardError=append:/home/ops/gateway/readiness.log

[Install]
WantedBy=default.target
UNIT_EOF
echo "   -> $UNIT"

echo "== 4/5 清理手动进程并启动 =="
pkill -f "gateway_readiness.py --port 18640" 2>/dev/null || true
sleep 1
systemctl --user daemon-reload
systemctl --user enable --now gateway-readiness.service
sleep 3
echo "   $(systemctl --user is-active gateway-readiness.service)"

echo "== 5/5 自检 =="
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
    echo "[WARN] 未就绪，查 ~/gateway/readiness.log" >&2
fi
