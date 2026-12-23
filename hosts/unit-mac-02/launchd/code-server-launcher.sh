#!/bin/sh
# code-server-launcher.sh —— 用**非 Cellar 的独立 node 运行时**启动 code-server。
#
# 为什么需要（实测）:
#   · code-server 的 CLI 是 JS 文件，shebang 写死 #!/opt/homebrew/opt/node@22/bin/node
#     ⇒ **运行中的服务**的解释器仍在 Homebrew Cellar 内（brew uninstall node@22 即断依赖）。
#   · 把它换成独立运行时（~/.local/share/fleet-ops/runtime/node/bin/node，
#     由 tools/install_standalone_node.sh 从 nodejs.org 官方包安装）⇒
#     code-server 的 node 依赖**与 Homebrew 完全解耦**。
#
# 兜底: 独立运行时缺失/不可执行 ⇒ 退回 CLI 自带 shebang（brew node@22），
#       **保证服务总能起来**（不会因为迁移失败而把 3000 弄挂）。
#
# ⚠ 本脚本由 /Library/LaunchDaemons/com.local.code-server.plist 的 ProgramArguments 调用
#   （改 plist 需要 root ⇒ 由 scripts/install_code_server_launcher_daemon.sh 执行）。
#   __HOME__ 占位符由 scripts/sync_unit_mac02_nodelink.sh 渲染。
set -eu

HOME_DIR="${FLEETOPS_HOME_DIR:-__HOME__}"
RUNTIME_NODE="${FLEETOPS_RUNTIME_NODE:-${HOME_DIR}/.local/share/fleet-ops/runtime/node/bin/node}"
CLI_BIN="${FLEETOPS_CODE_SERVER_BIN:-/opt/homebrew/bin/code-server}"

export HOME="${HOME_DIR}"

if [ ! -x "${CLI_BIN}" ]; then
  printf "ERROR 找不到 code-server CLI: %s\n" "${CLI_BIN}" >&2
  exit 1
fi

if [ -x "${RUNTIME_NODE}" ]; then
  exec "${RUNTIME_NODE}" "${CLI_BIN}" "$@"
fi

printf "WARN 独立 node 运行时缺失，退回 CLI 自带解释器: %s\n" "${RUNTIME_NODE}" >&2
exec "${CLI_BIN}" "$@"
