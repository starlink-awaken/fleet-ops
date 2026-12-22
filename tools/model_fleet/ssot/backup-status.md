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

- **unit-mac-04 的 30 个独有模型（548.4G）——链路打通但吞吐受阻（2026-12-16）**：创造者授权后已将 u04 公钥 `genesis-backup-to-nas` 加入 NAS `authorized_keys`（追加前备份，未动现有 5 条），u04 `~/.ssh/config` 配 `unit-nas-01` 别名，免密登录 OK。端到端验证 bge-m3 321M→NAS 322M 完整落盘。**但实测 u04→NAS tar-over-ssh 吞吐仅 ~0.4MB/s**（whisper 464M 传 6.5 分钟才 150M，已中断并清理残缺副本）。按此速度 548G 需数百小时，**不具可行性**。结论：冷备须走**物理盘直拷**（把 NAS USB 盘接到 u04 本地挂载后用 `ditto`/`cp`，或反向从 u04 外置盘拷到 NAS 盘），不再走 tar-over-ssh。链路/公钥已就绪，待物理盘到位即可执行。
- **MBP primary 的 2 个（Qwythos GGUF 6.16G + Qwen3-Coder-Next 41.8G）**：本机到 NAS 链路仅 ~5MB/s（41.8G 需 2.3h）。bge-m3 已从本机测试性冷备（计入上表）。
- **2026-12-21 追加（P0 温备补齐）**：`incoai/Qwen4-35B-A3B-DFlash2`(754M/3文件) 与 `empero-ai/Qwythos-9B-Claude-Mythos-5-1M-GGUF`(6306MB/7文件) 已由 NAS 冷备经 `unit-mac-03` LAN hop（`192.168.77.235 -> 192.168.77.200`）补齐到 `unit-mac-02:/Volumes/SHAREDMODEL/lmstudio`（tar-over-ssh，实物 du/文件清单校验通过；GGUF AppleDouble 已清理）。SSOT 双副本 hosts 已追加 `unit-mac-02`；本机 `~/.lmstudio/_archive/cold/20261221-150028`（含 Qwen3-Coder-30B-A3B-Instruct-MLX-4bit/Qwythos-GGUF/Qwythos-MLX-oQ8-mtp，共32G）经逐项核对 NAS冷备+u02温备尺寸/文件数一致后，已按用户授权清理释放本机空间。
- **2026-12-21 追加（P0 温备扩展补齐）**：经 SSOT 对账，缺失 `unit-mac-02` 温备的 7 个模型（均已在 NAS 冷备）已通过 `unit-mac-03` LAN hop（NAS 192.168.77.235 -> u02 192.168.77.200，tar-over-ssh）补齐到 u02 `/Volumes/SHAREDMODEL/lmstudio`，并做 du/文件数实物校验：`ggml-org/GLM-OCR-GGUF`(1387M/2)、`lmstudio-community/Qwen3-4B-Instruct-2507-MLX-4bit`(2187M/13)、`sahilchachra/Qwythos-9B-Claude-Mythos-5-1M-mxfp4-mlx`(4563M/9)、`lmstudio-community/gemma-4-E4B-it-GGUF`(6064M/2)、`empero-ai/Qwythos-9B-v2-MTP-Q8_0`(9343M/1)、`fritskarl/Qwen3.6-35B-A3B-Qwable-Holo3-Qwopus-oQ6-mtp`(28153M/15)、`ggml-org/Qwen4-35B-A3B-GGUF`(35589M/5)。SSOT 双副本已追加 `unit-mac-02`，`fleet.py ssot-check=OK`；SSOT 中 `MISSING_WARM(unit-mac-02)=0`。
- 其余跨机重复模型：按 SSOT primary 去重，由各 primary 节点负责，不重复冷备。

## 冷备方法

tar-over-ssh（rsync/scp 与 NAS 旧 SFTP 不兼容）：
```bash
ssh <源机> "cd ~/.lmstudio/models/<pub> && tar cf - <model> | \
  ssh -o BatchMode=yes unit-nas-01 'cd /mnt/@usb/sdb/model-fleet-cold/<pub> && tar xf -'"
```
或用 `fleet.py cold-backup --node <primary> --apply`。

---

## 订正 2026-12-16T09:00Z — u04 全量冷备已完成（上文"不可行"结论作废）

**背景**：上文 §未冷备 对 u04→NAS 的判断基于 tailnet 路径实测 ~0.4MB/s。该吞吐瓶颈是
**选路错误**（同 LAN 却走 tailnet）而非链路本身，已根治，故原"须物理盘直拷/不具可行性"
结论**作废**。

**根因与修复**（详见 `../NETWORK-PLAN.md`）：
- `/tmp/cold-backup-u04.sh` 的 `ssh unit-nas-01` 解析到 tailnet IP → 0.4MB/s。
- 2026-12-16 将传输改用 LAN IP `192.168.77.235`，实测 **110MB/s（快 ~275 倍）**。
- 进一步根治：SSH `Match exec` 自动选路生成器（`inventory_gen.py`）修复了 OpenSSH
  "Host 块内 Match 条件泄漏到所有别名"的 bug（所有别名曾统一解析到 100.64.110.118），
  改为逐别名 `Match host <name>` + `nc:22` 探测，LAN 优先 / tailnet 回退。

