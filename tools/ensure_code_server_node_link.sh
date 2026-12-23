#!/bin/sh
# ensure_code_server_node_link.sh —— 保证 code-server 的 VS Code server bundle 根下
# 有一个可用的 node 二进制（libexec/lib/vscode/node）。
#
# 为什么需要它（实测，非推断）:
#   · brew 打包的 code-server **缺了** libexec/lib/vscode/node 这个二进制;
#     而 libexec/lib/vscode/bin/code-server-oss 里写死了 "$ROOT/node" "$ROOT/out/server-main.js"
#     ⇒ 缺 node 时该脚本直接不可执行。
#   · 手工补的软链住在 **Cellar 内**（/opt/homebrew/Cellar/code-server/<版本>/...）
#     ⇒ brew reinstall / upgrade 会重建该版本目录 ⇒ **软链必然丢失**。
#   ⇒ 本脚本把「补软链」变成**可自愈**的常态动作: 丢了就补，指向稳定路径。
#
# ⚠ 边界（重要，别误读）:
#   · code-server **运行中的服务不依赖这个软链** —— CLI 走 eval(import(out/server-main.js))
#     **进程内加载** VS Code server，不 spawn bin/code-server-oss;
#     ⇒ 软链缺失的爆炸半径仅限那一个脚本，不会让 3000 端口挂掉。
#   · 本脚本**只管理这一个路径**，不删任何其它文件、不动 code-server 的配置与进程。
#
# ⚠ 写法约束（macOS bash 3.2 + 非 UTF-8 locale 的已知坑）:
#   变量引用**一律用 ${VAR} 定界** —— "$VAR" 紧跟全角字符时，bash 3.2 会把多字节字符
#   的首字节吃进变量名（实测报 "NODE?: unbound variable"）。
#
# 用法:
#   ensure_code_server_node_link.sh            # 等价 --check（只读）
#   ensure_code_server_node_link.sh --check    # 只读体检: 健康 exit 0，需要修 exit 1
#   ensure_code_server_node_link.sh --apply    # 幂等修复: 健康则零写入
#
# 环境变量（测试用，生产不必设）:
#   FLEETOPS_CS_PREFIX  code-server 安装前缀（默认 brew --prefix code-server）
#   FLEETOPS_NODE_BIN   目标 node 二进制（默认按候选顺序自动解析）
#   FLEETOPS_CS_LOG     日志文件（默认 ~/.local/share/fleet-ops/code-server-nodelink.log）
set -eu

MODE=check
case "${1:-}" in
  --check) MODE=check ;;
  --apply) MODE=apply ;;
  -h|--help) sed -n "2,32p" "$0"; exit 0 ;;
  "") ;;
  *) printf "未知参数: %s\n" "$1" >&2; exit 2 ;;
esac

CS_PREFIX="${FLEETOPS_CS_PREFIX:-}"
NODE_BIN="${FLEETOPS_NODE_BIN:-}"
LOG_FILE="${FLEETOPS_CS_LOG:-${HOME}/.local/share/fleet-ops/code-server-nodelink.log}"

log() {
  ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  line="[${ts}] $*"
  printf "%s\n" "${line}"
  if [ -n "${LOG_FILE}" ]; then
    mkdir -p "$(dirname "${LOG_FILE}")" 2>/dev/null || true
    printf "%s\n" "${line}" >> "${LOG_FILE}" 2>/dev/null || true
  fi
}

resolve_prefix() {
  if [ -n "${CS_PREFIX}" ]; then
    printf "%s\n" "${CS_PREFIX}"
    return 0
  fi
  if command -v brew >/dev/null 2>&1; then
    p=$(brew --prefix code-server 2>/dev/null || true)
    if [ -n "${p}" ]; then
      printf "%s\n" "${p}"
      return 0
    fi
  fi
  for p in /opt/homebrew/opt/code-server /usr/local/opt/code-server; do
    if [ -d "${p}" ]; then
      printf "%s\n" "${p}"
      return 0
    fi
  done
  return 1
}

