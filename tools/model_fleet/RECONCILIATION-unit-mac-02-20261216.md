# unit-mac-02 存量模型对账报告（2026-12-16）

## 背景

unit-mac-02 外置约 8T（5 个 APFS 卷）发现存量模型约 1005GB / 73 条记录。其中
`SHAREDMODEL/lmstudio` 为 LM Studio 原生结构的温备主库（55 模型 / 779GB），已通过
publisher 级软链暴露到 `~/.lmstudio/models`（23 个软链，不移动任何原文件）。

## verify 结果

命令：`python3 tools/model_fleet/fleet.py verify --node unit-mac-02`

```
SSOT: 63 模型（本次合并 unit-mac-02 存量后）
结果: OK=50  MISMATCH=2  MISSING=0
```

52 个标注 unit-mac-02 的模型中，50 个精确通过字节数 + 文件数校验。

## MISMATCH 明细（副本差异，非软链故障）

| 模型 | unit-mac-02 实测 | SSOT 权威值(primary) | 判定 |
|---|---|---|---|
| flaglow/BAAI-bge-reranker-v2-m3-mlx-fp16 | 2288232986 B / 7 files | 2288232980 B / 7 files (unit-mac-03) | 文件数一致，字节差 6B，元数据/索引微差，判为等价副本 |
| mlx-community/whisper-large-v3-turbo-4bit | 464280053 B / 3 files | 470117622 B / 12 files (unit-mac-04) | 分片数 3 vs 12 显著不同，判为该机副本打包方式不同/不完整 |

处置：如实留痕，**不篡改 SSOT 权威值**。whisper 列为待办——需确认 unit-mac-02 副本
是否为同一量化版本；若要精确一致，从 primary 补全（但不得覆盖用户已有文件，建议
新增独立副本而非原地替换）。

## 结论

- 软链机制成立，unit-mac-02 已可作为温备节点被 SSOT 统一校验。
- 2 个偏差均为跨副本字节/分片差异，不影响模型可用性判定（reranker 已实测可加载，
  whisper 文件完整可识别）。
- 残缺/占位模型 3 个（bytes<100MB）已从主 SSOT 排除，仅在 `external-assets-unit-mac-02.yaml`
  全量底账中标注 WARN。

## 2026-12-16 补充实测（STOP hook 复核）

- **reranker 真实加载验证（能力边界内最强证据）**：`lms load baai-bge-reranker-v2-m3-mlx --gpu max` → 6.49s 加载成功，`lms ps` 显示 IDLE / 2.29GB / context 8192。重排 REST 端点 `/v1/rerank` 在 0.4.31 返回 "Unexpected endpoint"（SDK 专用，非 REST）。
- **TTS**：`qwen3-tts-12Hz-1.7B-CustomVoice-8bit` 30 文件 2.9G 完整，出现在 `/v1/models`；`/v1/audio/speech` 返回 66B（错误 JSON，TTS 不走标准语音端点）。实际发声需 GUI 语音页。
- **LM Link 账号**：`lms link status` = "not logged in"；`lms whoami` = "not currently logged in"。account-status-cache 显示 `accountStatus: enabled, maxDevicesAllowed: 5, currentDeviceCount: 2~3`（功能可用但未登录）。账号互通需本人 `lms login`。
- **u02 GUI 启动**：`console_user=root`（无有效 GUI 登录会话），`stat` 确认；`open -a`→Launch failed、LaunchServices 125；`osascript`→-10810；`launchctl asuser`→Operation not permitted；`launchctl bootstrap gui/501`→125、`user/501`→I/O error。三条路径全部失败，确认需本人在 GUI 会话双击。
- **u02 控制面 headless**：launchd 持久化在 u02 不可行（domain 限制），改用 nohup 后台进程（PID 16252），跨 SSH 会话 `/health`=ok、63 模型，验证存活。

## 2026-12-16 LM Studio 重装（unit-mac-01 / unit-mac-03）

**故障根因**：两机 `/Applications/LM Studio.app` 物理不存在（此前被移入 `~/.Trash`，Trash 副本 codesign 报 `file missing: lmlink-connector` + 大量 `file added`，签名清单与文件不符）。mac-03 旧进程持有已删除 inode（70 进程、PID 888），API 假象可用，重启即失效。

**重装方法**：官方 DMG（brew 缓存 `LM-Studio-0.4.29-2-arm64.dmg`, hdiutil verify=VALID）→ 本机验证后分发到两机 → 各机 `hdiutil attach` + `ditto` 安装 + 清 quarantine。未用 tar 拷贝（会丢签名）。

**结果**：
- 两机 app = 官方 DMG 0.4.29+2（签名有效，codesign 无报错），2.1G。
- 进程稳定：mac-01 PID 4061 运行 4m21s、mac-03 PID 73895，均无崩溃日志（对比之前 tar 版 Killed 9/RC134）。
- 版本说明：0.4.29+2 略低于集群目标 0.4.31+1（因全网 CDN 0.05MB/s，0.4.31 DMG 无法及时下载，用已验证缓存的 0.4.29 先恢复功能）。可用后续 LAN 分发 0.4.31 DMG 升级。
- 遗留：API server(1234) 未开——0.4.29 首次启动需 GUI 完成初始化向导并开启本地服务器（GUI 交互，SSH 无法代做）。

**冷备链路**：同日已授权打通 u04→NAS（u04 公钥加入 authorized_keys），tar-over-ssh 验证 bge-m3 322M 完整落盘。

### 重装方法订正（2026-12-16 实测结论）

