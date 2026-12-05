#!/bin/sh
# oMLX 集群的 Python 入口 —— 在 oMLX.app 自带解释器基础上补齐 HF 缓存路径。
#
# 为什么需要它：
#   1) mlx / mlx_lm / mlx_vlm 只存在于 oMLX.app 的 framework-mlx-base 里，
#      裸 python3.11 的 sys.path 不含它 ⇒ 必须走 oMLX.app 自带解释器。
#   2) mlx_lm.server 启动后调用 huggingface_hub 的 scan_cache_dir()，
#      它要求 $HF_HUB_CACHE 存在，否则每次 /v1/models 请求都抛 CacheNotFound
#      （服务器能起、但 API 立即挂）。unit-mac-04 的 ~/.cache/huggingface/hub 不存在，
#      真正的缓存在卷上 /Volumes/Model/hf-cache/hub（124 G，标准 HF 布局）。
#
# 与 omlx-cluster-python 的差别：只多了 HF_HUB_CACHE 等三个环境变量。
# 解释器与 PYTHONPATH 语义完全一致（可直接对照 omlx-cluster-python 核对）。
#
# 用法：作为 models.json 的 "python" 字段 —— CLI 自身启动与它拉起的
#       mlx_lm.server / mlx_vlm.server 子进程都经过这里，环境一致。
set -eu

APP="/Applications/oMLX.app"
RESOURCES="$APP/Contents/Resources"
PYROOT="$RESOURCES/Python"
CPYTHON="$PYROOT/cpython-3.11"
PYTHON="$CPYTHON/bin/python3"
MLX_SITE="$PYROOT/framework-mlx-base/lib/python3.11/site-packages"

export PYTHONHOME="$CPYTHON"
export PYTHONDONTWRITEBYTECODE=1
if [ -n "${PYTHONPATH:-}" ]; then
    export PYTHONPATH="$RESOURCES:$MLX_SITE:$PYTHONPATH"
else
    export PYTHONPATH="$RESOURCES:$MLX_SITE"
fi

# HF 缓存指向卷上真实缓存（124 G）。存在才设 —— 不存在时保持默认，
# 让 huggingface_hub 走它自己的报错路径，而不是被我们静默改道。
HF_CACHE="/Volumes/Model/hf-cache/hub"
if [ -d "$HF_CACHE" ]; then
    export HF_HUB_CACHE="$HF_CACHE"
fi
export HF_HUB_DISABLE_TELEMETRY=1
export TOKENIZERS_PARALLELISM=false

exec "$PYTHON" "$@"
