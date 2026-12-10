# unit-mac-04 的 oMLX 集群 —— 仓库副本

这台机的 oMLX 模型、配置、CLI 全在**外接卷** `/Volumes/Model` 上，卷不在 git 里。
本目录是这些文件的**仓库真源**，卷上那份是部署产物。

## 这份副本包含什么

| 仓库路径 | 落到卷上 | 作用 |
|---|---|---|
| `bin/omlx` | `/Volumes/Model/omlx/bin/omlx` | CLI 主程序(serve/stop/gw/cluster/link/doctor…) |
| `bin/omlx-python-shim.sh` | 同上 | Python 入口 = oMLX.app 自带解释器 + `HF_HUB_CACHE` 等环境 |
| `bin/omlx-autostart` | 同上 | **:9000 按需自启代理** —— 网关指过来，没起的后端自动拉起 |
| `bin/omlx_loadplan.py` | 同上 | **加载预算守卫**(纯函数 + CLI)—— 代理与常驻守护共用的同一把尺子 |
| `bin/omlx-embed-server` | 同上 | mlx_embeddings 的 OpenAI 兼容 `/v1/embeddings` |
| `bin/omlx-guard` | 同上 | 外接盘挂载守卫(盘不在就安静退出，避免 launchd 刷崩溃日志) |
| `conf/models.json` | `/Volumes/Model/omlx/conf/models.json` | **单一数据源**：23 个模型槽位 + 端口 + 集群拓扑 |
| `gateway/litellm-config.template.yaml` | 渲染成 `/Volumes/Model/omlx/gateway/litellm-config.yaml` | 网关路由表(**模板**，云端 key 是占位符) |
| `launchd/run-*.sh` | `~/.local/share/omlx/run-*.sh` | 三个作业的**真实启动脚本**(由 sshd 以 forced command 调起) |
| `launchd-daemon/com.omlx.*.plist` | `/Library/LaunchDaemons/` | 三个**系统域**常驻作业(:9000 代理 / :4000 网关 / 常驻模型守护) |

## 端口分工（两层，别混）

```
客户端 ──:4000(tailnet)──► LiteLLM 网关 ──:9000(loopback)──► 按需自启代理 ──► 模型后端
                                                                   │
                                                                   └─► 8081-8089 / 8181-8194
                                                                       (23 个槽位, 由 models.json 定义)
```

- **:4000** = 集群唯一对外端点，客户端只认 `model_name`（`coder` / `reasoner` / `vision` / …）。
- **:9000** = 按需自启代理。路由 `http://127.0.0.1:9000/<key>/v1`；对应后端没起时自动
  `omlx serve <key>` 并等加载好（首请求要等几十秒，之后直连一样快）。
  ⚠ **但 `GET /<key>/v1/models` 是例外**（2026-12-06 收敛，见下）—— 探活不许加载权重。
- **8081-8089 / 8181-8194** = 23 个模型槽位的实际监听端口，一个槽位一个模型。
  `conf/models.json` 的 `models.<key>.port` 是唯一事实源。

## ⚠⚠⚥ 探活不许加载权重（2026-12-06，F28）

`GET /<key>/v1/models` 是**列目录**，不是推理 —— 但代理此前对**任何** `/:key/v1/*`
都调 `ensure()` ⇒ 后端没起就真 `omlx serve` ⇒ **一次探活 = 一次 24–35 GB 权重加载**。

实测：2026-12-06 12:44:44–46 有一次目录扫描在 **3 秒内 touch 了全部 10 个**本地槽位
⇒ 守卫放行了 68 GB 权重 ⇒ swap 94%（F21 条目里 09:05 那次是同一形态）。

现在：**目录式查询先于 `ensure()` 分流** —— 不加载、**也不写空闲水位线**
（否则探活会把模型永久钉在常驻，900 s 空闲回收永远等不到它）。