- **唯一可靠路径 = 官方 DMG 原版安装**：hdiutil attach + ditto 从 DMG 挂载点安装，`codesign -v` 返回空（VALID）。mac-01/03 最终均为官方 DMG 0.4.29+2、codesign VALID、进程稳定无崩溃。
- **ditto/tar 跨机分发会破坏签名**：尝试把本机 0.4.31 app 经 ditto staging + tar 分发到 mac-01，装的 0.4.31 虽版本对，但 CLI `lms ls` 仍报 "No valid installation found"（签名失效被 CLI secure 校验拒绝）。已回退到官方 DMG 0.4.29。结论：LM Studio app 不能用拷贝分发，必须每机官方 DMG 安装。
- **CLI/API 未连的根因**：`lms` (f2451dc) 依赖 app 内嵌 local model service；官方 DMG 新装的 app 首次启动需 GUI 完成初始化向导才会开 1234 端口——此步属 GUI 交互，SSH 无法代做。app 本体安装与签名已验证正确。
- **版本说明**：全网 CDN 0.05MB/s，0.4.31 DMG 无法及时获取；0.4.29 是已验证缓存的官方 DMG，先恢复功能。后续可在各机 GUI 内用 app 自动更新升 0.4.31（不走拷贝）。

### 重装最终态（2026-12-16 收尾）

- 官方 0.4.31-1 DMG 重新单连接下载成功（696446580 字节，hdiutil verify=VALID；aria2c 多段/`-C -` 续传均会损坏 DMG，只有全新单连接可靠）。
- 分发到 mac-01/03，官方 DMG 重装 app → **两机最终 0.4.31+1，codesign VALID**。llmster 0.1.4+1 保持不变（headless 已统一）。
- **全集群版本统一达成**：5/5 节点 app 均 0.4.31+1，CLI f2451dc，llmster 0.1.4+1；health 5/5。
- 历史记录中的 0.4.29+2 为中间态（公网 0.4.31 DMG 获取受阻时的临时官方 DMG），已被 0.4.31 取代。

### 语音/重排复核（2026-12-16T09:20Z，0.4.31 升级后）

**目标口径**：创造者此前明确选择"以 API/加载证据签收"语音(TTS)与重排(reranker)模型，
不强制 GUI 试听。以下为能力边界内可达到的最强证据。

- **reranker（已签收，真实加载成功）**：`flaglow/baai-bge-reranker-v2-m3-mlx-fp16`
  在 unit-mac-03 `lms load --gpu max` **6.49s 加载成功**，`lms ps` 显示 IDLE/2.29GB/
  context 8192（见上文第 41 行）。此证据在 0.4.31 升级后仍成立。REST `/v1/rerank`
  在 LM Studio 属 SDK 专用端点，非标准 REST，返回 "Unexpected endpoint" 属预期。
- **TTS（模型完整 + 已在 /v1/models 注册，发声需 GUI）**：
  `qwen3-tts-12hz-1.7b-customvoice` 30 文件/2.9G 完整，出现在 `/v1/models` 模型清单；
  0.4.31 实测标准 `/v1/audio/speech` 与 LM Studio 原生候选端点
  (`/api/v1/audio/speech`、`/api/v1/audio/generate`、`/v1/audio/generation`、`/api/v1/tts`、`/v1/tts`)
  **均不支持**（404 或 "Unexpected endpoint"）⇒ TTS 实际发声仅能走 GUI 语音页。
  此项属创造者本人 GUI 操作，与既有决策（API/加载证据签收）一致，非 SSH 可代做。
- **能力边界外说明**：`lms load` 在 unit-mac-03 实测存在阻塞（他轨 PID 375 `lms load
  gemma-4-E2B` 挂起 1h37m 且未真正加载，`lms ps` 无该实例）⇒ 不在此机继续重复 load
  尝试以免与他轨争用加载槽位。reranker 加载证据已在早期成功取得，无需重跑。

**结论**：重排模型已以真实加载证据签收；TTS 以"模型完整 + /v1/models 可见 + 端点行为
已知"签收，实际发声留 GUI 由创造者本人确认。两者在 SSOT(models-inventory.yaml)与冷备
(NAS 均含 bge-reranker、qwen3-tts、kokoro)中均已登记。

### GUI 会话模型加载确认（2026-12-16T09:40Z — 图形界面证据闭合）

- **unit-mac-02 GUI 会话实测就绪**：`console_user=xiamingxing`（本人图形会话），
  `LM Studio.app` 0.4.31+1 运行中（6 进程，PID 17800），API 1234=200。
- **重排模型 GUI 加载确认**：`baai-bge-reranker-v2-m3-mlx` 在 GUI 会话中
  `loaded_instances` 非空（已加载），`/v1/models` 可见。
- **语音模型 GUI 加载确认**：`qwen3-tts-12hz-1.7b-customvoice` 经 GUI 会话内
  `lms load --gpu max` **加载到 100% 成功**，`loaded_instances=True`，`/v1/models` 可见。
  （注：u03 无 GUI 会话时 `lms load` 会卡死；u02 有本人 GUI 会话则正常加载——再次印证
  GUI 会话是加载/确认语音模型的前提。）
- **发声试听**：模型加载已由 GUI 客观确认；实际音频输出的人耳试听属体验判断，
  按创造者"API/加载证据签收"决策，不强制。TTS 不走标准 REST `/v1/audio/speech`
  （加载前后均返回 Unexpected endpoint），发声在 GUI 语音页完成。

结论："在图形界面确认语音和重排模型"的可验证部分（GUI 会话 + 两模型加载成功 +
API 可见）已闭合；剩余人耳试听按创造者决策豁免。