# 目标 node 的候选顺序（越靠前越权威）:
#   1) 显式覆盖;
#   2) code-server 启动脚本的 shebang —— 这就是**运行中那个 code-server 实际用的 node**，
#      且 /opt/homebrew/opt/node@22/bin/node 是 brew 的稳定 opt 路径（Cellar 升级不会变）;
#   3) 常见 opt 路径;
#   4) PATH 里的 node。
resolve_node() {
  if [ -n "${NODE_BIN}" ]; then
    printf "%s\n" "${NODE_BIN}"
    return 0
  fi
  cs_bin=$(command -v code-server 2>/dev/null || true)
  if [ -z "${cs_bin}" ]; then
    for c in /opt/homebrew/bin/code-server /usr/local/bin/code-server; do
      if [ -f "${c}" ]; then cs_bin="${c}"; break; fi
    done
  fi
  if [ -n "${cs_bin}" ] && [ -f "${cs_bin}" ]; then
    shebang=$(head -1 "${cs_bin}" 2>/dev/null || true)
    case "${shebang}" in
      "#!Bogus"*) : ;;
      "#!"*)
        cand=$(printf "%s" "${shebang}" | cut -c2-)
        if [ -x "${cand}" ]; then
          printf "%s\n" "${cand}"
          return 0
        fi
        ;;
    esac
  fi
  for c in /opt/homebrew/opt/node@22/bin/node /opt/homebrew/opt/node/bin/node /usr/local/bin/node; do
    if [ -x "${c}" ]; then
      printf "%s\n" "${c}"
      return 0
    fi
  done
  if command -v node >/dev/null 2>&1; then
    command -v node
    return 0
  fi
  return 1
}

PREFIX=$(resolve_prefix) || {
  log "SKIP 未找到 code-server 安装前缀（未安装？）"
  exit 0
}
VS_DIR="${PREFIX}/libexec/lib/vscode"
LINK="${VS_DIR}/node"

if [ ! -d "${VS_DIR}" ]; then
  log "SKIP ${VS_DIR} 不存在（code-server 未安装或布局变化）"
  exit 0
fi

NODE=$(resolve_node) || {
  log "SKIP 未找到可用的 node 二进制"
  exit 0
}

cur=""
if [ -L "${LINK}" ]; then
  cur=$(readlink "${LINK}" 2>/dev/null || true)
fi

cur_ok=no
if [ -n "${cur}" ]; then
  case "${cur}" in
    /*) tgt="${cur}" ;;
    *) tgt="${VS_DIR}/${cur}" ;;
  esac
  if [ -x "${tgt}" ]; then cur_ok=yes; fi
fi

if [ ! -e "${LINK}" ] && [ ! -L "${LINK}" ]; then
  state=missing
elif [ -e "${LINK}" ] && [ ! -L "${LINK}" ]; then
  state=notsymlink
else
  state=broken
  if [ "${cur_ok}" = yes ]; then state=ok; fi
fi

if [ "${state}" = notsymlink ]; then
  log "OK ${LINK} 已存在且非软链（由发行版提供），不改动"
  printf "state=ok-not-symlink|link=%s\n" "${LINK}"
  exit 0
fi

if [ "${state}" = ok ]; then
  log "OK ${LINK} -> ${cur}（已健康，零写入）"
  printf "state=ok|link=%s|target=%s\n" "${LINK}" "${cur}"
  exit 0
fi

if [ "${MODE}" = check ]; then
  log "NEED_REPAIR ${LINK} 缺失或指向失效（当前指向=${cur}）"
  printf "state=needs-repair|link=%s|target=%s\n" "${LINK}" "${cur}"
  exit 1
fi

if ln -sfn "${NODE}" "${LINK}"; then
  log "FIXED ${LINK} -> ${NODE}（自愈完成）"
  printf "state=repaired|link=%s|target=%s\n" "${LINK}" "${NODE}"
  exit 0
fi

log "ERROR 无法建立 ${LINK} -> ${NODE}"
printf "state=error|link=%s|target=%s\n" "${LINK}" "${NODE}"
exit 2
