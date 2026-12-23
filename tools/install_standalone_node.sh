#!/bin/sh
# install_standalone_node.sh —— 把 code-server 依赖的 node 运行时装到 **Cellar 之外**的稳定路径。
#
# 为什么需要它（实测，非推断）:
#   · code-server 的 VS Code server bundle 期望 `libexec/lib/vscode/node` 存在;
#     而 `libexec/lib/vscode/bin/code-server-oss` 写死 "$ROOT/node" ⇒ 缺 node 时不可执行。
#   · 该路径位于 **brew Cellar 内**（/opt/homebrew/opt/code-server → Cellar/code-server/<版本>）
#     ⇒ brew reinstall / upgrade 重建版本目录 ⇒ 软链必丢。
#   · 即使软链重建，若目标 node 仍指向 /opt/homebrew/opt/node@22/bin/node（真实路径在
#     Cellar/node@22/<版本> 内）⇒ 只要 `brew uninstall node@22` 依赖就断 ⇒ **没真迁出 Cellar**。
# ⇒ 本脚本从 nodejs.org 取**官方**发行包（与当前在用的 node@22 同版本），只落 `bin/node` 一个
#   二进制到 ~/.local/share/fleet-ops/runtime/node/ ⇒ 该二进制**与 Homebrew 完全无关**:
#   brew reinstall / upgrade / uninstall node@22 都不影响它。
#
# 用法:
#   install_standalone_node.sh --check    # 只读体检（已就位 exit 0，否则 exit 1）
#   install_standalone_node.sh --apply    # 幂等安装（已就位则零写入）
#
# 环境变量（测试/离线用，生产不必设）:
#   FLEETOPS_RUNTIME_NODE_DIR  安装根目录（默认 ~/.local/share/fleet-ops/runtime/node）
#   FLEETOPS_NODE_VERSION      目标版本（默认 22.23.4 = code-server 当前在用的 node@22 版本）
#   FLEETOPS_NODE_SHA256       期望的 tarball sha256（默认按架构内置; 换版本必须同时换它）
#   FLEETOPS_NODE_BASE_URL     下载基址（默认 https://nodejs.org/dist）
#   FLEETOPS_NODE_TARBALL      本地 tarball 路径（离线/测试用; 给了就不下载）
#   FLEETOPS_NODE_CLONE_FROM   本机已有的 node 二进制路径（离线克隆; 给了就不下载）
#
# 两条离线通道（都不需要外网）:
#   --from-local <node 二进制>  克隆本机现成的 node（字节与在跑的那个完全一致）
#   FLEETOPS_NODE_TARBALL=<tar.gz>  用已备好的官方发行包（sha256 仍会校验）
#
# ⚠ 写法约束（macOS bash 3.2 + 非 UTF-8 locale 的已知坑）: 变量引用**一律用 ${VAR} 定界**。
set -eu

MODE=check
CLONE_FROM="${FLEETOPS_NODE_CLONE_FROM:-}"
while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE=check; shift ;;
    --apply) MODE=apply; shift ;;
    --from-local) CLONE_FROM="${2:-}"; shift 2 ;;
    -h|--help) sed -n "2,36p" "$0"; exit 0 ;;
    *) printf "未知参数: %s\n" "$1" >&2; exit 2 ;;
  esac
done

DEFAULT_VERSION="22.23.4"
# 官方 SHASUMS256.txt（nodejs.org/dist/v22.23.4/SHASUMS256.txt）里的官方哈希。
SHA_ARM64="c9e1dbc748b33ed2d14f42445191ecaf14c56259c7a9a26d0042c49ec2b66428"
SHA_X64="efcc2b0db6f94bf53eddb038fe2b370277a042bd29e4f19b8f8e23598795b819"

VERSION="${FLEETOPS_NODE_VERSION:-${DEFAULT_VERSION}}"
RUNTIME_DIR="${FLEETOPS_RUNTIME_NODE_DIR:-${HOME}/.local/share/fleet-ops/runtime/node}"
BASE_URL="${FLEETOPS_NODE_BASE_URL:-https://nodejs.org/dist}"
DEST="${RUNTIME_DIR}/bin/node"
META="${RUNTIME_DIR}/INSTALL-META.txt"

case "$(uname -m)" in
  arm64|aarch64) ARCH=arm64 ;;
  x86_64) ARCH=x64 ;;
  *) printf "不支持的架构: %s\n" "$(uname -m)" >&2; exit 3 ;;
esac

case "${ARCH}" in
  arm64) DEFAULT_SHA="${SHA_ARM64}" ;;
  x64) DEFAULT_SHA="${SHA_X64}" ;;
esac
EXPECT_SHA="${FLEETOPS_NODE_SHA256:-${DEFAULT_SHA}}"

log() {
  ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  printf "[%s] %s\n" "${ts}" "$*"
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

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d" " -f1;
  elif command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1" | cut -d" " -f1;
  else echo "NO_SHA_TOOL"; fi
}

# ---- 只读体检 ----
inspect() {
  if [ ! -e "${DEST}" ]; then
    printf "state=missing|dir=%s\n" "${RUNTIME_DIR}"
    return 1
  fi
  if [ ! -x "${DEST}" ]; then
    printf "state=not-executable|path=%s\n" "${DEST}"
    return 1
  fi
  _ver=$("${DEST}" --version 2>/dev/null || echo "")
  _real=$(abs_real "${DEST}")
  if [ "${_ver}" != "v${VERSION}" ]; then
    printf "state=version-mismatch|path=%s|version=%s|expected=v%s\n" "${DEST}" "${_ver:-none}" "${VERSION}"
    return 1
  fi
  if in_cellar "${_real}"; then
    printf "state=cellared|path=%s|realpath=%s\n" "${DEST}" "${_real}"
    return 1
  fi
  printf "state=ok|path=%s|realpath=%s|version=%s\n" "${DEST}" "${_real}" "${_ver}"
  return 0
}

