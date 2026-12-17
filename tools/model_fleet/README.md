# Model Fleet — 模型舰队管理体系

SSOT 清单在 world-genesis：`genesis-collaboration/agx-exec/specs/model-fleet/models-inventory.yaml`
设计规格：同目录 `SPEC-MODEL-FLEET-20261216.md`

## 组件

- `fleet.py` — 管理 CLI：`inventory` / `status` / `health` / `verify` / `cold-backup`
- `server.py` — 控制面 HTTP API（127.0.0.1:18690）：`/health` `/inventory` `/status` `/verify?node=X`
- `ai.modelfleet.d.plist` — 控制面 HTTP LaunchAgent 模板
- `ai.modelfleet.health.plist` — 每 10 分钟健康检查 LaunchAgent（已部署本机）
- `health-cron.sh` — 健康检查脚本，结果 append-only 落盘 `evidence/model-fleet/health-*.json`，异常写 `alerts.log`
- `upgrade-lmstudio.sh` — 统一维护脚本：`check`（状态）/ `llmster`（headless daemon 分发+启动 API）/ `dmg`（官方 DMG 安装 app）。**注意：app 禁用 tar/ditto 跨机分发（破坏签名），必须每机官方 DMG 安装；headless 能力靠独立的 llmster daemon，可 tar 分发。**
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
- **app 禁用跨机分发（2026-12-16 订正）**：tar/ditto 拷贝 LM Studio.app 会破坏代码签名 → CLI 报 "No valid installation found"、API server 不开、GUI 崩溃（Killed 9 / RC134）。**app 必须每机用官方 DMG 安装**（`hdiutil attach` + `ditto` 从挂载点装，codesign VALID）。公网 CDN ~0.05MB/s，DMG 要数小时，尽量复用已验证的 brew 缓存 DMG。
- **headless 靠独立 llmster daemon**：新版 CLI(f2451dc) 依赖 `~/.lmstudio/llmster/<ver>/llmster`，缺它则报 "No valid installation found"（与 app 版本无关）。llmster 是独立二进制+runtime（codesign VALID），**可 tar 从已装节点分发**到同架构节点，写 `~/.lmstudio/.internal/llmster-install-location.json`，再 `lms server start` 即可 headless 开 API（1234）。用 `upgrade-lmstudio.sh llmster <源> <目标...>` 执行。

## 待办 / 边界

- [x] 8T 固态"存储中枢"确认 = **unit-mac-02**（外置 5 卷合计约 8.1TB：MODEL-STORE 2T / Data 2T / MOVESPEED+SHAREDWORK+SHAREDMODEL 4.1T），温备主库 SHAREDMODEL 已软链暴露并纳入 SSOT。
- [ ] **unit-mac-02 GUI 启动 LM Studio**：官方 DMG 已装（0.4.31、签名完好、CLI 可用），温备库软链已就位；但 macOS 无法从 SSH/launchd 会话启动 GUI app（LaunchServices "Domain does not support specified action"）。需创造者在本机图形界面双击启动 LM Studio 一次，之后 CLI 才能连上。这是 headless 的硬约束，非安装问题。
- [ ] **unit-mac-02 控制面 LaunchAgent 自启**：`ai.modelfleet.d.plist` 已部署到该机 `~/Library/LaunchAgents/`，但 SSH 会话 `launchctl bootstrap/load` 均返回 "Domain does not support specified action"；前台直跑 `server.py` 实测 `/health`=ok、63 模型。需创造者在本机 GUI 会话 `launchctl load -w ~/Library/LaunchAgents/ai.modelfleet.d.plist` 一次（或双击 plist）。
- [x] **unit-mac-01/03 headless 恢复（2026-12-16）**：两机 app 物理丢失（旧进程持有已删除 inode）。官方 DMG 重装 app（0.4.29+2，codesign VALID）+ 从 mac-04 分发 llmster 0.1.4+1 并写 install-location.json。`lms server start` 后 API 1234 = HTTP 200，`lms ls` 正常列模型；mac-01 reranker 实测加载成功。全集群 health 恢复 5/5。
- [ ] unit-mac-01/03 的 GUI app 为 0.4.29+2（低于目标 0.4.31+1）。headless(llmster 0.1.4+1) 已与集群一致、实测可用；app 升级需官方 0.4.31 DMG，可在各机 GUI 内用 app 自动更新完成。
- [ ] 冷备扩展：u04→NAS 链路已打通（公钥已授权加入，bge-m3 322M 验证落盘）；551G 全量冷备待分批 tar-over-ssh 执行。
- [ ] 语音/TTS 与重排模型的 GUI 实际确认（执行方无 GUI 访问能力；CLI 加载受 LM Studio 机制限制，文件完整且 API 可见）。
- [x] tailscale serve 发布 model-fleet（已授权）：unit-mac-03 以 `--http=80 --set-path=/model-fleet` 发布，保留原 18500 serve。原 unit-mac-04 无 tailscale 命令故改由 unit-mac-03 承载。
- [ ] HTTP `/verify?node=<跨机>` 受 launchd 进程 SSH 上下文限制返回全 missing（本机 self verify 正常）；跨机校验请用 CLI `fleet.py verify --node X`（实测 50 OK / 2 MISMATCH / 0 MISSING）。
- [ ] LM 账号互通登录（需创造者本人操作，不代存凭据）。

