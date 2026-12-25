#!/usr/bin/env bash
set -uo pipefail

# 云端 VPS 批量接入 Tailnet (运维中枢纳管)
#
# 前提:
#   1. 在 Tailscale 控制台生成一个【可复用 auth key】(Settings → Keys), 建议设 tag 与较短有效期。
#   2. 通过环境变量 TS_AUTHKEY 传入该 key —— 本脚本不落盘、不入库、不打印。
#   3. 目标主机在 ~/.ssh/config 中已有别名。
#
# 用法:
#   TS_AUTHKEY=tskey-auth-xxxx tools/onboard-cloud-vps-tailscale.sh --dry-run
#   TS_AUTHKEY=tskey-auth-xxxx tools/onboard-cloud-vps-tailscale.sh --apply
#
# 单台指定:
#   TS_AUTHKEY=... tools/onboard-cloud-vps-tailscale.sh --apply tencent-sv hk-vm
#
# 命名与标签约定 (与 inventory/hosts.toml 的 access_name 对齐):
#   tencent-sv -> cloud-vps-01   hk-vm   -> cloud-vps-02
#   tencent-sh -> cloud-vps-03   bj-aly  -> cloud-vps-04
#   aly        -> cloud-vps-05   bd-bj   -> cloud-vps-06
#   bwg2       -> cloud-vps-07   bwg3    -> cloud-vps-08   bwg4 -> cloud-vps-10
#
# ⚠ 每个主机接入后须在 Tailscale 控制台核对实际分配到的 IP 与 tag,
#   再回填 inventory/hosts.toml 的 tailnet_name / tailnet_ip / reach=tailnet。

APPLY=0
DRY_RUN=0
TS_TAG="tag:worker"
TS_ACCEPT_DNS=${TS_ACCEPT_DNS:-false}
TS_ACCEPT_ROUTES=${TS_ACCEPT_ROUTES:-false}
TS_ADVERTISE_ROUTES=${TS_ADVERTISE_ROUTES:-}
TS_ADVERTISE_EXIT=${TS_ADVERTISE_EXIT:-}
INSTALL_PKG=${INSTALL_PKG:-auto}   # auto|apt|dnf|yum|none

# 主机别名 -> tailnet hostname
declare -A HOSTNAME_MAP=(
  [tencent-sv]="cloud-vps-01"
  [hk-vm]="cloud-vps-02"
  [tencent-sh]="cloud-vps-03"
  [bj-aly]="cloud-vps-04"
  [aly]="cloud-vps-05"
  [bd-bj]="cloud-vps-06"
  [bwg2]="cloud-vps-07"
  [bwg3]="cloud-vps-08"
  [bwg4]="cloud-vps-10"
)

ALL_HOSTS=(tencent-sv hk-vm tencent-sh bj-aly aly bd-bj bwg2 bwg3 bwg4)

usage() {
  cat <<'EOF'
用法: TS_AUTHKEY=<key> tools/onboard-cloud-vps-tailscale.sh [--apply|--dry-run] [主机...]

选项:
  --apply           实际执行安装与接入 (默认仅 dry-run)
  --dry-run         只打印计划, 不做任何系统写入
  --tag <tag>       节点标签 (默认 tag:worker)
  --install <mode>  auto|apt|dnf|yum|none (默认 auto)
  --advertise-exit  声明为出口节点
  --accept-dns      接受 MagicDNS 配置
  -h, --help        显示帮助
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply) APPLY=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --tag) TS_TAG="$2"; shift 2 ;;
    --install) INSTALL_PKG="$2"; shift 2 ;;
    --advertise-exit) TS_ADVERTISE_EXIT=1; shift ;;
    --accept-dns) TS_ACCEPT_DNS=true; shift ;;
    -h|--help) usage; exit 0 ;;
    *) TARGETS+=("$1"); shift ;;
  esac
done

