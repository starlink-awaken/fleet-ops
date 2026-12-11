#!/bin/sh
# 通过 qemu-guest-agent 向 VM 注入 SSH 公钥（root）。
# 为什么要绕这一道：VM 重建过，宿主 root 的 key 不再被信任；
# 而 qm guest exec 是唯一不需要 SSH 就能在 guest 内执行命令的通道。
set -u

PUBKEY_FILE="${1:-/tmp/vm_pubkey.txt}"
[ -f "$PUBKEY_FILE" ] || { echo "缺少公钥文件 $PUBKEY_FILE" >&2; exit 2; }
PUB=$(tr -d '\n' < "$PUBKEY_FILE")
[ -n "$PUB" ] || { echo "公钥为空" >&2; exit 2; }
B64=$(printf '%s' "$PUB" | base64 | tr -d '\n')

for vmid in 101 102; do
    printf '  vm%s: ' "$vmid"
    out=$(qm guest exec "$vmid" --timeout 30 -- /bin/sh -c "
        mkdir -p /root/.ssh
        echo '$B64' | base64 -d > /tmp/.newkey
        touch /root/.ssh/authorized_keys
        grep -qF \"\$(cat /tmp/.newkey)\" /root/.ssh/authorized_keys || cat /tmp/.newkey >> /root/.ssh/authorized_keys
        rm -f /tmp/.newkey
        chmod 700 /root/.ssh; chmod 600 /root/.ssh/authorized_keys
        echo \"keys=\$(wc -l < /root/.ssh/authorized_keys | tr -d ' ')\"
    " 2>&1)
    case "$out" in
        *'"exitcode" : 0'*) echo "$(printf '%s' "$out" | sed -n 's/.*"out-data" : "\([^"]*\)".*/\1/p' | tr -d '\\n' | head -c 40)" ;;
        *) echo "失败: $(printf '%s' "$out" | head -c 120)" ;;
    esac
done
