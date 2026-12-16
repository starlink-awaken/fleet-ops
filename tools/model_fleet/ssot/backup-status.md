# 冷备状态（2026-12-16 实测）

冷备目标：`unit-nas-01:/mnt/@usb/sdb/model-fleet-cold`（13T USB 盘，当前 16G 已用）

## 已冷备（7 个模型，16G，逐项校验通过）

| 模型 | 大小 | 文件数 | 来源 |
|---|---|---|---|
| flaglow/BAAI-bge-reranker-v2-m3-mlx-fp16 | 2.2G | 7 | unit-mac-03 |
| ggml-org/GLM-OCR-GGUF | 1.4G | 4 | unit-mac-03 |
| lmstudio-community/Qwen3-VL-4B-Instruct-MLX-4bit | 2.9G | 28 | unit-mac-03 |
| lmstudio-community/gemma-4-E4B-it-GGUF | 5.9G | 4 | unit-mac-03 |
| mlx-community/Kokoro-82M-bf16 | 372M | 120 | unit-mac-03 |
| mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit | 2.9G | 30 | unit-mac-03 |
| mlx-community/bge-m3-mlx-4bit | 322M | 9 | unit-mac-03（曾因超时残缺2文件，已重传修复） |

## unit-mac-02 存量盘点（2026-12-16，tier 待升级）

该机外置约 8T / 5 卷，实测存量 **73 条 / 1005GB**（全量底账见 `external-assets-unit-mac-02.yaml`）：

| 来源卷 | 层 | 模型数 | 体积 | 状态 |
|---|---|---|---|---|
| SHAREDMODEL/lmstudio | 温备主库 | 55 | 774.8G | 已软链暴露到 `~/.lmstudio/models`（23 publisher），纳入主 SSOT |
| MOVESPEED/cold-models | 本地冷备 | 2 | 114.8G | 登记底账，未并入在线 hosts |
| Data/omlx-weights/lmstudio | 本地冷备 | 16 | 115.7G | 登记底账，跨卷重复按 path 去重 |

- 3 个残缺/占位（bytes<100MB）仅在底账标 WARN，不进主 SSOT。
- 主 SSOT 合并后 63 模型/895G；`verify --node unit-mac-02` = 50 OK / 2 MISMATCH（副本微差）/ 0 MISSING。

## 未冷备（原因）

- **unit-mac-04 的 25 个独有模型（551G）——链路已打通（2026-12-16）**：创造者授权后，已将 u04 专用公钥 `genesis-backup-to-nas` 追加到 NAS `authorized_keys`（追加前备份，未动现有 5 条），并在 u04 `~/.ssh/config` 配置 `unit-nas-01` 别名（IdentityFile=genesis_nas_ed25519, HostKeyAlias=100.78.228.91）。`ssh unit-nas-01` 实测免密登录 OK。tar-over-ssh 端到端验证：bge-m3-mlx-4bit 321M → NAS 18 文件/322M 完整落盘（BACKUP_OK）。551G 全量冷备可分批执行（tar-over-ssh 单模型约 1-7 分钟，视大小）。
- **MBP primary 的 2 个（Qwythos GGUF 6.16G + Qwen3-Coder-Next 41.8G）**：本机到 NAS 链路仅 ~5MB/s（41.8G 需 2.3h）。bge-m3 已从本机测试性冷备（计入上表）。
- 其余跨机重复模型：按 SSOT primary 去重，由各 primary 节点负责，不重复冷备。

## 冷备方法

tar-over-ssh（rsync/scp 与 NAS 旧 SFTP 不兼容）：
```bash
ssh <源机> "cd ~/.lmstudio/models/<pub> && tar cf - <model> | \
  ssh -o BatchMode=yes unit-nas-01 'cd /mnt/@usb/sdb/model-fleet-cold/<pub> && tar xf -'"
```
或用 `fleet.py cold-backup --node <primary> --apply`。
