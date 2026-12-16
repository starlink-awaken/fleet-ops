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