**最终结果（2026-12-16T08:54:40Z 完成，append-only 日志 `~/.cold-backup-u04.log`）**：
- 27/27 模型 `BACKUP_OK`，日志 `=== DONE`，**无 MISMATCH**。
- 逐模型按大小校验（源 u04 vs NAS）：源 560422MB / NAS 560425MB，**MISMATCH=0**
  （3MB 差来自 tar 带入的 AppleDouble 元数据）。
- NAS 冷备目录 `/mnt/@usb/sdb/model-fleet-cold`：14 publisher / 36 模型目录（27 本轮 +
  9 历史批次核心小模型）/ **565G**。
- AppleDouble `._*`：已识别为 macOS 元数据垃圾（~1400 文件、<4MB），不影响模型完整性。

**结论**：u04 30 个独有模型（含 Mistral-128B 74G、Qwen3-Coder-Next 52G 等大件）已全量
纳入 NAS 冷备。四层存储体系的冷备层（NAS USB 盘）现已覆盖 u04 primary 全集。

## 阶段2 — 温备→NAS 冷备扩展（2026-12-17，append-only）

**背景**：创造者裁定 X99（unit-node-03）阶段2授权「冷备同步与台账增量登记」（派工单 `X99-STAGE2-COLD-SYNC`，看板 `14409148`）。阶段1已全闭合（`059825e4`）：台账 active / SMART PASS / Tailnet 100.100.127.9 双向直连 / 14TB PVE 存储 `x99-cold-archive`（ext4 13T）登记。

**链路方向裁定（创造者 2026-12-17）**：质疑呈报件 `u02→X99→NAS` 多一跳后，裁定**冷备直接落 NAS 外置盘**（四层体系原定义），不走 X99 中转。X99 保持受限准入宿主（阶段1成果不动），不承担冷备中转、不跑推理、不接生产 VM。

**链路**（u02↛NAS 无互信 SSH ⇒ MBP 编排 tar-over-ssh 流，数据不落 MBP 磁盘）：
- `unit-mac-02:/Volumes/SHAREDMODEL/lmstudio`（温备主库，源只读，779G/57 模型）→ `unit-nas-01:/mnt/@usb/sdb/model-fleet-cold`
- LAN 优先（192.168.77.x，实测 ~90MB/s）；源只读单向；失败即停；AppleDouble 清理；按大小校验；幂等跳过。

**工具**：`tools/model_fleet/u02-nas-cold-sync.sh`（`--list/--one/--all/--verify`，append-only 日志 `evidence/model-fleet/u02-nas-cold-sync-*.log`）。

**增量实测**：53 模型中 28 个已在 NAS（幂等跳过），25 个需补传 / 327GB（verify bad=25）。

**状态**：全量同步进行中（后台任务）；完成后按 `MISMATCH=0` 结果补录最终校验。X99 不加入 nodes 列表（无 primary 模型），其 13T 冷备根留作独立归档能力、本轮不用。旧 `x99-cold-sync.sh` 作废（已完成 1 模型 Jackrong 5.5GB 在 X99+NAS，无害保留）。


**最终结果（2026-12-17）**：`=== DONE ok=53 fail=0 ===`；权威校验 `--verify` = **53 模型 bad=0**（源与 NAS 大小全一致）。本批补传 23 模型（另 30 已存在幂等跳过）；ManniX-ITA 12GB 等大件逐项校验 OK。SSOT `models-inventory.yaml` 已给 53 模型 hosts 增量登记 `unit-nas-01`（YAML 合法，总数仍 63）。证据：`genesis-collaboration/evidence/x99-stage2-20261217/COLD-SYNC-CLOSEOUT.md`。冷备层现覆盖 u02 温备主库 53 模型全集，0 差异。

## 迭代订正 2026-12-17 — SSOT 双副本漂移回写（append-only）

**发现（C）**：`fleet.py:19-23` 优先读本仓 `tools/model_fleet/ssot/models-inventory.yaml`（运行副本），world-genesis 的 `genesis-collaboration/agx-exec/specs/model-fleet/models-inventory.yaml`（文书权威）仅作回退。阶段2 的 nas-01 登记只落运行副本，权威副本从未回写——两副本长期漂移，任何读权威副本的下游都会低估冷备覆盖。

**对账**：两副本 63 模型集合完全相同，差异**仅在 `hosts` 字段 51 处**（运行副本 nas01=52 / 权威副本原 nas01=1，仅本轮 whisper 补登）。

**处置**：以运行副本为准回写权威副本 51 条 hosts；回写后两副本 63 模型**全字段对账差异=0**，权威副本 nas01=52，YAML 合法。未改 bytes/files/primary/path，未动 NAS 实物。

**whisper 专项**：u02 副本经 D 任务方案 A 补全（12 文件 / 470117622 B，与 primary 逐字节一致）；NAS 实物 dry-run `449|449` 幂等、实测 12 文件 / 470117622 B 早已在册。本轮 nas-01 补登属**台账回写**，无新传输。

**遗留（P，另单）**：双副本结构本身仍是漂移隐患——建议①统一为单一权威路径（如 `fleet.py` 只读 world-genesis 权威副本），或②在 `tests/` 加两副本一致性断言。本轮未改 `fleet.py`，待裁定。

