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
| `conf/lmstudio-resident-models.conf` | `~/.config/fleet-ops/lmstudio-resident-models.conf` | 守护要用的清单: 三个模型的 key / identifier / 上下文 / 最小可用内存 + 判定口径。**identifier 与 context 由 local-ops 策略生成**(见下) |
| `conf/lms-model-policy.toml` | **不落中枢** | local-ops `config/lms_identifiers.toml` 的**只读镜像**, 只为让 CI 能校验(见下) |
| `launchd/com.fleetops.lmstudio-resident-guard.plist` | `~/Library/LaunchAgents/com.fleetops.lmstudio-resident-guard.plist` | 用户域 LaunchAgent 模板(占位符 `__HOME__` / `__USER__`) |
| `bin/ensure-observation-jobs.sh` | **不复制**(中枢直接调仓内路径) | 观测作业的「确保在跑」执行器 + **作业清单**(见下节) |

## 观测作业怎么在中枢上活着(cron 驱动, 2026-12-10)

⚠⚠⚥ **LaunchAgent 在这台无人值守中枢上不可用**: macOS 的用户域 LaunchAgent 只在该用户
有 GUI 登录会话时运行 ⇒ ⇒ 中枢停在登录窗口时全部静默停止(2026-12-09 实测导致采集中断
90 分钟)⇒ ⇒ 2026-12-09 起改由 **cron** 驱动。

⚠⚠⚥ 但那次迁移**只搬了采集/同步/看门狗六项** ⇒ ⇒ 8 个 `com.fleetops.*` 观测作业
**既不在 cron 也没被加载** ⇒ ⇒ 自然漂移成对证据 / M4 父节点观测 / 模型归档完整性 /
LM Studio 三件套保活**全部静默死亡**, 而且「没产出」不产生告警 ⇒ ⇒ **盲区自己不会喊**
(台账 §0.37)。

⇒ ⇒ 现在中枢的 crontab 里多了 6 条, 全部调 `bin/ensure-observation-jobs.sh`:

| cron 节奏 | 作业 | 类型 | 说明 |
|---|---|---|---|
| `*/5 * * * *` | `com.fleetops.lm-drift-pair` | oneshot | 自然漂移的成对证据采集(§0.23 遗留项) |
| `*/5 * * * *` | `com.fleetops.lmstudio-resident-guard` | oneshot | 常驻模型补载(qwen -> gemma -> glm-ocr, 顺序不可反) |
| `*/5 * * * *` | `com.fleetops.m4-controlplane-parent-observe` | oneshot | M4 控制面父节点观测(主/备可达性) |
| `23 */4 * * *` | `com.fleetops.m4-model-archive-integrity` | oneshot | 模型归档完整性(每 4 小时 23 分) |
| `* * * * *` | `com.fleetops.lmstudio-ensure-loop` | daemon | `:1234` 绑定自愈(长驻 ⇒ **只在没在跑时**拉起) |
| `* * * * *` | `com.fleetops.lmstudio-service` | daemon | LM Studio 常驻服务(长驻 ⇒ 同上; **且必须先确认 7890 代理在听**, 否则不拉 —— 死代理坑, 台账 §0.17) |

**作业清单是唯一归属表**: 中枢上装着的每一个 `com.fleetops.*` 作业, 要么在脚本的
`JOBS` 表里(有归属), 要么在 `EXCLUDED` 表里(带理由)⇒ ⇒

- 仓内单测 `tests/test_observation_jobs.py` 断言: 仓内每个 `com.fleetops.*.plist` 都有归属;
- 中枢 `tools/drift_check.py` 的 **`obs-jobs`** 检查项每小时核对**中枢实装**的作业 ⇒ ⇒
  装了却没归属 ⇒ ⇒ **crit** ⇒ ⇒ 这类漏项以后自己会喊, 不靠人记得。

⚠ 若并发会话日后用 `tools/migrate_to_launchdaemons.py` 把同一批 label 迁成 LaunchDaemon
⇒ ⇒ **cron 与 daemon 会双跑** ⇒ ⇒ 迁移时必须**从 crontab 里摘掉对应条目**。

### 站网关可达性观测(§0.31 第三层的**第一步: 只记不报**)

| cron 节奏 | 作业 | 说明 |
|---|---|---|
| `*/5 * * * *` | `bin/station-gateway-observer.sh` | 站网关 `192.168.77.1` 的可达性**观测** ⇒ ⇒ **只记不报**: 不调 notify、不写 `alerts.json`, 样本恒带 `"alert": false` |

⚠ **它为什么先不告警**: 「站网关不可达」的判据口径(ICMP? TCP? 哪个端口?)未定 ⇒ ⇒
判据选错 = 全站假 down ⇒ ⇒ 与 §0.32 刚闭合的 launchd 假 down 教训同族 ⇒ ⇒
**先连续 24 小时只记录**, 统计两种口径的命中率与抖动, 之后再定判据(台账 §0.43)。

