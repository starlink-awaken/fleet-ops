# unit-mac-03 的 LM Studio 常驻守护 -- 仓库副本

中枢(unit-mac-03, tailnet 100.93.88.38 / LAN 192.168.77.203)是车队的中枢推理节点。
LM Studio 以 `--run-as-service` 跑在本机, HTTP API 在 `127.0.0.1:1234`;
unit-mac-04 的 LiteLLM 网关有三条路由直指这里:

| 网关路由 | 网关请求的 model id | 上游 |
|---|---|---|
| `mini-chat` | `openai/google/gemma-4-e4b` | `http://100.93.88.38:1234/v1` |
| `ocr` | `openai/glm-ocr` | `http://100.93.88.38:1234/v1` |
| `vision-lite` | `openai/qwen/qwen3-vl-4b` | `http://100.93.88.38:1234/v1` |

本目录是"中枢要常驻哪些模型, 以及怎么保它们在位"的**仓库真源**, 中枢上那份是部署产物。

## 为什么要它(2026-12-08 实测根因)

中枢 `~/.lmstudio/settings.json` 里 `developer.jitModelTTL = {"enabled": true, "ttlSeconds": 1800}`
=> JIT 载入的模型**空闲 30 分钟就被自动卸载**。
实测 `lms ps` 里只剩 `glm-ocr` 一个模型时, 网关请求 `google/gemma-4-e4b` / `qwen/qwen3-vl-4b`,
LM Studio **不报 400**, 而是**静默回落到当时唯一在池的 `glm-ocr`**
=> 复测拿到 `http=200` 但 `system_fingerprint=glm-ocr` => **路由名对, 模型错**。

⚠ 复测口径: 真正的未知 model id 会报 400 `model_not_found`;
只有"已知但当前未加载"的 id 才会静默回落 => **复测必须核对响应体里的 `model` / `system_fingerprint`, 光看 HTTP 200 会漏判**。

## 这份副本包含什么

| 仓库路径 | 落到中枢上 | 作用 |
|---|---|---|
| `bin/lmstudio-resident-guard.sh` | `~/.local/bin/lmstudio-resident-guard.sh` | 常驻守护: 巡检三个目标 identifier, 缺了按 qwen -> gemma -> glm-ocr 补载 |
| `conf/lmstudio-resident-models.conf` | `~/.config/fleet-ops/lmstudio-resident-models.conf` | **单一数据源**: 三个模型的 key / identifier / 上下文 / 最小可用内存 + 判定口径 |
| `launchd/com.fleetops.lmstudio-resident-guard.plist` | `~/Library/LaunchAgents/com.fleetops.lmstudio-resident-guard.plist` | 用户域 LaunchAgent 模板(占位符 `__HOME__` / `__USER__`) |

## 守护脚本的行为契约

- **触发**: launchd 每 `StartInterval=300` 秒跑一轮; 脚本正常结束返回 0, 失败(非 0)才由
  `KeepAlive{SuccessfulExit=false}` 按 `ThrottleInterval=60` 重拉 => 不会刷屏循环。
- **检查什么**: 只读 `lms ps`, 按 **identifier 精确匹配**三个目标 id(不按 modelKey 模糊匹配:
  中枢是 LM Link 的一个 peer, 输出里会出现对端 y7000p 的模型)。
- **怎么补载**: 缺失的按 `qwen/qwen3-vl-4b` -> `google/gemma-4-e4b` -> `glm-ocr` 的**固定顺序**逐个
  `lms load <key> --identifier <id> -c <ctx> -y`; 已在位的不重复载入(幂等)。
- **内存保护**: 载入前按 `vm_stat` 口径算可用内存(free + inactive + speculative + purgeable + freeable),
  低于 SSOT 里该模型的 `MIN_FREE_MB` 就**跳过本轮**并记录, 不硬塞。
- **互斥**: `mkdir` 原子锁(`~/.local/share/fleet-ops/lmstudio-resident-guard.lock`),
  锁里的 pid 不在了才判定为残留锁并清掉重试一次 => 并发实例不会重复载入。
- **冷却**: 同一个 identifier 两次载入之间至少隔 `RESIDENT_RELOAD_COOLDOWN`(默认 1800)秒,
  防止"载入后仍被判成 peer-only"时反复硬塞。

## 三条硬约束(改脚本前先读)

1. **载入顺序不可反**: 必须先载 MLX 的 qwen, 再 gemma, 最后 glm-ocr。
   反序触发 Metal 显存不足(错误码 00000008, 即 kIOGPUCommandBufferCallbackErrorOutOfMemory),
   曾致 LM Studio 进程崩溃。
2. **禁止任何批量卸载**: lms 的批量卸载形态会连带卸载 LM Link 对端 y7000p 的模型
   (实测输出 `Unloading "google/gemma-4-12b-qat" on xia-y7000p`)
   => 守护脚本里**一个卸载动作都没有**, 只做 load。
3. **上下文长度固定**: qwen `-c 32768`, gemma `-c 65536`(默认 131072 会打爆 Metal), glm-ocr `-c 32768`。
   取值在 SSOT 文件里, 不散落在脚本里。

## 同步

```bash
# 查漂移(只读, 退出码 1 = 有漂移)
scripts/sync_unit_mac03.sh --check

# 同步文件 + 装/刷 launchd 作业
scripts/sync_unit_mac03.sh
```

同步是"先备份再覆盖": 中枢上原文件会被复制成 `<原名>.bak-<时间戳>`。

⚠ 本同步脚本**不需要 sudo** —— 落点是用户域 LaunchAgent(`~/Library/LaunchAgents`),
`launchctl bootstrap gui/$(id -u)` 在用户自己的 GUI 域里操作即可。
⇒ 与 unit-mac-04 的系统域作业不同(那边要 `/Library/LaunchAgents` + sudo)。
若 bootstrap 在 SSH 会话里失败(中枢没有登录中的 GUI 会话), 脚本会明确报出
**需要人工在机器上执行的那一条命令**, 并以非 0 退出, 不假装成功。

## 验证

```bash
# 作业在位
ssh unit-mac-03 'launchctl print gui/$(id -u)/com.fleetops.lmstudio-resident-guard | head -20'

# 三个 identifier 在位(必须逐字看 identifier, 不能只看数量)
ssh unit-mac-03 'lms ps'

# 守护日志
ssh unit-mac-03 'tail -20 ~/.local/share/fleet-ops/lmstudio-resident-guard.log'

# 端到端复测(必须核对响应体的 model / system_fingerprint, 不能只看 HTTP 200)
curl -s --noproxy '*' -m 150 -H 'Content-Type: application/json' \
  -d '{"model":"mini-chat","messages":[{"role":"user","content":"reply OK"}],"max_tokens":8}' \
  http://unit-mac-04.starling-lungfish.ts.net:4000/v1/chat/completions
```

## 密钥

本目录**不需要任何密钥** —— 守护脚本只调本机 `lms` CLI, 不碰云端 Provider。