- 后端已在跑 ⇒ 转发真实清单；没跑 ⇒ 按 `models.json` 合成一份。
- 合成形状**照 Ollama 的 `/v1/models`**（车队内先例：unit-mac-03 的 `:11434` 返回已安装
  模型目录而**不加载**它们）⇒ litellm 对 `mini-9b`/`embed-bge` 早就在吃这个契约。
- 回归：`tests/test_omlx_catalog.py`（11 条，真行为测试 —— 把代理真的加载成模块、驱动真实 handler）。

⇒ **加载决策只剩一道闸**，目录查询永远过不了它 ⇒ 谁扫目录都无害。


**不要 23 个槽位全常驻** —— 128 GB 内存装不下（`coding` 24 GB、`coding-fast` 35 GB、
其余每个 8-10 GB）。按需拉起才是这套设计的用意。

## 三个常驻作业：为什么是系统域 LaunchDaemon（2026-12-06 改）

`launchd-daemon/com.omlx.{autostart,gateway,resident}.plist` 装成
**`/Library/LaunchDaemons/` 下的系统域作业**，不是 `~/Library/LaunchAgents/`：

- 图形域 `gui/<uid>` **只在有图形登录会话时存在**。2026-12-06 实测该机重启后只有 SSH
  会话（`/dev/console` 属主是 root），`launchctl bootstrap gui/501` 直接报
  `Domain does not support specified action` ⇒ 图形域作业**永远起不来** ⇒
  整个服务栈在无人登录桌面时是**暗的**。这与 Tailscale 当初「App Store 版依赖图形登录」
  是同一种病（参见单位站计划 §0.2）。
- 作业用 `UserName` 指向登录用户：真实进程经 **localhost ssh** 拉起（launchd 直生的进程
  读不了外接卷内容 —— macOS TCC「可移除卷」限制），要用该用户 `~/.ssh` 里的
  forced-command 私钥。

### ⚠ 日志目录的属主必须等于作业的 UserName

`launchd` 在**降权到 `UserName` 之后**才打开 `StandardOutPath` / `StandardErrorPath`。
目录若是 `root:wheel 0755`，登录用户在 other 位只有 `r-x` ⇒ `open()` EACCES ⇒
launchd 报 **`last exit code = 78: EX_CONFIG`** + `job state = spawn failed`，
而且**日志文件一个都不会被创建**（目录空 = 铁证）。

`sync_omlx_volume.sh` 负责这件事（`install -d -o <用户> -g <组> /var/log/omlx`），
`--check` 会验它（`BADLOG`）。**别手工 `mkdir` 这个目录** —— 那正是 2026-12-06
三个作业全灭的原因。

### ⚠ 装完要验「在跑」，不是验「已加载」

`launchctl print` 只说明作业注册了。判据是 `launchctl list` 的**第一列 PID 非空**
（第二列是上次退出码）。`sync_omlx_volume.sh` 装完当场打印 PID，`--check` 会把
「已加载但没在跑」判成 `DARK` 漂移。

## 内存：两道闸门

1. **机侧硬上限** —— `~/.omlx/settings.json` 的 `memory_guard_custom_ceiling_gb = 80`
   （tier=`custom`）。它只能**兜底驱逐**，拦不住「同一时刻开 8 个」。
   ⚠⚠ **2026-12-10 实测订正**：线上实值曾是 **0.0 + tier=balanced** ⇒ ⇒
   2026-12-06 09:14 设过 80，**09:16 被 app 重启重写回默认** ⇒ ⇒ 四天没人知道
   ⇒ ⇒ 这道闸门当时是**关着的** ⇒ ⇒ 现在由采集面的 `omlx_machine_ceiling_gb` 盯着
   （期望值在 `config/thresholds.toml` 的 `[omlx_machine_ceiling_gb].expect`）。
2. **加载预算守卫** —— `bin/omlx_loadplan.py`：**加载之前**先算账
   （已在内存的权重 + 要加的这一个 ≤ **42 GB**），超了就拒绝（503）。
   两条加载路径共用这一把尺子：`:9000` 按需代理与 `launchd/run-resident.sh` 常驻守护。