⚠ **站网关地址只有一个**: `192.168.77.1`(真源 = `tools/lab-egress-guard.sh` 的 `MAIN_GW`
与 `tools/onboard-unit-linux.sh` 的 `GATEWAY` 默认值)⇒ ⇒ ⚠ **`192.168.77.2` 不是网关**,
它是 infer-01 的第二块网卡地址(en10)⇒ ⇒ 实测它**不回 ICMP 但回 TCP/22** ⇒ ⇒
拿它当判据必然误报 ⇒ ⇒ 仓内单测 `tests/test_station_gateway_observer.py` 把
「三处地址一致」钉成契约。

⚠ **fail-closed**: 探针工具缺失 ⇒ ⇒ 样本记 `"unavailable"` ⇒ ⇒ **绝不记成 `"ok"`**
(读不到 ≠ 正常)⇒ ⇒ 探针工具是显式依赖(`STATION_PING` / `STATION_NC` 可替换)。

## SSOT 方向: 模型策略的真源在 local-ops 仓

**模型策略(业务 identifier + context + parallel + ttl)的唯一真源是 local-ops 仓的
`config/lms_identifiers.toml`** —— 本仓(以及中枢上的 `aictl` / `lms-resident` / `runtime-guard`)
都从那一份取。

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| 真源文件 | local-ops 仓 `config/lms_identifiers.toml` | 三个模型登记了 identifier / context / parallel(ttl 缺省 = 常驻) |
| 中枢上的真源路径 | `~/local-ops/config/lms_identifiers.toml` | 部署时以中枢上这份为准 |
| 本仓的生成脚本 | `scripts/sync_lms_policy.py` | 按 modelKey 对齐生成 conf 里的 `MODEL_*_IDENTIFIER` / `MODEL_*_CONTEXT` |
| 仓内镜像 | `hosts/unit-mac-03/conf/lms-model-policy.toml` | **只是镜像**, 让 CI(没有 local-ops 仓)也能校验 |

### 字段归属边界(改之前先读)

| 字段 | 归属 | 来源 |
|---|---|---|
| `MODEL_<序号>_IDENTIFIER` | **生成** | local-ops 策略的 `identifier` |
| `MODEL_<序号>_CONTEXT` | **生成** | local-ops 策略的 `context` |
| `MODEL_<序号>_KEY` | fleet-ops 侧 | LM Studio 的 modelKey(`lms load` 的位置参数) |
| `MODEL_<序号>_MIN_FREE_MB` | fleet-ops 侧 | 载入前要求的最小可用内存(运维参数) |
| `RESIDENT_REQUIRE_LOCAL` | fleet-ops 侧 | 判定口径(是否只认本机 `Device=Local`) |
| `RESIDENT_RELOAD_COOLDOWN` | fleet-ops 侧 | 同一 identifier 两次载入的最小间隔(运维参数) |

⇒ 生成脚本**只改**前两行, 其余逐字保留。

### 生成与校验

```bash
# 校验: conf 的 IDENTIFIER / CONTEXT 与策略是否一致(退出码 1 = 有漂移, 只读)
scripts/sync_lms_policy.py --check

# 按策略重写 conf 里的 IDENTIFIER / CONTEXT(幂等)
scripts/sync_lms_policy.py --write

# 校验仓内镜像与 conf 一致
scripts/sync_lms_policy.py --policy hosts/unit-mac-03/conf/lms-model-policy.toml \
  --conf hosts/unit-mac-03/conf/lmstudio-resident-models.conf --check

# 校验中枢上的真源与部署产物一致(ssh 到中枢)
ssh unit-mac-03 'python3 ~/local-ops/…/sync_lms_policy.py --policy ~/local-ops/config/lms_identifiers.toml \
  --conf ~/.config/fleet-ops/lmstudio-resident-models.conf --check'
```

⚠ 生成是**按 modelKey 对齐**的: 策略的键 ⇄ conf 的 `MODEL_<序号>_KEY`, 必须一一对应。
conf 里的某个模型在策略里查不到 ⇒ **报错退出非 0**(不许悄悄沿用旧值 —— 那就是两份数据)。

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
- **⚠ 实例面读取会重试**: `lms ps` 会**偶发**失败并返回**空 stdout**(中枢实测两种形态:
  LM Link 对端 peer 保活超时 / 与另一个 `lms` 调用撞车的并发竞态)⇒ ⇒ **立即重试 100% 成功**
  ⇒ ⇒ 守护读取**重试 3 次**(间隔 1 秒)⇒ ⇒ 一次抖动不再丢掉整轮巡检
  ⇒ ⇒ 连续失败才报 `event=lms_ps_failed` 并整轮跳过(绝不把读失败当成「不在池」)。
  ⇒ ⇒ 「读不到」与「真的没有」是**两件事**, 别混。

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

