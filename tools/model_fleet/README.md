# Model Fleet — 模型舰队管理体系

SSOT 清单在 world-genesis：`genesis-collaboration/agx-exec/specs/model-fleet/models-inventory.yaml`
设计规格：同目录 `SPEC-MODEL-FLEET-20261216.md`

## 组件

- `fleet.py` — 管理 CLI：`inventory` / `status` / `health` / `verify` / `cold-backup`
- `server.py` — 控制面 HTTP API（127.0.0.1:18690）：`/health` `/inventory` `/status` `/verify?node=X`
- `ai.modelfleet.d.plist` — 控制面 HTTP LaunchAgent 模板
- `ai.modelfleet.health.plist` — 每 10 分钟健康检查 LaunchAgent（已部署本机）
- `health-cron.sh` — 健康检查脚本，结果 append-only 落盘 `evidence/model-fleet/health-*.json`，异常写 `alerts.log`
- `upgrade-lmstudio.sh` — 统一升级脚本（从最新版本节点分发 app）
- `config/tailscale-service-registry.toml` 中 `model-fleet` 服务（T2，expose=http，tailnet only）
- 控制面经 tailscale serve 发布：`http://unit-mac-03/model-fleet`（`/health`、`/inventory` 实测 200）

## 监控

本机已加载 `ai.modelfleet.health`（每 600s）：
```bash
launchctl list | grep modelfleet            # 确认在运行
cat evidence/model-fleet/alerts.log         # 降级告警
ls -1t evidence/model-fleet/health-*.json   # 历史快照（保留最近200份）
```
健康判据：版本统一 0.4.31 + app 存在；server 端口仅参考（CLI 驱动不依赖常驻 server）。

## 集群现状（2026-12-16）

| 节点 | 内存 | LM Studio | 模型 | 盘/角色 |
|---|---|---|---|---|
| unit-mac-04 | 128G | 0.4.31 | 33/551G（外置 `/Volumes/Model`，符号链接） | 算力中枢 + 暖备 |
| unit-mac-03 | 24G | 0.4.31 | 10/27G（内盘） | 推理节点（热备） |
| unit-mac-01 | 64G | 0.4.31 | 0 | 推理节点待命 |
| unit-mac-02 | 64G | 0.4.31（已装，GUI待启动） | 55/779G（外置 SHAREDMODEL，软链暴露） | **温备主节点**（外置约 8T / 5 卷） |
| NAS | - | - | - | 池 11T + USB 13T×2（**冷备**） |
| MBP | 128G | 0.4.31 | 11/82G | 开发/分发中心 |

全集群 CLI 统一 f2451dc（0.4.31）。

## 四层存储

1. **冷备**：`/mnt/@usb/sdb/model-fleet-cold`（NAS USB 13T），全量主源。已落地 unit-mac-03 的 7 个模型（16G）。unit-mac-02 另有 MOVESPEED/cold-models（2 个/114.8G）、Data/omlx-weights（16 个/115.7G）存量冷备，登记于 `ssot/external-assets-unit-mac-02.yaml`。
2. **温备（已落地）**：unit-mac-02 外置约 8T（5 卷已挂载）。主库 `/Volumes/SHAREDMODEL/lmstudio`（55 模型/779G，LM Studio 原生结构）已通过 23 个 publisher 软链暴露到 `~/.lmstudio/models`（不移动原文件）。SSOT 合并 unit-mac-02 存量后共 63 模型/895G，`verify --node unit-mac-02` = 50 OK / 2 MISMATCH（副本微差，见 RECONCILIATION 报告）/ 0 MISSING。
3. **暖备**：目标机外置盘（unit-mac-04 `/Volumes/Model`）。
4. **热备**：目标机内盘 `~/.lmstudio/models`（unit-mac-03 用此模式）。

## 常用命令

```bash
cd /Users/xiamingxing/Project/fleet-ops
python3 tools/model_fleet/fleet.py inventory        # SSOT 清单
python3 tools/model_fleet/fleet.py health           # 集群健康
python3 tools/model_fleet/fleet.py verify --node unit-mac-03   # 校验某机
python3 tools/model_fleet/fleet.py cold-backup --node unit-mac-03          # 冷备 dry-run
python3 tools/model_fleet/fleet.py cold-backup --node unit-mac-03 --apply  # 冷备执行
```

## 关键技术决策

- **冷备用 tar-over-ssh**，不用 rsync/scp：NAS 的旧 SFTP 实现与 macOS rsync 3.5/scp SFTP 模式不兼容（实测报 invalid path / Unknown status），tar 流可靠。
- **分发用 tar + 从最新节点拉**：公网 LM Studio CDN 仅 ~0.05-0.9 MB/s（696MB 要数小时），而机间 LAN 90-117 MB/s。
- **CLI 依赖运行中的 app**：tar 拷贝的 app 丢失代码签名 → 启动崩溃（Killed 9 / load RC134）。新装机器必须用官方 DMG（保留签名），不能只拷 app。

## 待办 / 边界

- [x] 8T 固态"存储中枢"确认 = **unit-mac-02**（外置 5 卷合计约 8.1TB：MODEL-STORE 2T / Data 2T / MOVESPEED+SHAREDWORK+SHAREDMODEL 4.1T），温备主库 SHAREDMODEL 已软链暴露并纳入 SSOT。
- [ ] **unit-mac-02 GUI 启动 LM Studio**：官方 DMG 已装（0.4.31、签名完好、CLI 可用），温备库软链已就位；但 macOS 无法从 SSH/launchd 会话启动 GUI app（LaunchServices "Domain does not support specified action"）。需创造者在本机图形界面双击启动 LM Studio 一次，之后 CLI 才能连上。这是 headless 的硬约束，非安装问题。
- [ ] **unit-mac-02 控制面 LaunchAgent 自启**：`ai.modelfleet.d.plist` 已部署到该机 `~/Library/LaunchAgents/`，但 SSH 会话 `launchctl bootstrap/load` 均返回 "Domain does not support specified action"；前台直跑 `server.py` 实测 `/health`=ok、63 模型。需创造者在本机 GUI 会话 `launchctl load -w ~/Library/LaunchAgents/ai.modelfleet.d.plist` 一次（或双击 plist）。
- [ ] 冷备扩展：unit-mac-04 的 551G 模型库（无 NAS 公钥 + 网络隔离，需先修复互信或走物理盘）。
- [ ] 语音/TTS 与重排模型的 GUI 实际确认（执行方无 GUI 访问能力；CLI 加载受 LM Studio 机制限制，文件完整且 API 可见）。
- [x] tailscale serve 发布 model-fleet（已授权）：unit-mac-03 以 `--http=80 --set-path=/model-fleet` 发布，保留原 18500 serve。原 unit-mac-04 无 tailscale 命令故改由 unit-mac-03 承载。
- [ ] HTTP `/verify?node=<跨机>` 受 launchd 进程 SSH 上下文限制返回全 missing（本机 self verify 正常）；跨机校验请用 CLI `fleet.py verify --node X`（实测 50 OK / 2 MISMATCH / 0 MISSING）。
- [ ] LM 账号互通登录（需创造者本人操作，不代存凭据）。