### ⚠⚠ 两道闸门现在用**同一把尺子**（2026-12-10 重标定，台账 §0.58 / W7-F21）

原来的 72 GB 是**声明权重**口径，而机侧那个 80 GB 是**整机总占用**口径 ⇒ ⇒ **量纲对不上**。
实测占用比（2026-12-10 17:3x，unit-mac-04 实机）：

| 量 | 实测 |
|---|---|
| 在役槽位 | coding（声明 24 GB）+ reasoning（声明 8 GB）= **32 GB 声明权重** |
| 同机 `phys_footprint` | 24 + 30 + 0.27 + 0.015 = **54.3 GB** |
| **占用比** | **1.70** |

⚠⚠ **不能用 RSS 换算**：RSS 只有 12.0 GB ⇒ ⇒ Metal buffer 在 wired 里 ⇒ ⇒ 会低估 4.5 倍。

⇒ ⇒ 加载预算现在由「机侧上限 − 余量」÷ 实测比值换算而来：
`(80 − 8) / 1.70 = 42 GB` ⇒ ⇒ 42 × 1.70 = 71.4 GB ≤ 80 GB ⇒ ⇒ 两道闸门**终于对得上**。
（旧值 72 ⇒ ⇒ 预测 122 GB ⇒ ⇒ 顶穿 128 GB 机器的兜底线 ⇒ ⇒ 这就是必须收窄的理由。）

这直接对应 2026-12-04/05 那七次内核 panic（`watchdog timeout` + `100% of segments limit`）。

## 2026-12-05 修过的两处致命失效

修好的版本已经存进本目录，直接同步下去就行：

1. **`bin/omlx` 的 shebang** 原本是 `#!/opt/homebrew/bin/python3` —— unit-mac-04 上
   没有 homebrew 的 python3（`/opt/homebrew/bin/python3` 不存在）⇒ 任何 `omlx` 命令都
   `Exec format error`。改成 `#!/Applications/oMLX.app/Contents/MacOS/omlx-cluster-python`。
2. **`build_cmd()` 的 mlx_lm 分支**原本用裸命令 `["mlx_lm.server", ...]` ——
   `mlx_lm` 没有 console_scripts（entry_points.txt 是空的），裸命令找不到 ⇒ 后端起不来。
   改成 `[py, "-m", "mlx_lm.server", ...]`。
3. **顺带暴露的第二层问题**：修完上面两条，`mlx_lm.server` 能起能监听，但每次
   `/v1/models` 抛 `CacheNotFound` —— `$HF_HUB_CACHE` 没设，真实缓存在卷上
   `/Volumes/Model/hf-cache/hub`（124 G）。为此新增 `bin/omlx-python-shim.sh`，
   把 `HF_HUB_CACHE` / `HF_HUB_DISABLE_TELEMETRY` / `TOKENIZERS_PARALLELISM` 补齐。

## ⚠⚠⚥ 授权面收口与 `/health` 治理(2026-12-06 19:5x)

### 一、这台机器的 sshd **不强制 `from=`**(实测,两台机同款)

用「每个案例一把一次性钥匙」的矩阵测(unit-mac-04 与 unit-mac-03 各测一遍;
一次性钥匙是为了避开 authorized_keys「首个匹配生效」把结论污染):

| 选项 | 实测结果 | 结论 |
|---|---|---|
| `command="echo ..."` | 执行的确实是强制命令, 客户端请求的命令没跑 | ✅ **生效** |
| `restrict` | `ssh -tt` 报 `PTY allocation request failed on channel 0` | ✅ **生效** |
| `from="203.0.113.1"`(故意写错) | **仍然放行** | ❌ **不生效** |

⇒ Apple 的 `OpenSSH_10.5p1` 上, `from=` 白名单是**装饰性的**。
⇒ **收口只能靠 `restrict` + `command="<守卫脚本>"`**, `from=` 只能当纵深防御。