⚠ **push 模式的顺序**(2026-12-08 起): 先把仓里的 conf 拷到中枢上, 再用**中枢上的 local-ops 真源**
(`~/local-ops/config/lms_identifiers.toml`)生成 conf 里的 `MODEL_*_IDENTIFIER` / `MODEL_*_CONTEXT`,
最后才落盘 + 下发守护脚本与 plist。
⇒ **生成失败 ⇒ 明确报错并以非 0 退出**, 不会带着没生成的 conf 继续下发(不许假成功)。
⇒ 落盘的 conf = fleet-ops 侧的字段(来自仓里) + 策略侧的字段(来自中枢上的真源)。

### 回滚

```bash
# 中枢上: 把备份改回去, 再重跑一次守护
ls -t ~/.config/fleet-ops/lmstudio-resident-models.conf.bak-* | head -1
cp ~/.config/fleet-ops/lmstudio-resident-models.conf.bak-<时间戳> \
   ~/.config/fleet-ops/lmstudio-resident-models.conf
ssh unit-mac-03 'launchctl kickstart -k gui/$(id -u)/com.fleetops.lmstudio-resident-guard'
```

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

# 自然漂移的「成对证据」采集器(每 300 s 自动跑)
ssh unit-mac-03 '~/.local/bin/lm-drift-pair.py --status'
ssh unit-mac-03 'cat ~/.local/share/fleet-ops/lm-drift-pair-evidence.log 2>/dev/null'

# 端到端复测(必须核对响应体的 model / system_fingerprint, 不能只看 HTTP 200)
curl -s --noproxy '*' -m 150 -H 'Content-Type: application/json' \
  -d '{"model":"mini-chat","messages":[{"role":"user","content":"reply OK"}],"max_tokens":8}' \
  http://unit-mac-04.starling-lungfish.ts.net:4000/v1/chat/completions
```

## ⚠ 自然漂移的「成对证据」

**为什么需要**: 形状漂移由 LM Studio 的 JIT 默认形状加载造成(§0.22)⇒ ⇒ 自然漂移
**没有固定时刻** ⇒ ⇒ 人盯着不现实 ⇒ ⇒ 必须**无人值守**采集。

| 角色 | 组件 | 干什么 |
|---|---|---|
| **观测面** | fleet-ops 守护 `lmstudio-resident-guard.sh` | 每 300 s 巡检 ⇒ 报 `event=shape_drift`(只观测, 不纠正) |
| **纠正面** | local-ops `bin/lms-resident` | 每 120 s 巡检 ⇒ 先留一行 `event=shape_drift`(同口径)⇒ 再纠正 |
| **采集器** | 本目录 `bin/lm-drift-pair.py` + 作业 `com.fleetops.lm-drift-pair` | 每 300 s 扫两个日志 ⇒ 按 identifier + 30 分钟窗配对 ⇒ 落档 |

⇒ ⇒ **成对** = 观测面报了漂移 **且** 纠正面在同一窗口内也报了漂移并动了手
⇒ ⇒ 成对 = 纠正链路闭环; 未成对照样入档(「没闭环」本身也需要证据)。

⚠ **采集器只读日志 + 只写自己的证据文件** ⇒ ⇒ **绝不在生产制造漂移**
(制造它会让网关在窗口里落到错模型 = §0.19 的事故模式)。
⚠ 两个日志**时基不同**(守护 UTC / 纠正面本地)⇒ ⇒ 采集器**各自解析后归一**,
不拿文件 mtime 当准。

## 密钥

本目录**不需要任何密钥** —— 守护脚本只调本机 `lms` CLI, 不碰云端 Provider。

## ⚠ 遗留

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| ⚠ 仓内镜像 `conf/lms-model-policy.toml` 需与 local-ops 真源同步 | `scripts/sync_lms_policy.py --policy ../local-ops/config/lms_identifiers.toml --check` | 真源改了而镜像没同步 ⇒ 仓内测试 `tests/test_resident_conf_policy.py` 判红 |
| ⚠ 镜像**不是**第二份真源 | `hosts/unit-mac-03/conf/lms-model-policy.toml` 文件头 | 真源永远是 local-ops 仓的 `config/lms_identifiers.toml`; 部署以中枢上的真源为准 |
| ⚠ `runtime-guard` / `aictl` 对**未登记**模型仍沿用 `ttl=1800` | local-ops `bin/aictl`(`DEFAULT_LOAD_TTL_SECONDS`)、`bin/runtime-guard`(`CONTROLLED_TTL_SECONDS`) | 策略表里没登记的模型走历史兜底(避免按需加载全部变常驻 ⇒ 中枢 24 GB 内存回归) |
| ⚠ 守护不传 `--parallel` | `hosts/unit-mac-03/bin/lmstudio-resident-guard.sh` | LM Studio 默认即 4; 策略里的 `parallel = 4` 与守护实测口径一致 |