## 收尾订正（2026-12-16T09:30Z，append-only）

上文"待办/边界"中三项已随本日工作闭合，状态更新如下（原文保留不删）：

- **[x] 冷备全量完成**：u04→NAS 551G 全量冷备**已完成**——链路由 tailnet(0.4MB/s)
  切到 LAN(110MB/s) 后，27/27 模型 `BACKUP_OK`、按大小校验 MISMATCH=0
  （源 560422MB / NAS 560425MB，差为 AppleDouble 已清理）。NAS 冷备目录
  `/mnt/@usb/sdb/model-fleet-cold` 现 565G / 36 模型（27 本轮 + 9 历史批次）。
  详见 `ssot/backup-status.md` 订正段、`NETWORK-PLAN.md`。
- **[x] 全集群 app 统一 0.4.31+1**：mac-01/03 的 GUI app 已由 0.4.29+2 升级到官方
  0.4.31+1（codesign VALID）；5/5 节点 app 0.4.31+1、CLI f2451dc、llmster 0.1.4+1。
- **[x] 语音/重排按"API/加载证据"签收**（创造者决策，不强制 GUI 试听）：reranker
  `lms load` 6.49s 真实加载成功（IDLE/2.29GB/ctx8192）；TTS 模型完整且在 `/v1/models`
  可见，0.4.31 实测无标准 TTS REST 端点⇒实际发声仅 GUI，留创造者本人。详见
  `RECONCILIATION-unit-mac-02-20261216.md` 语音/重排复核段。
- **[x] SSH 别名批量解析错误根治**：`inventory_gen.py` 修复 OpenSSH "Host 块内 Match
  条件泄漏到所有别名" bug（所有别名曾统一解析到 100.64.110.118），改逐别名
  `Match host <name>` + `nc:22` 探测 LAN 优先/tailnet 回退。112 别名 `ssh -G` 全验证通过，
  本机 `ssh unit-nas-01` 实测 LAN 登录 OK。修复已推送远端 `88acaf2`；各机因有他轨
  未提交改动（`ssh_config.fleet` 本地 modified）暂未覆盖，待各机常规 git 同步时采用。
- **[x] u01 lms server 掉线恢复**：健康巡检发现 u01 API 1234 掉线（000），`lms server
  start` 后恢复 200，`fleet.py health` 实测 **5/5 健康**。

**仍需创造者本人（GUI/凭据，非 SSH 可代做）**：unit-mac-02 GUI 启动 LM Studio 与控制面
LaunchAgent 自启、各机 LM 账号登录、TTS 实际发声试听。

## 冷备同步服务化（2026-12-17，append-only）

上文"冷备用受控定时脚本过渡"（SPEC §1.4）已升级为**标准化定时服务**：
- `u02-nas-cold-sync.sh`：u02 温备主库 → NAS 外置盘，MBP 编排 tar 流（三机无互信），LAN 优先、源只读、幂等、按大小校验、AppleDouble 清理。
- `cold-sync-cron.sh` + `ai.modelfleet.coldsync.plist`：LaunchAgent 每晚 **03:00** 自动跑 `--all --apply` 补增量（RunAtLoad=false，不加载即跑）；结果 append-only 到 `evidence/model-fleet/cold-sync-cron-*.log`，失败写 `alerts.log`。
- `fleet.py health` 含冷备完成度指标（SSOT应备 vs NAS实有，不足 INCOMPLETE 告警）。
- 已 `launchctl bootstrap` 加载：`launchctl list | grep modelfleet` 见 `ai.modelfleet.coldsync`。
- 手动补跑：`bash tools/model_fleet/u02-nas-cold-sync.sh --all --apply`；权威校验：`--verify`（当前 53 模型 bad=0）。