⇒ 落地口径:
- **机器钥匙**(`fleet-ops-M6` = 中枢 unit-mac-03 那把, 原本无任何限制 ⇒ 持钥者可在节点上拿全 shell)
  ⇒ 收成 `restrict,command="<守卫>"`, 守卫只放行舰队**真实下发**的命令形状, 其余拒绝并记审计。
- **个人钥匙**(第 1 行 `xiamingxing725@gmail.com` = MBP 那把)⇒ 保留为**人的 break-glass 口**,
  不加限制(加了会切断你从别的设备进来的路)。⚠ 这一条是**明确保留的例外**, 不是漏做。

#### 守卫脚本与收口脚本(仓内真源)

| 文件 | 作用 |
|---|---|
| `hosts/unit-mac-04/ssh/collector-guard.sh` | 守卫真源。落地到 `~/.local/share/fleet-ops/collector-guard.sh`(0755) |
| `scripts/harden_unit_mac04_authorized_keys.sh` | 收口脚本: 下发守卫 → 改 authorized_keys → 备份 → 可回滚; `--check/--apply/--rollback` |

守卫放行 **11 条**形状(逐条核对过来源): `sh -s --` / `sh -s -- v6` / `sh -s -- egress` /
`sh -s -- v6 egress`(采集器探针协议, **stdin 原样透传**)、`printf ok`(巡检存活探针)、
`echo ok`(部署前置探活)、`/usr/libexec/sftp-server`(scp/sftp 子系统 —— 部署路径要靠它传文件)、
`tailscale serve status | head -3`、`tailscale status --json`、serve_e2e 的 curl、
以及 panic-guard 的三项只读统计。

⚠ **白名单少一条 = 面板把 04 报成 down**(2026-12-06 20:23 实测踩过: 漏了 `sh -s -- egress`
与 `echo ok` ⇒ 采集器 rc=126 ⇒ 立即回滚)。⇒ 所以:

- 白名单必须**从实测得出**, 不能只从源码猜;
- 守卫带 **learn 模式**: 模式文件 `~/.local/state/fleet-ops/collector-guard.mode` 写 `learn` 时,
  未列入白名单的命令**放行但记 `result=learn`** ⇒ 新增一种远端命令形状时, 先切 learn 跑一轮,
  把日志里的形状补进白名单再切回 enforce ⇒ 不用靠"面板报 down"来发现漏项。
- 审计日志: `~/.local/state/fleet-ops/ssh-guard.log`(放行/拒绝/学习都记, 含源 IP)。

### 二、`/health` 端点原本要 **60 秒**(已治理)

```
治理前: GET http://127.0.0.1:4000/health  ⇒ http=200  t=60.007s
治理后: GET http://127.0.0.1:4000/health  ⇒ http=200  t=10.273s
```

根因(逐条坐实):

1. 只有**非本地路由**会被健康检查探测(10 条本地按需槽位带 `disable_background_health_check: true` ⇒ 被跳过);
2. 其中 **5 条指向 `:1234`**(mini-chat/ocr/vision-lite → 中枢 100.93.88.38:1234;
   fast/mid → y7000p 100.64.43.36:1234) ⇒ 从本机实测这两条 `:1234` 一律 **http=000 / 10 s 超时**,
   而中枢本机的 127.0.0.1:1234 / 100.93.88.38:1234 / 192.168.77.203:1234 **都在听**
   ⇒ ⇒ 是 **tailnet ACL 不放行 :1234**(不是服务没起);
3. `embed-bge` 被 litellm 按 **chat** 模式探嵌入模型 ⇒ 必然 400;
4. 另 2 条是硬错:`nvidia` 的 `deepseek-v4-flash-0731` = **410 已 EOL**、`glm-4.7-flash` = **401 认证失败**;
5. litellm 默认 `HEALTH_CHECK_TIMEOUT_SECONDS=60` ⇒ 整端点被拖到 60 s。