if [ "${MODE}" = check ]; then
  log "CHECK ${RUNTIME_DIR}（期望 v${VERSION} · ${ARCH}）"
  inspect
  exit $?
fi

# ---- apply：已就位则零写入 ----
if inspect >/dev/null 2>&1; then
  log "OK 已就位，零写入: ${DEST}"
  inspect
  exit 0
fi

# ---- 离线通道: 克隆**本机已有的** node 二进制 ----
# 为什么需要（实测）: 单位站到 nodejs.org 只有 ~165KB/s（家侧 2.2MB/s）⇒ 50MB 的包
#   单次 300s 只到 99%，而 tailnet 传输同样不稳（实测 scp 卡死在 30MB）⇒
#   需要一条**零网络**的路: 直接克隆本机现有的 node 二进制。
#   字节与当前正在跑的那个**完全一致** ⇒ 兼容性零风险。
if [ -n "${CLONE_FROM}" ]; then
  [ -x "${CLONE_FROM}" ] || { log "ERROR 源 node 不可执行: ${CLONE_FROM}"; exit 5; }
  _cv=$("${CLONE_FROM}" --version 2>/dev/null || echo "")
  [ -n "${_cv}" ] || { log "ERROR 源 node 无法执行 --version: ${CLONE_FROM}"; exit 5; }
  if [ "${_cv}" != "v${VERSION}" ]; then
    log "ERROR 源 node 版本不符: got=${_cv} expected=v${VERSION}"
    exit 6
  fi
  log "克隆本地 node: ${CLONE_FROM}（${_cv}）→ ${RUNTIME_DIR}"
  mkdir -p "${RUNTIME_DIR}/bin"
  cp -f "${CLONE_FROM}" "${DEST}.new"
  chmod 755 "${DEST}.new"
  mv "${DEST}.new" "${DEST}"
  {
    printf "version=%s\n" "${VERSION}"
    printf "arch=%s\n" "${ARCH}"
    printf "source=clone:%s\n" "${CLONE_FROM}"
    printf "tarball_sha256=local-clone\n"
    printf "installed_at=%s\n" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  } > "${META}"
  inspect
  exit $?
fi

log "安装独立 node v${VERSION}（${ARCH}）→ ${RUNTIME_DIR}"
TMP=$(mktemp -d)
cleanup() { rm -rf "${TMP}" 2>/dev/null || true; }
trap cleanup EXIT

NAME="node-v${VERSION}-darwin-${ARCH}"
TARBALL="${TMP}/${NAME}.tar.gz"
if [ -n "${FLEETOPS_NODE_TARBALL:-}" ]; then
  SRC="${FLEETOPS_NODE_TARBALL}"
  log "使用本地 tarball: ${SRC}"
  cp "${SRC}" "${TARBALL}"
else
  SRC="${BASE_URL}/v${VERSION}/${NAME}.tar.gz"
  log "下载: ${SRC}"
  # ⚠ 断点续传 + 更长超时: 实测从 02 到 nodejs.org 只有 ~165KB/s，
  #   50MB 的包单次 300s 只到 99% ⇒ 必须可续传，否则每次都从头再来。
  _try=1
  while [ "${_try}" -le 5 ]; do
    if curl -fsSL -C - --connect-timeout 30 --max-time 900 -o "${TARBALL}" "${SRC}"; then
      break
    fi
    _try=$((_try + 1))
    log "下载未完成（第 ${_try} 次重试，继续断点续传）"
    [ "${_try}" -le 5 ] || exit 7
  done
fi

GOT=$(sha256_of "${TARBALL}")
if [ "${GOT}" != "${EXPECT_SHA}" ]; then
  log "ERROR sha256 不匹配: got=${GOT} expected=${EXPECT_SHA}"
  exit 4
fi
log "sha256 校验通过: ${GOT}"

log "解包 bin/node"
tar -xzf "${TARBALL}" -C "${TMP}" "${NAME}/bin/node"
if [ ! -f "${TMP}/${NAME}/bin/node" ]; then
  log "ERROR tarball 内没有 ${NAME}/bin/node"
  exit 5
fi

NEWVER=$("${TMP}/${NAME}/bin/node" --version 2>/dev/null || echo "")
if [ "${NEWVER}" != "v${VERSION}" ]; then
  log "ERROR 解出的二进制版本不符: got=${NEWVER:-none} expected=v${VERSION}"
  exit 6
fi

mkdir -p "${RUNTIME_DIR}/bin"
chmod 755 "${TMP}/${NAME}/bin/node"
cp "${TMP}/${NAME}/bin/node" "${DEST}.new"
chmod 755 "${DEST}.new"
mv "${DEST}.new" "${DEST}"
log "已安装: ${DEST}（${NEWVER}）"

{
  printf "version=%s\n" "${VERSION}"
  printf "arch=%s\n" "${ARCH}"
  printf "source=%s\n" "${SRC}"
  printf "tarball_sha256=%s\n" "${GOT}"
  printf "installed_at=%s\n" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
} > "${META}"

inspect

