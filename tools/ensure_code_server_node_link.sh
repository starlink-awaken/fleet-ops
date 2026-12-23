#!/bin/sh
# ensure_code_server_node_link.sh —— 保证 code-server 的 VS Code server bundle 根下
# 有一个可用的 node 二进制（libexec/lib/vscode/node），且该 node **不在 Homebrew Cellar 内**。
#
# 为什么需要它（实测，非推断）:
#   · brew 打包的 code-server **缺了** libexec/lib/vscode/node 这个二进制;
#     而 libexec/lib/vscode/bin/code-server-oss 里写死了 "$ROOT/node" "$ROOT/out/server-main.js"
#     ⇒ 缺 node 时该脚本直接不可执行。
#   · 手工补的软链住在 **Cellar 内**（/opt/homebrew/opt/code-server → Cellar/code-server/<版本>）
#     ⇒ brew reinstall / upgrade 会重建该版本目录 ⇒ **软链必然丢失**。
#   · 且软链若指向 /opt/homebrew/opt/node@22/bin/node，其**物理路径**在 Cellar/node@22/<版本> 内
#     ⇒ `brew uninstall node@22` 同样会打断依赖 ⇒ 那不算「迁出 Cellar」。
# ⇒ 本脚本把「补软链」变成**可自愈**动作，并把目标钉在**非 Cellar** 的独立运行时上
#   （由 tools/install_standalone_node.sh 安装到 ~/.local/share/fleet-ops/runtime/node）。
#
# ⚠ 边界（重要，别误读）:
#   · code-server **运行中的服务不依赖这个软链** —— CLI 走 eval(import(out/server-main.js))
#     **进程内加载** VS Code server，不 spawn bin/code-server-oss;
#     ⇒ 软链缺失的爆炸半径仅限那一个脚本，不会让 3000 端口挂掉。
#   · 本脚本**只管理这一个路径**，不删任何其它文件、不动 code-server 的配置与进程。
#   · 路径存在但**非软链**（发行版自备实体文件）时一律**不覆盖**。
#
# ⚠ 写法约束（macOS bash 3.2 + 非 UTF-8 locale 的已知坑）:
#   变量引用**一律用 ${VAR} 定界** —— "$VAR" 紧跟全角字符时，bash 3.2 会把多字节字符
#   的首字节吃进变量名（实测报 "NODE?: unbound variable"）。
#
# 用法:
#   ensure_code_server_node_link.sh            # 等价 --check（只读）
#   ensure_code_server_node_link.sh --check    # 只读体检: 健康 exit 0，需要修/需要迁移 exit 1
#   ensure_code_server_node_link.sh --apply    # 幂等修复: 健康则零写入
#
# 环境变量（测试用，生产由 LaunchAgent 注入）:
#   FLEETOPS_CS_PREFIX       code-server 安装前缀（默认 brew --prefix code-server）
#   FLEETOPS_RUNTIME_NODE    独立 node 运行时的**显式**路径（优先，命中即用）
#   FLEETOPS_RUNTIME_NODE_DIR 独立 node 运行时**根目录**（默认 ~/.local/share/fleet-ops/runtime/node）
#   FLEETOPS_NODE_BIN        目标 node 二进制的显式覆盖（兼容旧口径，优先于自动发现）
#   FLEETOPS_CS_LOG          日志文件（默认 ~/.local/share/fleet-ops/code-server-nodelink.log）
set -eu

MODE=check
case "${1:-}" in
  --check) MODE=check ;;
  --apply) MODE=apply ;;
  -h|--help) sed -n "2,45p" "$0"; exit 0 ;;
  "") ;;
  *) printf "未知参数: %s\n" "$1" >&2; exit 2 ;;
esac

CS_PREFIX="${FLEETOPS_CS_PREFIX:-}"
NODE_BIN="${FLEETOPS_NODE_BIN:-}"
RUNTIME_NODE="${FLEETOPS_RUNTIME_NODE:-}"
RUNTIME_NODE_DIR="${FLEETOPS_RUNTIME_NODE_DIR:-${HOME}/.local/share/fleet-ops/runtime/node}"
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

# 解析到**物理路径**（跟随每一段软链）—— 判「是否在 Cellar 内」必须用物理路径:
#   /opt/homebrew/opt/node@22/bin/node 文本上不含 Cellar，物理路径却含。
abs_real() {
  _p="$1"
  _n=0
  while [ -L "${_p}" ] && [ "${_n}" -lt 32 ]; do
    _t=$(readlink "${_p}" 2>/dev/null || true)
    [ -n "${_t}" ] || break
    case "${_t}" in
      /*) _p="${_t}" ;;
      *) _p="$(dirname "${_p}")/${_t}" ;;
    esac
    _n=$((_n + 1))
  done
  _d=$(dirname "${_p}")
  _b=$(basename "${_p}")
  _rd=$(cd "${_d}" 2>/dev/null && pwd -P) || _rd="${_d}"
  printf "%s\n" "${_rd}/${_b}"
}

in_cellar() {
  case "$1" in
    */Cellar/*|*/Cellar) return 0 ;;
    *) return 1 ;;
  esac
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

# code-server CLI 的 shebang —— 这是**运行中那个 code-server 实际用的 node**。
cli_shebang_node() {
  cs_bin=$(command -v code-server 2>/dev/null || true)
  if [ -z "${cs_bin}" ]; then
    for c in /opt/homebrew/bin/code-server /usr/local/bin/code-server; do
      if [ -f "${c}" ]; then cs_bin="${c}"; break; fi
    done
  fi
  [ -n "${cs_bin}" ] && [ -f "${cs_bin}" ] || return 1
  shebang=$(head -1 "${cs_bin}" 2>/dev/null || true)
  case "${shebang}" in
    "#!Bogus"*) return 1 ;;
    "#!"*)
      cand=$(printf "%s" "${shebang}" | cut -c2-)
      [ -x "${cand}" ] && { printf "%s\n" "${cand}"; return 0; }
      ;;
  esac
  return 1
}