治理(模板与真身同改):

- 10 条非本地路由的 `model_info` 统一加 `health_check_timeout: 10`;
- `embed-bge` 的 `model_info` 再加 `mode: embedding`(让它按嵌入模型探测);
- 本地 10 条槽位**不加**超时(它们根本不被探测)⇒ 界线是「能被探测的才有超时」。

复验(2026-12-06 19:55 真机):

| 项 | 结果 |
|---|---|
| `/health` 耗时 | 60.007 s → **10.273 s** |
| `healthy_count` | 2 → **3**(embed-bge 转 healthy) |
| 10 个本地槽位水位线 | **零推进** |
| 加载态 | **2 模型 / 32 GB** 不变 |
| `/v1/models` | 200 / 9 ms / 20 条 model_name |
| 跨节点推理(`mini-9b`) | 200 / 0.57 s(不碰本地槽位) |

⚠ **未被治理掉的根因仍在**: `:1234` 的 ACL 缺口(与管理台待办同族)与 `nvidia`/`glm` 两条路由
自身失效(下线或换 key ⇒ 待裁定)。它们现在只是**快速失败**, 不再拖慢整个端点。

## 密钥处理

`gateway/litellm-config.yaml`（卷上那份）里有三个**真实云端 Provider 的 api_key**
（NVIDIA / 智谱 GLM / LongCat）。因此：

- 仓库里只有 `gateway/litellm-config.template.yaml`，key 写成 `${NVIDIA_API_KEY}` 等占位符。
- 真值留在机-local 的密钥文件，默认 `~/.config/fleet-ops/omlx-secrets.env`，格式：
  ```
  NVIDIA_API_KEY=...
  ZHIPU_API_KEY=...
  LONGCAT_API_KEY=...
  ```
- 渲染：`scripts/sync_omlx_volume.sh --render-gateway --secrets <文件>`。
  渲染前会备份原文件为 `*.bak-<时间戳>`，渲染后 `chmod 600`。
- **同步脚本默认不碰网关配置** —— 没给 `--render-gateway` 就保留卷上现状。

## 同步

```bash
# 查漂移（只读，退出码 1 = 有漂移）
scripts/sync_omlx_volume.sh --check

# 同步文件 + 装/刷 launchd 作业
scripts/sync_omlx_volume.sh

# 连网关配置一起渲染（会写卷上那份含 key 的文件）
scripts/sync_omlx_volume.sh --render-gateway
```

同步是"先备份再覆盖"：卷上原文件会被复制成 `<原名>.bak-<时间戳>`。

## 验证

```bash
# 三个作业是不是真的在跑(第一列 PID 非空)
ssh unit-mac-04 'sudo -n launchctl list | grep com.omlx'

# 端口
ssh unit-mac-04 'lsof -nP -iTCP -sTCP:LISTEN | egrep ":(4000|9000|808[0-9]|818[0-9])"'

# 网关(:4000 是标准 OpenAI 形状)
ssh unit-mac-04 'curl -s http://127.0.0.1:4000/v1/models'

# 按需代理(:9000 的路径形状是 /<key>/v1/... —— 不是 /v1/models!)
ssh unit-mac-04 'curl -s http://127.0.0.1:9000/coding/v1/models'

# 漂移检查(退出码 1 = 有漂移)
scripts/sync_omlx_volume.sh --check
```

⚠⚠⚥ **2026-12-06 订正：上面第 4 条的域此前写成了 `gui/$(id -u)`（错的）** ——
⚠ 这 4 个 oMLX 作业的 plist 在 **`/Library/LaunchDaemons/`（system 域）**，不在 `~/Library/LaunchAgents`
⚠ ⇒ ⇒ 按 `gui/<uid>` 查必然显示「未加载」⇒ ⇒ **会误判成「作业没被守护」**（2026-12-06 实测踩过这个坑）
⚠ ⇒ ⇒ **正确域是 `system/`**：实测 4/4 全部 `active count = 1`、state = running。
⚠ ⚠ 另注：本机 uid = **501**（家庭 mini 是 502）⇒ ⇒ **跨机的 launchd 域不可照抄**。