TARGETS=(${TARGETS[@]:-})
if [[ ${#TARGETS[@]} -eq 0 ]]; then
  TARGETS=("${ALL_HOSTS[@]}")
fi

if [[ -z "${TS_AUTHKEY:-}" ]]; then
  echo "ERROR: 未设置 TS_AUTHKEY。请在 Tailscale 控制台生成可复用 auth key 后通过环境变量传入。" >&2
  exit 2
fi
if (( APPLY == 1 )) && (( DRY_RUN == 0 )); then
  echo "### 执行模式: 将逐台安装 tailscale 并接入 tailnet。key 不会落盘。 ###"
fi

install_and_join() {
  local alias="$1" ts_host="${HOSTNAME_MAP[$1]}"
  [[ -n "$ts_host" ]] || { echo "[skip] $alias 未在映射表中"; return 0; }

  echo "──────── $alias (tailnet 名: $ts_host, tag: $TS_TAG) ────────"

  if ! ssh -o BatchMode=yes -o ConnectTimeout=10 "$alias" 'true' 2>/dev/null; then
    echo "  [FAIL] SSH 不可达"
    return 1
  fi
  echo "  [ok] SSH 可达"

  # 1. 安装 tailscaled
  local has_ts
  has_ts=$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$alias" 'command -v tailscaled >/dev/null 2>&1 && echo yes || echo no' 2>/dev/null | tail -1)
  if [[ "$has_ts" == "yes" ]]; then
    echo "  [ok] tailscaled 已存在"
  else
    if (( DRY_RUN == 1 )); then
      echo "  [plan] 安装 tailscaled (包管理器: $INSTALL_PKG)"
    else
      ssh -o BatchMode=yes -o ConnectTimeout=60 "$alias" 'bash -s' <<REMOTE_INSTALL
set -e
if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq curl ca-certificates
  curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.noarmor.gpg | install -m 0755 -d /usr/share/keyrings
  curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.tailscale-keyring.list | tee /etc/apt/sources.list.d/tailscale.list
  apt-get update -qq
  apt-get install -y -qq tailscale
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y -q dnf-plugins-core
  dnf config-manager --add-repo https://pkgs.tailscale.com/stable/rhel/9/tailscale.repo
  dnf install -y -q tailscale
elif command -v yum >/dev/null 2>&1; then
  yum install -y -q yum-plugins-core
  yum config-manager --add-repo https://pkgs.tailscale.com/stable/rhel/8/tailscale.repo
  yum install -y -q tailscale
else
  echo "no-supported-package-manager" >&2
  exit 3
fi
REMOTE_INSTALL
      if [[ $? -eq 0 ]]; then
        echo "  [ok] tailscaled 安装完成"
      else
        echo "  [FAIL] tailscaled 安装失败"
        return 1
      fi
    fi
  fi

  # 2. 启动服务
  if (( DRY_RUN == 0 )); then
    ssh -o BatchMode=yes -o ConnectTimeout=20 "$alias" 'systemctl enable --now tailscaled >/dev/null 2>&1; sleep 3' 2>/dev/null
  fi

  # 3. 接入 tailnet
  local up_cmd="tailscale up --hostname=${ts_host} --auth-key=\${TS_AUTHKEY} --advertise-tags=${TS_TAG} --accept-dns=${TS_ACCEPT_DNS} --accept-routes=${TS_ACCEPT_ROUTES}"
  [[ -n "$TS_ADVERTISE_ROUTES" ]] && up_cmd="$up_cmd --advertise-routes=${TS_ADVERTISE_ROUTES}"
  [[ -n "$TS_ADVERTISE_EXIT" ]] && up_cmd="$up_cmd --advertise-exit-node"

  if (( DRY_RUN == 1 )); then
    echo "  [plan] tailscale up --hostname=${ts_host} --advertise-tags=${TS_TAG} ..."
    return 0
  fi

  # key 只经 stdin 传给远端 shell, 不进 argv(避免出现在目标机 ps 输出中), 不回显。
  if printf '%s' "$TS_AUTHKEY" | ssh -o BatchMode=yes -o ConnectTimeout=30 "$alias" \
      "read -r TS_AUTHKEY; export TS_AUTHKEY; bash -c '${up_cmd}'" >/dev/null 2>&1; then
    local ip
    ip=$(ssh -o BatchMode=yes -o ConnectTimeout=15 "$alias" 'tailscale ip -4 2>/dev/null | head -1' 2>/dev/null | tail -1)
    echo "  [ok] 已接入 tailnet, IP=${ip:-未分配}"
    echo "     ⚠ 请在控制台核对该节点 tag, 并回填 inventory/hosts.toml"

    # 4. 装 DERP 主机名钉子(2026-12-11 台账 §0.77)
    #    阿里云 ECS 的内网 DNS(100.100.100.100)落在 100.64.0.0/10 里, 而 Tailscale 把整段
    #    100.64.0.0/10 路由到 tailscale0 ⇒ ⇒ 那台机器**解析不了任何公网域名**
    #    ⇒ ⇒ tailscaled 连不上中枢的 home DERP ⇒ ⇒ 中枢↔它的 TCP 数据面缺**反向腿**
    #    ⇒ ⇒ 观察者 SSH 探针超时 ⇒ ⇒ 采集面把它报成「中继路径不可达」(看着像中继坏了,
    #    其实是自己解析不了中继的**名字**)。
    #    ⇒ ⇒ 新接入的机器**当场**钉好 ⇒ 不用等它第一次"看起来像中继坏了"再回头查。
    if (( DRY_RUN == 0 )); then
      local pin_script
      pin_script="$(cd "$(dirname "$0")/.." && pwd)/scripts/sync_derp_dns_pin.sh"
      if [ -x "$pin_script" ]; then
        if "$pin_script" --apply --host "$alias" >/dev/null 2>&1; then
          echo "  [ok] DERP 主机名钉子已就位(远端 /etc/hosts)"
        else
          echo "  [warn] DERP 主机名钉子没装上 ⇒ 之后跑 scripts/sync_derp_dns_pin.sh --apply 补"
        fi
      fi
    fi
  else
    echo "  [FAIL] tailscale up 失败"
    return 1
  fi
}

fail=0
for t in "${TARGETS[@]}"; do
  install_and_join "$t" || fail=1
done

echo
if (( DRY_RUN == 1 )); then
  echo "[dry-run] 结束, 未做任何系统写入。"
elif (( fail == 0 )); then
  echo "[PASS] 全部目标已接入 tailnet, 待人工核对 IP/tag 并回填清单。"
else
  echo "[FAIL] 部分目标未接入, 见上方逐台输出。"
fi
exit $fail