# 选出目标 node。
#   规则 1（**显式优先**）: FLEETOPS_NODE_BIN / FLEETOPS_RUNTIME_NODE 命中即用，**原样尊重**。
#   规则 2（自动发现）: 独立运行时 → CLI shebang → 常见 opt 路径 → PATH;
#                     其中**非 Cellar 的候选优先**（这才是「迁出 Cellar」的关键）。
#   规则 3: 若所有可用候选都在 Cellar 内 ⇒ 仍取第一个可用（保服务不挂），但状态标 cellared。
pick_node() {
  for c in "${NODE_BIN}" "${RUNTIME_NODE}"; do
    if [ -n "${c}" ] && [ -x "${c}" ]; then
      printf "%s\n" "${c}"
      return 0
    fi
  done
  auto_first=""
  for c in "${RUNTIME_NODE_DIR}/bin/node" "$(cli_shebang_node 2>/dev/null || true)" \
           /opt/homebrew/opt/node@22/bin/node /opt/homebrew/opt/node/bin/node /usr/local/bin/node; do
    [ -n "${c}" ] || continue
    [ -x "${c}" ] || continue
    if [ -z "${auto_first}" ]; then auto_first="${c}"; fi
    if ! in_cellar "$(abs_real "${c}")"; then
      printf "%s\n" "${c}"
      return 0
    fi
  done
  if command -v node >/dev/null 2>&1; then
    c=$(command -v node)
    [ -x "${c}" ] || c=""
    if [ -n "${c}" ]; then
      [ -n "${auto_first}" ] || auto_first="${c}"
      if ! in_cellar "$(abs_real "${c}")"; then
        printf "%s\n" "${c}"
        return 0
      fi
    fi
  fi
  [ -n "${auto_first}" ] || return 1
  printf "%s\n" "${auto_first}"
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

NODE=$(pick_node) || {
  log "SKIP 未找到可用的 node 二进制"
  exit 0
}
NODE_REAL=$(abs_real "${NODE}")
NODE_CELLARED=no
in_cellar "${NODE_REAL}" && NODE_CELLARED=yes

cur=""
if [ -L "${LINK}" ]; then
  cur=$(readlink "${LINK}" 2>/dev/null || true)
fi

cur_ok=no
cur_real=""
if [ -n "${cur}" ]; then
  case "${cur}" in
    /*) tgt="${cur}" ;;
    *) tgt="${VS_DIR}/${cur}" ;;
  esac
  if [ -x "${tgt}" ]; then
    cur_ok=yes
    cur_real=$(abs_real "${tgt}")
  fi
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

# 迁移判定: 软链健康，但**目标在 Cellar 内** ⇒ 依赖还没迁出去。
#   若存在非 Cellar 的目标 ⇒ 需要迁移（重定向到它）;
#   若目标本身就在 Cellar 且没有替代 ⇒ 维持现状，但明确标 cellared。
cur_cellared=no
if [ "${cur_ok}" = yes ]; then
  in_cellar "${cur_real}" && cur_cellared=yes
fi

if [ "${state}" = ok ] && [ "${cur_cellared}" = yes ]; then
  if [ "${NODE_CELLARED}" = no ]; then
    state=needs-migration
  else
    state=cellared
  fi
fi

if [ "${state}" = ok ]; then
  log "OK ${LINK} -> ${cur}（已健康，零写入）"
  printf "state=ok|link=%s|target=%s\n" "${LINK}" "${cur}"
  exit 0
fi

if [ "${state}" = cellared ]; then
  log "WARN ${LINK} -> ${cur} 仍指向 Cellar 内的 node（${cur_real}）且无可用替代（node=${NODE}）"
  printf "state=cellared|link=%s|target=%s|realpath=%s\n" "${LINK}" "${cur}" "${cur_real}"
  if [ "${MODE}" = check ]; then exit 1; fi
  exit 0
fi

if [ "${MODE}" = check ]; then
  if [ "${state}" = needs-migration ]; then
    log "NEED_MIGRATION ${LINK} -> ${cur}（仍在 Cellar 内: ${cur_real}）应改指 ${NODE}"
    printf "state=needs-migration|link=%s|target=%s|new_target=%s\n" "${LINK}" "${cur}" "${NODE}"
  else
    log "NEED_REPAIR ${LINK} 缺失或指向失效（当前指向=${cur}）"
    printf "state=needs-repair|link=%s|target=%s\n" "${LINK}" "${cur}"
  fi
  exit 1
fi

if ln -sfn "${NODE}" "${LINK}"; then
  if [ "${state}" = needs-migration ]; then
    log "MIGRATED ${LINK} ${cur} -> ${NODE}（已迁出 Cellar）"
    printf "state=migrated|link=%s|target=%s|from=%s\n" "${LINK}" "${NODE}" "${cur}"
  else
    log "FIXED ${LINK} -> ${NODE}（自愈完成）"
    printf "state=repaired|link=%s|target=%s\n" "${LINK}" "${NODE}"
  fi
  exit 0
fi

log "ERROR 无法建立 ${LINK} -> ${NODE}"
printf "state=error|link=%s|target=%s\n" "${LINK}" "${NODE}"
exit 2