## 拓扑（已按当前车队校正，2026-12-05；IP 订正 2026-12-06）

`conf/models.json` 的 `cluster.nodes` 与 `autopilot.remote_resident` 里原来写的
`mac-mini 100.99.210.78` **在本车队不存在**（那是 2026-06 的旧设计稿）。当前车队的对应节点是：

| 角色 | 主机 | tailnet | 服务 |
|---|---|---|---|
| 主力 + 网关 | unit-mac-04 | 100.106.3.109 | oMLX 本机 |
| 第二节点 | unit-mac-03（Mac mini M4） | 100.93.88.38 | LM Studio :1234 · Ollama :11434 |
| 第三节点 | y7000p（Windows · RTX4070） | 100.64.43.36 | LM Studio :1234 |

⚠ **2026-12-06 订正**：`unit-mac-04` 的 tailnet 原写 `100.73.85.45` ⇒ 那是 **2026-12-05 GUI→CLI 节点迁移前**的 IP
⇒ 已随旧节点删除 ⇒ 现 IP = `100.106.3.109`（2026-12-06 本机 `tailscale ip -4` 实测）。

网关路由里的模型 id 也按 `unit-mac-03` 实测的 `/v1/models` 校对过（`google/gemma-4-e4b`、
`glm-ocr`、`qwen/qwen3-vl-4b`、`gpt-oss:20b`、`bge-m3:latest`），旧稿里的
`gemma-4-e4b-it-mlx`、`deepseek-ocr`、`qwen3.5:9b` 都不存在。

## ⚠⚠⚥ 节点迁移后**必须**复验 serve（2026-12-06 实测教训）

**网关绑回环 ⇒ 对外入口全靠 `tailscale serve` ⇒ 它一旦没了，集群唯一对外端点就静默中断。**

2026-12-05 的 GUI→CLI 迁移换了 tailscaled state ⇒ `tailscale serve` 的配置**没有随迁**
⇒ ⇒ `tailscale serve status` 变成 "No serve config" ⇒ ⇒ 网关从「全车队可用」变成「只有本机可用」，
**而当时无人发现**（直到 2026-12-06 复核可达性才暴露）。

⇒ **任何换节点 / 重装 tailscaled / 重建 state 之后，逐条跑这四项**：

```bash
# ① serve 配置还在吗（空 ⇒ "No serve config" ⇒ 必须复原）
ssh unit-mac-04 '/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock serve status'
# ② 复原（仅 tailnet，⚠ 勿加 --funnel）
ssh unit-mac-04 '/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock serve --bg --http=4000 http://127.0.0.1:4000'
# ③ 端到端（MagicDNS 名 ⇒ 200；裸 IP ⇒ 404）
ssh <一台在 R1 通配源里的个人设备> 'curl -s -m 20 --noproxy "*" -o /dev/null -w "%{http_code}\n" http://unit-mac-04.starling-lungfish.ts.net:4000/v1/models'
# ④ 巡检面：mini 的 launchd 作业每 900s 查一次 serve 是否还在
cat "$HOME/Library/Application Support/WorkAgent/fleet-connectivity/latest.json" | grep -A4 serve_config
```

⚠ **为什么第 ③ 步要挑「R1 通配源里的设备」**：ACL 侧 `tag:inference` 与 `tag:client-limited` 到 04
只放行 `8000/8001/8002/11434`，**不含 4000** ⇒ 舰队节点与 `mbp-5-rex` 访问 :4000 必然超时
（⇒ 那是 ACL，不是服务坏了；详见 work-agent `docs/2026-12-06-TAILNET-ACL-EVALUATION.md` 的 F7）。
