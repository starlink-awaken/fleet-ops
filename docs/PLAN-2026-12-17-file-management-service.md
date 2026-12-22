# 文件管理服务（File Management Service）系统性规划

> 文档编号：`PLAN-2026-12-17-file-management-service`  
> 版本：v0.1（规划稿；2026-12-22 实施更新见 §11）  
> 日期：2026-12-17（更新：2026-12-22）  
> 归属：fleet-ops / infer-01 `doc-backup` 演进  
> 目标读者：产品、工程、运维、安全评审  
> 事实基线：本文的现状与容量数字仅采用任务输入中的已确认口径；未在本文重新测量。标注「在建」的能力由并行实现交付，最终字段与文件名以实际落盘为准。  
> **2026-12-22 实施订正（追加）**：`svc:doc-backup` 的隧道+serve 已由 `fleet-svc-b` 迁至 `unit-ops-01`（见 §11）；后端仍为 MBP `infer-01:18500`，数据落盘仍为 NAS。本文 §1/§2 中“经 unit-mac-04 serve/tunnel 暴露”的描述保留为历史现状，实际以 §11 为准。

## 摘要

`doc-backup` 已经具备稳定的文档备份、rsync 硬链接快照、状态页面和受 token 保护的触发 API，但它当前是一个「备份工具」，还不是面向 tailnet 用户的「文件管理服务」。本次演进的目标是在**不破坏现有备份链路和 URL 契约**的前提下，把它扩展为单一入口的文件管理控制台：

- 统一导航：总览 Dashboard、备份任务、归档库、模型库、系统。
- 统一数据视图：备份状态、NAS 归档索引、模型库存与四层存储健康、服务运行状态。
- 统一安全边界：GET 只读，写操作仅允许受 Bearer token 保护的 API；页面默认只读，不暴露删除、覆盖、恢复、触发等写控件。
- 统一产品体验：建立可复用的设计令牌、组件、加载/空/错误态、响应式与无障碍规范，所有资源自包含，不依赖外部 CDN。

当前由 coder 并行实现的 `/archives`、`/api/archives`、`/models`、`/api/models` 以及归档索引和模型库存读取能力，按「已规划 / 在建」纳入 Phase 1 的输入，不在本文中改写为实现事实。

---

## 1. 背景、现状评估与目标

### 1.1 背景

fleet-ops 的文档备份服务运行在 MBP `infer-01`（`100.68.80.44:18500`），后端由 `infer-01` 侧 `com.fleetops.doc-backup-server`（KeepAlive）和 `com.fleetops.doc-backup-run`（每日 04:35）提供。**2026-12-22 起** 对外入口改为 `unit-ops-01` 承载 `svc:doc-backup`（tailscale serve + systemd `doc-backup-tunnel.service` SSH 转发到 MBP:18500）；历史上曾由 unit-mac-04 serve/tunnel 承载（见 §11）。

与此同时，fleet-ops 已积累三类与「文件」相关的资产：

1. **备份资产**：`documents` 与 `ai-history` 两个备份 job，快照落在 NAS 的 `/home/xiamingxing/backups/doc-backup/<job>/snapshots/<ts>/`，采用 `--link-dest` 硬链接，保留 `keep=7`。
2. **归档资产**：NAS `/home/xiamingxing/backups/archive/` 约 105G，包括 codex 会话归档 26G+7.3G、其他 agent 会话归档 8G、模型/工作区归档 64G，并已生成 `index.jsonl`、`index.csv`、`INDEX.md`、`sha256sums.txt`。
3. **模型资产**：fleet-ops `tools/model_fleet/` 维护 63 个模型、895G 的 SSOT `ssot/models-inventory.yaml`，模型分布在冷备 NAS、温备 `unit-mac-02`、暖备 `unit-mac-04`、热备各机四层存储中；节点健康快照位于 `fleet-ops/evidence/model-fleet/health-*.json`，另有独立的 `svc:model-fleet` API 服务运行在 `unit-mac-03`。

这些资产目前分散在不同入口、不同页面和不同 API 中。用户需要在 tailnet 内记住多个地址、多种状态口径和多套操作方式，缺少一个「看到全部、理解状态、安全进入下一步」的统一界面。

### 1.2 现状能力清单

| 领域 | 现状能力 | 状态 |
|---|---|---|
| 服务端 | `fleet-ops/hosts/infer-01/bin/doc-backup`，Python 标准库 HTTP 服务，监听 `100.68.80.44:18500` | 已确认 |
| 对外入口 | Tailscale Service `svc:doc-backup`，URL `http://doc-backup.starling-lungfish.ts.net/`，**2026-12-22 起由 `unit-ops-01` tailscale serve 暴露**（历史：unit-mac-04） | 已确认（2026-12-22 更新） |
| 隧道 | **2026-12-22 起** `unit-ops-01` systemd `doc-backup-tunnel.service`（SSH `-L 127.0.0.1:18500 -> MBP:18500`，standby key）；`fleet-svc-b` 旧 tunnel 已停用（保留可回滚） | 已确认（2026-12-22 更新） |
| 备份任务 | `documents` 备份 `~/Documents`；`ai-history` 备份 `~/.codex`、`~/.claude`、`~/.local/share/opencode`、`~/.gemini`，并对 sqlite 执行 `.backup` | 已确认 |
| 备份目标 | rsync daemon：NAS `unit-nas-01:18730` / LAN `dest_lan`；目标路径 `/home/xiamingxing/backups/doc-backup/<job>/snapshots/<ts>/` | 已确认 |
| 快照策略 | `--link-dest` 硬链接快照，`keep=7` | 已确认 |
| 状态与日志 | 状态文件 `~/.local/state/doc-backup/state.json`，日志 `run.log` | 已确认 |
| API | `GET /healthz`、`GET /api/status`、`GET /`（中文 HTML 面板）、`POST /api/v1/run`（Bearer token） | 已确认 |
| Token | `~/.config/fleet-ops/doc-backup-token` | 已确认 |
| 调度 | `com.fleetops.doc-backup-run` 每日 04:35；`com.fleetops.doc-backup-server` KeepAlive | 已确认 |
| 归档库 | 在建：`/archives`、`/api/archives`，读取 NAS `/home/xiamingxing/backups/archive/` 的索引 | 在建 / 已规划 |
| 模型库 | 在建：`/models`、`/api/models`，读取模型 SSOT、四层存储与健康快照 | 在建 / 已规划 |
| 相关服务 | 独立 `svc:model-fleet` API 服务运行在 `unit-mac-03` | 已确认 |

### 1.3 现状缺口与影响

| 维度 | 缺口 | 用户影响 | 优先级 |
|---|---|---|---|
| 入口 | 备份、归档、模型信息不统一；`svc:model-fleet` 与 `svc:doc-backup` 各自为政 | 用户不知道该去哪里查、各自状态口径不一致 | P0 |
| 信息架构 | 现有 `/` 是面板而非总览；缺少 `/jobs`、`/archives`、`/models`、`/system` 的稳定 URL 规划 | 无法收藏、深链、按页面做权限与验收 | P0 |
| 归档可发现性 | 归档索引已有产物，但尚需接入 API 和页面；缺少统一的查询、过滤、分页和索引新鲜度提示 | 105G 归档只能靠文件系统或 grep 查找 | P1 |
| 模型可观测性 | 模型库存、四层存储、节点健康分散在 SSOT、evidence 和独立服务 | 用户无法在一个页面判断模型在哪里、是否健康 | P1 |
| 运维可见性 | 备份成功与否、隧道状态、LaunchAgent 状态、日志增长缺少聚合视图；跨机 verify 与 SSH 上下文存在限制 | 故障时需要在多台机器上逐项排查 | P1 |
| 一致性 | 现有页面与在建页面可能各自实现样式，缺少设计令牌与组件规范 | 页面观感割裂，状态、错误、空态不一致 | P1 |
| 安全与写入 | 需要在只读优先前提下明确哪些页面可读、哪些 API 可写、写操作如何认证与确认 | 误操作、token 泄露或把写能力暴露给浏览器 | P0 |
| 可验证性 | 缺少分阶段可执行的 curl、单测、`make norm`、VIP 可达验收表 | 需求完成后无法定义「是否交付」 | P0 |

### 1.4 目标

**产品目标**

1. 在不改变现有备份可靠性的前提下，将 `svc:doc-backup` 升级为 tailnet 内的统一文件管理入口。
2. 提供五个稳定页面：总览 `/`、备份任务 `/jobs`、归档库 `/archives`、模型库 `/models`、系统 `/system`，并支持清晰深链。
3. 对备份任务、归档索引、模型库存、节点健康和服务状态给出统一口径，明确区分 `正常 / 降级 / 失败 / 未知`。
4. 建立商业产品标准的 UI/UX 基础：设计令牌、组件库、明暗主题、响应式、加载/空/错误态、toast、确认弹窗规范与无障碍支持。
5. 保持只读优先：所有 GET 页面和 GET API 不产生副作用；写入口只保留受 Bearer token 保护、需要人工确认的 API。

**工程目标**

1. 模块边界清晰：`web`、`auth`、`jobs`、`archives`、`models`、`system` 可独立测试。
2. 现有 `/healthz`、`/api/status`、`/`、`/api/v1/run` 契约向后兼容；新增接口只追加字段，不重命名、不删除现有字段。
3. 新增 API 统一返回结构、查询参数校验和错误码，便于页面与自动化复用。
4. 所有页面资源自包含，不依赖外部 CDN、远程字体、第三方统计或外部脚本。
5. 建立阶段验收：curl 状态码与关键字段、单元测试、`make norm`、Tailscale VIP 可达、无副作用检查。

### 1.5 非目标

以下内容明确不在本次 Phase 1–3 范围，Phase 4 如需引入必须单独评审：

1. 不是通用网盘、在线编辑、同步盘或跨设备文件同步客户端。
2. 不提供任意主机、任意目录的远程 shell 或文件系统浏览；归档库只读取已有索引，不接受任意 `path` 参数读取服务器文件。
3. 不在页面内直接执行删除、覆盖、清理、恢复、模型迁移、跨机写入等破坏性或跨机写操作。
4. 不替代 rsync 备份引擎、NAS 保留策略、`svc:model-fleet` 的模型管理职责。
5. 不通过 Tailscale Funnel 或公网发布；服务仅允许 tailnet 内访问。
6. 不提供文件内容下载/预览（Phase 1–3 仅展示元数据与索引）；如未来需要，必须单独进行敏感数据、路径穿越、带宽与大文件流式传输评审。
7. 不在高频页面请求中重算 100G+ 文件的 sha256，也不在浏览器端加载完整索引。

### 1.6 设计原则

| 原则 | 落地要求 |
|---|---|
| 只读优先 | 页面与 GET API 默认只读；GET 请求不得写 `state.json`、快照、NAS 目录或模型目录。写能力仅存在于显式、有认证的 POST API。 |
| 最小暴露面 | 仅 Tailscale tailnet 可达；不启用 Funnel；API 只返回页面所需字段；不返回 token、密钥、任意日志全文或不必要的绝对路径。 |
| 单一入口 | 统一使用 `svc:doc-backup` 与既有 URL；通过导航与 API 聚合数据。需要跨服务展示时优先深链或读取只读快照，不复制第二份事实源。 |
| 可回滚 | 代码、配置、状态和快照均可回退；任何部署前保留上一版本；归档/模型展示不自动删除或改写源数据。 |
| 可验证 | 每个阶段都有可执行的 curl、单测、`make norm` 和 VIP 可达验收；证据不足显示 `未知 / UNKNOWN`，不使用推测值填充。 |
| 单一事实源 | 备份状态以 `state.json` 为准，归档以 NAS 索引文件为准，模型以 SSOT 与健康快照为准；页面只做读取、归一化和展示。 |
| 渐进增强 | 核心信息服务端渲染可读；同源 JavaScript 只增强搜索、过滤、抽屉、分页与主题切换。 |
| 安全默认值 | 所有输出做 HTML 转义；错误信息不泄露堆栈、路径细节或内部 token；默认不启用 CORS，不跨域读取。 |

---

## 2. 系统架构

### 2.1 逻辑拓扑

```text
+------------------------------------------+
|             用户 / 浏览器                 |
|         （仅 Tailscale tailnet 内）        |
+--------------------+---------------------+
                     | HTTP
                     v
+--------------------------------------------------------------+
| Tailscale Service: svc:doc-backup                            |
| http://doc-backup.starling-lungfish.ts.net/                  |
| Tailscale ACL：仅授权 tailnet 用户/节点访问，不启用 Funnel     |
+--------------------------+-----------------------------------+
                           |
                           v
+--------------------------------------------------------------+
| unit-mac-04                                                  |
|   tailscale serve  ->  127.0.0.1:18500                       |
|   LaunchAgent: com.fleetops.doc-backup-tunnel（常驻）         |
+--------------------------+-----------------------------------+
                           | SSH 隧道
                           v
+--------------------------------------------------------------+
| MBP infer-01（100.68.80.44:18500）                           |
|   doc-backup HTTP 服务（Python 标准库）                       |
|   LaunchAgent: com.fleetops.doc-backup-server（KeepAlive）    |
|   LaunchAgent: com.fleetops.doc-backup-run（每日 04:35）      |
|                                                              |
|   +------------+  +----------+  +----------+  +---------+    |
|   | web/router |  | jobs     |  | archives |  | models  |    |
|   | auth       |  | system   |  | ...      |  | ...     |    |
|   +------------+  +----------+  +----------+  +---------+    |
+------+-------------------+----------------------+------------+
       |                   |                      |
       | 备份写入          | 只读索引              | 只读 SSOT / 健康快照
       v                   v                      v
+----------------------+  +--------------------------------------+
| NAS unit-nas-01      |  | 本机 / 仓库只读数据源                  |
| rsync daemon :18730  |  | - ~/.local/state/doc-backup/state.json|
| /home/xiamingxing/   |  | - ~/.local/state/doc-backup/run.log   |
|   backups/           |  | - archive/index.jsonl, index.csv,     |
|    doc-backup/       |  |   INDEX.md, sha256sums.txt             |
|    archive/          |  | - tools/model_fleet/ssot/              |
|    monitoring/       |  |   models-inventory.yaml                |
|    office/           |  | - evidence/model-fleet/health-*.json   |
+----------------------+  +--------------------------------------+
                                      |
                                      | 独立服务（不代理）
                                      v
                            +---------------------------+
                            | unit-mac-03               |
                            | svc:model-fleet API       |
                            |（模型控制面，保持独立）     |
                            +---------------------------+
```

说明：

- 用户请求先到 `svc:doc-backup`，再由 `unit-ops-01` 的 `tailscale serve` 与常驻 SSH 隧道转发到 `infer-01` 的 `100.68.80.44:18500`（2026-12-22 起；历史为 unit-mac-04，见 §11）。
- `archives` 与 `models` 模块只读索引文件、SSOT 和健康快照，不直接与 `svc:model-fleet` 做隐式写交互；模型库页面可以提供指向 `svc:model-fleet` 的深链。
- 页面无法感知 `unit-mac-04` 上隧道 LaunchAgent 的本地详情；`系统` 页只能通过请求是否经 VIP 可达、已有健康证据和本地状态来展示「可达 / 未知 / 降级」，详细隧道诊断走运维命令与 runbook。

### 2.2 请求链路

1. 浏览器访问 `http://doc-backup.starling-lungfish.ts.net/<route>`。
2. Tailscale Service 将请求转发到 `unit-mac-04` 的 `tailscale serve`。
3. `unit-ops-01` 通过 systemd `doc-backup-tunnel.service` 维护的隧道把请求送到 `infer-01:18500`（2026-12-22 起）。
4. `doc-backup` 路由器根据路径选择页面模板或 API handler。
5. 只读模块读取本地状态、索引、模型 SSOT 或健康快照，完成归一化后返回 HTML/JSON。
6. 仅 `POST /api/v1/run` 进入写路径：认证通过后触发既有备份任务；其他 POST 默认 405/404，未认证返回 401。

### 2.3 模块划分

建议实现结构（逻辑模块，具体文件名可按 coder 实现调整）：

```text
hosts/infer-01/bin/doc-backup                  # 入口，保持现有部署路径与向后兼容
hosts/infer-01/lib/doc_backup/                 # 规划中的模块化包
  server.py                                     # HTTP 路由、请求解析、响应封装
  auth.py                                       # Bearer token 校验、常量时间比较
  modules/jobs.py                               # 备份状态、job 元数据、可选快照历史
  modules/archives.py                           # 归档索引解析、搜索、过滤、分页
  modules/models.py                             # 模型 SSOT、四层存储与健康快照
  modules/system.py                             # 服务、LaunchAgent、容量、检查汇总
  web/templates/                                # 服务端渲染页面
  web/static/                                   # 自包含 CSS / JS / SVG 图标
```

| 模块 | 职责 | 输入数据源 | 写能力 | 阶段 |
|---|---|---|---|---|
| `web` | 页面模板、设计系统、同源静态资源、主题与交互增强 | 各模块只读视图 | 无 | Phase 1–4 |
| `auth` | 解析并校验 `Authorization: Bearer`；不向响应/日志输出 token | `~/.config/fleet-ops/doc-backup-token` | 无 | Phase 1 |
| `jobs` | 读取 `state.json`；展示 job、最近运行、保留策略、快照历史；保留现有 `POST /api/v1/run` | `state.json`、`run.log` 摘要；可选快照元数据 | 既有触发 API 写路径 | Phase 1 / Phase 3 增强 |
| `archives` | 读取 NAS 归档索引；支持 `?q=`、分类过滤、排序、分页；不实时重算哈希 | NAS `/home/xiamingxing/backups/archive/` 的 `index.jsonl` 等 | 无 | 在建 / Phase 1 |
| `models` | 读取模型 SSOT、四层存储位置、节点健康快照；提供只读摘要；深链到 `svc:model-fleet` | `tools/model_fleet/ssot/models-inventory.yaml`、`evidence/model-fleet/health-*.json` | 无 | 在建 / Phase 1 |
| `system` | 汇总 `/healthz`、本地服务状态、LaunchAgent 摘要、存储容量、索引新鲜度与检查结果 | 本地状态、日志摘要、LaunchAgent/运行信息、配置 | 无 | Phase 1 |
| `api`（由 server 承担） | 统一 JSON 结构、错误包、查询校验、请求 ID、缓存控制 | 各模块 | 仅既有 POST 入口 | Phase 1 |

### 2.4 关键数据流

- **备份流**：`com.fleetops.doc-backup-run`（04:35）-> `jobs` 执行 rsync + sqlite `.backup` -> NAS `/home/xiamingxing/backups/doc-backup/<job>/snapshots/<ts>/` -> 更新 `~/.local/state/doc-backup/state.json`，写入 `run.log`。
- **归档查询流**：NAS `archive/index.jsonl`（由归档流程生成）-> `archives` 解析/缓存 -> `/api/archives` -> `/archives` 页面。`index.csv`、`INDEX.md` 供人工查看；`sha256sums.txt` 供校验，页面请求不主动全量扫描。
- **模型查询流**：`ssot/models-inventory.yaml` + `evidence/model-fleet/health-*.json` -> `models` 归一化 -> `/api/models` -> `/models` 页面；更深模型控制面操作跳转 `svc:model-fleet`。
- **系统状态流**：本机 `state.json`、`run.log` 摘要、LaunchAgent 状态、服务配置和已有健康证据 -> `system` -> `/api/system` -> `/system` 页面与总览卡片。

### 2.5 信任边界

| 边界 | 允许 | 禁止 |
|---|---|---|
| Internet -> tailnet | 无 | Funnel、公网端口、公开 DNS 暴露 |
| tailnet -> `svc:doc-backup` | 授权 tailnet 身份 GET 只读 | 未授权节点读取敏感路径、绕过 ACL |
| 页面 -> API | 同源 GET；同源静态资源 | 跨域 CORS、嵌入第三方脚本、cookie 携带 token |
| API -> 数据源 | 只读索引/SSOT/state/快照 | 任意文件路径读取、页面触发删除或覆盖 |
| 写 API -> 备份引擎 | 持有 Bearer token 且人工确认的 `POST /api/v1/run` | 无 token、query 传 token、浏览器自动循环触发 |

---

## 3. 信息架构与页面清单

### 3.1 全局导航与 URL 规划

| 导航顺序 | 页面名称 | 路径 | 核心用途 | 默认权限 |
|---|---|---|---|---|
| 1 | 总览 Dashboard | `/` | 一眼看到备份、归档、模型和系统健康概况 | tailnet GET |
| 2 | 备份任务 | `/jobs` | 查看 `documents` / `ai-history` 状态、来源、保留策略和快照历史 | tailnet GET |
| 3 | 归档库 | `/archives` | 查询、过滤、浏览 NAS 归档索引（约 105G） | tailnet GET |
| 4 | 模型库 | `/models` | 查看 63 模型 / 895G、四层存储与节点健康 | tailnet GET |
| 5 | 系统 | `/system` | 查看服务、隧道可达性、LaunchAgent、容量和检查结果 | tailnet GET |

全局布局：

- 左侧主导航在桌面端固定；顶部栏显示当前页面、tailnet 环境标识、全局刷新按钮、主题切换和最后更新时间。
- 移动端侧栏折叠为抽屉，导航项保持同样顺序。
- 页面内不提供删除、覆盖、恢复、模型迁移或直接触发备份等写按钮；写操作通过受保护 API/CLI 完成。
- 所有页面 URL 保留查询参数（如 `?q=`、`?category=`、`?page=`），支持刷新和分享深链。

### 3.2 逐页规格

#### 3.2.1 总览 Dashboard `/`

**目标**：在 5 秒内判断「备份是否正常、归档索引是否新鲜、模型是否健康、服务是否可达」。

**数据源**：`GET /api/status` 或 `/api/jobs`、`GET /api/archives` 摘要、`GET /api/models` 摘要、`GET /api/system`。

**功能点**

- 4–6 个 KPI 卡片：服务状态、两个备份 job 最近结果、归档索引概况（总条目/容量口径约 105G）、模型库存概况（63 模型 / 约 895G）、节点健康概况。
- 「备份任务」摘要表：job 名称、最近成功时间、最近状态、快照保留 `keep=7`、错误摘要。
- 「归档/模型入口卡片」：分别显示索引更新时间和模型健康快照时间；点击进入对应页面。
- 「最近检查」只读列表：数据源不可用、索引过期、模型节点未知、隧道不可达等状态以 `正常 / 降级 / 失败 / 未知` 呈现。
- 「安全说明」短卡片：提示页面只读，写操作需 token；不在页面展示 token 或触发按钮。

**关键交互**

- 点击 KPI 卡片跳转到对应页面并携带过滤参数（如 `/archives?category=...`）。
- 顶部「刷新」重新发起只读 GET，不触发后端任务。
- 错误卡片提供「重试」与请求 ID；数据源不可用时显示原因摘要，不显示猜测值。

#### 3.2.2 备份任务 `/jobs`

**目标**：清晰展示两个既有备份 job 的配置与最近运行结果，并在 Phase 3 提供快照历史浏览。

**数据源**：`~/.local/state/doc-backup/state.json`（`GET /api/jobs` 或兼容 `/api/status`）；Phase 3 增加快照历史元数据。

**功能点**

- Job 卡片/表格：
  - `documents`：来源 `~/Documents`，目标 NAS 路径，最近运行状态、时间、错误摘要。
  - `ai-history`：来源 `~/.codex`、`~/.claude`、`~/.local/share/opencode`、`~/.gemini`，并说明 sqlite `.backup` 步骤；最近运行状态与时间。
- 调度与保留信息：`com.fleetops.doc-backup-run` 每日 04:35；`--link-dest` 硬链接快照；`keep=7`。
- 路径展示：展示 NAS 快照根路径 `/home/xiamingxing/backups/doc-backup/<job>/snapshots/<ts>/`，支持复制；路径来自服务配置/状态，不接受用户传入任意路径。
- 错误与日志摘要：只展示 `state.json` 中已有的最近错误字段；不在页面直接加载完整 `run.log`，避免路径、文件名或敏感输出进入浏览器。
- Phase 3：每个 job 的快照历史表，列为时间戳、路径、状态、是否可回滚参考（只读）；按时间倒序。

**关键交互**

- 展开/收起 job 详情；复制 NAS 路径；复制 job 名称。
- 过滤/查看失败 job；刷新状态。
- 只读页面不提供「立即备份」按钮；如需触发，使用 `POST /api/v1/run`，需 Bearer token 与人工确认，命令仅出现在运维文档/CLI 中。

#### 3.2.3 归档库 `/archives`

**目标**：让约 105G 的 NAS 归档从「知道有索引文件」变为可查询、可过滤、可定位的只读目录。

**数据源**：在建的 `/api/archives`，读取 NAS `/home/xiamingxing/backups/archive/` 下的 `index.jsonl`（主数据）、`index.csv` / `INDEX.md`（展示辅助）、`sha256sums.txt`（校验清单）。

**功能点**

- 顶部统计：归档总条目、总容量口径（约 105G；以索引统计字段为准，不在页面重复测量）、索引用例更新时间、分类分布。
- 搜索框：`?q=` 按名称、路径、标签等做大小写不敏感子串匹配（具体字段由索引 schema 支持，见 6.3）。
- 过滤器：分类（如 codex 会话归档、其他 agent 会话归档、模型/工作区归档等，分类名称由索引值驱动，不硬编码未出现类别）、来源、时间/大小排序。
- 结果表：名称、分类、大小、修改时间、路径、SHA-256 摘要（显示截断值 + 复制）。长路径省略并支持复制完整值。
- 详情抽屉：单条归档完整元数据、索引来源、哈希记录状态（仅显示索引中已有 `sha256`，不触发实时重算）、路径复制。
- 分页与总数：`limit` / `offset` 与服务端分页；超过结果数时提供明确页码/前后页。
- 索引状态：当 `index.jsonl` 缺失、不可读或过旧时显示 `降级/未知` 与所需操作，不显示空列表冒充「无归档」。

**关键交互**

- 搜索输入 300ms 防抖；提交后写入 URL `?q=&category=&sort=&page=`，刷新保持状态。
- 点击表头排序（白名单字段）；点击行打开详情抽屉；`Esc` 关闭并恢复焦点。
- 复制路径/哈希后显示 toast「已复制」。
- 不提供删除、移动、重新哈希、下载原始文件等操作。

#### 3.2.4 模型库 `/models`

**目标**：在统一页面内展示模型库存规模、四层存储分布和节点健康，不复制 `svc:model-fleet` 的控制能力。

**数据源**：`tools/model_fleet/ssot/models-inventory.yaml`、`evidence/model-fleet/health-*.json`，由在建 `/api/models` 读取；独立控制面为 `unit-mac-03` 上的 `svc:model-fleet`。

**功能点**

- 顶部统计：模型数（当前口径 63）、总容量口径（约 895G）、存储层数、最新健康快照时间。
- 四层存储卡片/表格：
  - 冷备：NAS `/mnt/@usb/sdb/model-fleet-cold`
  - 温备：`unit-mac-02` `/Volumes/SHAREDMODEL/lmstudio`
  - 暖备：`unit-mac-04` `/Volumes/Model`
  - 热备：各机 `~/.lmstudio/models`
- 节点健康区：读取最新 `health-*.json` 的节点状态、检查时间、异常摘要；无快照或快照过期显示 `未知`，不推断健康。
- 模型表：模型名称、格式/类型（以 SSOT 字段为准）、容量、所在存储层、所在节点、状态。支持 `?q=`、`?tier=`、`?node=`、`?status=` 过滤与分页。
- 详情抽屉：模型标识、来源、各层路径、更新时间、健康检查摘要；不显示密钥或访问凭据。
- 外部入口：提供指向 `svc:model-fleet` 的说明与 tailnet 深链；是否继续保留独立服务由后续治理决定，本规划不合并两个服务的事实源。

**关键交互**

- 搜索/过滤/排序写入 URL；点击层卡片过滤对应 tier。
- 复制存储路径；打开/关闭模型详情。
- 跨机 verify 结果以已有健康快照或 CLI 结果为准；页面不发起会受 launchd SSH 上下文限制的同步跨机探测。

#### 3.2.5 系统 `/system`

**目标**：为运维与排障提供单页只读证据：服务是否活着、数据源是否可读、隧道是否通过 VIP 可达、容量与检查项是否异常。

**数据源**：`/healthz`、`/api/system`、本地 LaunchAgent 摘要、`state.json` 更新时间、`run.log` 摘要、索引元数据、容量信息。

**功能点**

- 服务信息：服务名、入口 VIP、监听绑定 `100.68.80.44:18500`、运行模式、启动时间/版本（有则显示，无则 `UNKNOWN`）。
- 组件状态表：
  - `com.fleetops.doc-backup-server`（KeepAlive）
  - `com.fleetops.doc-backup-run`（每日 04:35）
  - `doc-backup-tunnel`（2026-12-22 起在 `unit-ops-01`，systemd；本服务仅能标记「通过当前请求路径可达」或「未知」，不能伪造远端详情）
  - `svc:doc-backup` 与 `svc:model-fleet` 注册状态摘要（配置/证据可读时显示）
- 数据源状态：`state.json` 可读性、归档索引可读性与更新时间、模型 SSOT 可读性、健康快照最新时间。
- 存储容量：NAS 根目录 `/home/xiamingxing/backups/` 下的 `archive`、`doc-backup`、`monitoring`、`office`；有容量数据时显示使用情况，无数据时显示 `UNKNOWN`。
- 检查结果列表：每项包含 `id`、`name`、`status`（`ok / warn / fail / unknown`）、`message`、`checked_at`、证据来源。
- 安全状态：token 是否已配置（只显示「已配置/未配置」，永不显示值）、是否启用外部暴露（应为「否」）、页面资源是否全部同源。
- 诊断提示：仅展示文本说明与 runbook 路径/命令提示，不提供执行按钮。

**关键交互**

- 刷新状态；复制服务 URL、日志路径；展开检查详情。
- 任何写/诊断执行都留给运维终端；页面本身严格只读。

### 3.3 全局页面状态与文案

| 状态 | 表现 | 规则 |
|---|---|---|
| 加载中 | 保留页面结构，使用与最终布局同形的 Skeleton | 禁止整页空白或只显示旋转图标 |
| 空数据 | 图标 + 说明 + 清除过滤/查看帮助的入口 | 必须区分「确实无记录」与「数据源不可用」 |
| 错误 | 错误标题、短说明、请求 ID、重试按钮 | 不展示 Python 堆栈、token、完整内部路径 |
| 降级 | 顶部横幅 + 受影响卡片标黄 | 页面仍可读，其他模块不受影响 |
| 无权限/401 | 针对写 API 返回明确错误；只读页面不主动触发 | 不提示 token 值，不隐式重试写请求 |
| 未知/UNKNOWN | 灰色状态 pill 与说明「缺少证据」 | 不用 0 或绿色替代未知 |

统一文案使用简体中文；状态值内部保持英文枚举，界面上显示中文标签，避免只有颜色没有文字。

---

## 4. API 设计

### 4.1 通用约定

- Base URL：`http://doc-backup.starling-lungfish.ts.net`
- 响应类型：JSON 使用 `Content-Type: application/json; charset=utf-8`；页面使用 `text/html; charset=utf-8`。
- 时间：ISO 8601 UTC 字符串（如 `2026-12-17T04:35:00Z`）；状态时间戳保持可比较。
- 容量：API 字段统一使用 `size_bytes`（整数，字节）并可选提供 `size_display` 便于展示；文档中的 105G、895G 是输入口径，不反推为精确字节。
- 查询参数：
  - `q`：可选，去首尾空白，最长 200 字符；大小写不敏感子串匹配，匹配字段由各模块定义。
  - `limit`：可选，默认 50，范围 1–500；非法值返回 400。
  - `offset`：可选，默认 0，非负整数。
  - `sort`：可选；仅接受各 endpoint 白名单字段，支持 `-field` 降序；非法值 400。
  - 过滤参数：`category`、`tier`、`node`、`status` 等按端点定义。
- 响应封装（新增 API）：
  - 成功：HTTP 200，包含 `ok: true`、`generated_at`、数据字段。
  - 失败：HTTP 4xx/5xx，包含 `ok: false`、`error: {code, message, request_id}`。
- 缓存：API 默认 `Cache-Control: no-store`；页面 HTML 默认短缓存或不缓存；静态资源带版本号/指纹。
- CORS：不返回跨域允许头；页面与 API 同源。
- 归档/模型索引缓存：基于源文件 `mtime_ns`/大小缓存，源变更后自动失效；缓存仅存在于进程内存或受控临时目录，不改变源数据。

### 4.2 认证与授权

| 类别 | 规则 |
|---|---|
| GET `/healthz`、`/api/status`、`/api/jobs`、`/api/archives`、`/api/models`、`/api/system` | tailnet 内只读，不需要 Bearer token；访问控制由 Tailscale ACL 承担 |
| GET 页面 `/`、`/jobs`、`/archives`、`/models`、`/system` | 同上，只读，不写任何数据 |
| `POST /api/v1/run` | 必须携带 `Authorization: Bearer <token>`；服务端读取 `~/.config/fleet-ops/doc-backup-token` 做常量时间比较 |
| Token 传递 | 仅 Authorization header；禁止 query string、cookie、页面内嵌或日志输出 |
| 失败响应 | 缺失或错误 token 返回 401，统一错误信息，不区分「不存在」与「不相等」；不泄露 token 长度/内容 |
| 人工确认 | 任何触发备份的执行仍须由操作者在调用前确认 job 名称；API 不提供批量或循环自动触发开关 |
| 浏览器策略 | 页面不保存 token；Phase 1–3 不渲染写按钮；如未来增加受控操作，必须使用独立确认弹窗且 token 仅在该次请求提交 |

### 4.3 端点总览

| 方法 | 路径 | 认证 | 状态 | 用途 | 阶段 |
|---|---|---|---|---|---|
| GET | `/healthz` | tailnet | 已有 | 存活探针 | 保留 |
| GET | `/api/status` | tailnet | 已有 | 现有状态摘要，保持兼容 | 保留 |
| GET | `/` | tailnet | 已有页面，Phase 2 升级 | 中文总览面板 | Phase 2 改造 |
| POST | `/api/v1/run` | Bearer | 已有 | 触发指定备份 job | 保留 |
| GET | `/api/jobs` | tailnet | 规划 / Phase 1 | 归一化 job 列表与状态 | Phase 1 |
| GET | `/api/jobs/<job>/snapshots` | tailnet | 规划 / Phase 3 | 指定 job 的快照历史（只读元数据） | Phase 3 |
| GET | `/api/archives` | tailnet | 在建 / 已规划 | 归档索引查询、过滤、分页 | 在建 / Phase 1 接入 |
| GET | `/api/models` | tailnet | 在建 / 已规划 | 模型库存、四层存储、节点健康 | 在建 / Phase 1 接入 |
| GET | `/api/system` | tailnet | 规划 / Phase 1 | 系统健康与检查项汇总 | Phase 1 |

> 说明：`/api/archives` 与 `/api/models` 的最终字段可能由并行实现先行落盘；本规划定义页面所需的稳定契约。如现有索引字段命名不同，由服务端 adapter 映射，保持 API 字段向后兼容，不要求修改 NAS 原始索引。

### 4.4 现有端点兼容契约

| 端点 | 请求 | 成功响应 | 兼容要求 |
|---|---|---|---|
| `GET /healthz` | 无参数 | HTTP 200，JSON 存活信息 | 保持现有字段与状态码；只允许追加字段，不能把健康失败改成异常文本 |
| `GET /api/status` | 无参数 | HTTP 200，当前 `state.json` 摘要 | 字段名、层级和错误行为保持；新增页面通过 adapter 读取，不要求破坏旧消费者 |
| `GET /` | 无参数 | HTTP 200，中文 HTML 面板 | URL 不变；Phase 2 替换为统一 Dashboard，仍保留服务状态摘要与导航入口 |
| `POST /api/v1/run` | JSON body，含 job 标识；Authorization Bearer | 按现有实现返回成功状态；非法 job/运行中/未认证按现约定返回错误 | 不改变认证方式、job 名称和成功语义；新增统一错误包时须保留旧消费者能解析的状态码 |

兼容性规则：

1. 已存在的 JSON 字段不重命名、不删除、不改变类型；需要新增信息时只追加。
2. 现有 `/api/status` 可以被新 UI 通过服务端 adapter 消费；不强制把 `state.json` 改造成全新结构。
3. 所有变更需用契约测试固定现有端点的状态码和关键字段。

### 4.5 新增端点规格

#### 4.5.1 `GET /api/jobs`

**阶段**：Phase 1  
**用途**：将 `state.json` 归一化为 `/jobs` 页面可直接消费的只读列表。

查询参数：无或 `?job=<name>`（可选）。

响应示例（字段值为示意占位，实际来自状态文件）：

```json
{
  "ok": true,
  "generated_at": "2026-12-17T00:00:00Z",
  "jobs": [
    {
      "name": "documents",
      "source_paths": ["~/Documents"],
      "dest": "/home/xiamingxing/backups/doc-backup/documents/snapshots/<ts>/",
      "schedule": "04:35",
      "keep": 7,
      "last_run": {
        "status": "success",
        "started_at": "2026-12-17T04:35:00Z",
        "finished_at": "2026-12-17T04:36:00Z",
        "snapshot": "<ts>",
        "error": null
      },
      "snapshots": null
    }
  ]
}
```

字段说明：

- `name`：job 标识（`documents` / `ai-history`）。
- `source_paths`：来源路径列表（从配置/状态归一化）。
- `dest`：快照根路径模式（展示用）。
- `schedule` / `keep`：调度与保留策略。
- `last_run`：最近一次运行摘要；缺失时该字段可为 `null`，页面显示 `未知`。
- `snapshots`：Phase 1 为 `null`；Phase 3 可返回与 `/snapshots` 相同结构的摘要，避免页面二次请求。

#### 4.5.2 `GET /api/jobs/<job>/snapshots`

**阶段**：Phase 3  
**用途**：只读查看指定 job 的快照历史，支持未来回滚参考；不删除、不恢复。

路径参数：`job` 必须是已知 job（`documents` / `ai-history`），否则 404。  
查询参数：`limit`、`offset`。

响应示例：

```json
{
  "ok": true,
  "job": "documents",
  "generated_at": "2026-12-17T00:00:00Z",
  "history_available": true,
  "total": 7,
  "limit": 50,
  "offset": 0,
  "snapshots": [
    {
      "ts": "<ts>",
      "path": "/home/xiamingxing/backups/doc-backup/documents/snapshots/<ts>/",
      "status": "success",
      "retention": "kept",
      "source": "state",
      "error": null
    }
  ]
}
```

说明：快照历史由备份任务在成功执行后记录元数据到状态/快照清单，Web 请求不实时 SSH 列举 NAS。若历史尚未生成，返回 `history_available: false` 与空列表，并提供索引/状态说明；不伪造 `keep=7` 以外的记录。

#### 4.5.3 `GET /api/archives`

**阶段**：在建 / Phase 1 接入  
**用途**：查询 NAS 归档索引，服务 `/archives` 页面。

查询参数：

| 参数 | 类型 | 说明 |
|---|---|---|
| `q` | string | 名称/路径/标签的子串搜索；大小写不敏感；最长 200 字符 |
| `category` | string | 分类过滤；值由索引类别驱动 |
| `sort` | string | 白名单：`name`、`size_bytes`、`mtime`；支持 `-` 前缀降序；默认 `-mtime` |
| `limit` | int | 默认 50，范围 1–500 |
| `offset` | int | 默认 0，非负 |

响应示例：

```json
{
  "ok": true,
  "generated_at": "2026-12-17T00:00:00Z",
  "index": {
    "source": "/home/xiamingxing/backups/archive/index.jsonl",
    "updated_at": "2026-12-17T00:00:00Z",
    "entry_count": null,
    "total_bytes": null,
    "freshness": "current"
  },
  "total": 0,
  "limit": 50,
  "offset": 0,
  "items": [
    {
      "id": "derived-or-index-id",
      "name": "example",
      "category": "agent_session",
      "size_bytes": null,
      "mtime": null,
      "path": "relative/path/under/archive",
      "sha256": null,
      "hash_status": "recorded",
      "source": "index.jsonl"
    }
  ]
}
```

字段与约定：

- `items[].id`：索引已有则使用；否则由相对路径确定性派生，保证跨请求稳定。
- `path`：建议返回相对于 NAS 归档根的可展示路径；如需展示完整路径，应通过独立字段或页面说明呈现，不接受客户端传 path 读取任意文件。
- `sha256`：仅返回索引或 `sha256sums.txt` 中已有值；页面加载不触发 `sha256sum` 全量扫描。`hash_status` 可取 `recorded` / `unverified` / `mismatch` / `unknown`，具体由索引与校验任务提供；不足以证明时标 `unknown`。
- `index.freshness`：`current` / `stale` / `unknown`，依据索引更新时间与刷新配置计算；不把过期索引伪装为当前数据。
- 数据源缺失或解析失败：返回 503 `DATA_SOURCE_UNAVAILABLE` 或 200 且 `ok: false`？本规划统一为：服务端无法读取索引时返回 503 统一错误包；部分记录字段缺失时仍返回 200，并在字段中保留 `null`/`unknown`。
- 容量统计：如索引提供 `total_bytes` 则返回；否则为 `null`，页面使用「约 105G（输入口径）」作为说明，不显示伪造的精确值。

#### 4.5.4 `GET /api/models`

**阶段**：在建 / Phase 1 接入  
**用途**：查询模型库存与四层存储健康，服务 `/models` 页面。

查询参数：`q`、`tier`、`node`、`status`、`sort`、`limit`、`offset`；排序白名单建议为 `name`、`size_bytes`、`updated_at`。

响应示例：

```json
{
  "ok": true,
  "generated_at": "2026-12-17T00:00:00Z",
  "summary": {
    "model_count": 63,
    "total_size_display": "895G",
    "tiers": ["cold_nas", "warm_backup", "warm_ready", "hot_local"],
    "health_generated_at": "2026-12-16T00:00:00Z"
  },
  "tiers": [
    {
      "id": "cold_nas",
      "label": "冷备",
      "node": "unit-nas-01",
      "path": "/mnt/@usb/sdb/model-fleet-cold",
      "status": "unknown"
    }
  ],
  "nodes": [
    {
      "id": "unit-mac-02",
      "role": "温备节点",
      "status": "unknown",
      "checked_at": null,
      "summary": null
    }
  ],
  "total": 63,
  "limit": 50,
  "offset": 0,
  "items": [
    {
      "id": "model-id",
      "name": "model-name",
      "size_bytes": null,
      "size_display": null,
      "tier": "cold_nas",
      "nodes": ["unit-nas-01"],
      "path": "/mnt/@usb/sdb/model-fleet-cold/...",
      "status": "unknown",
      "updated_at": null
    }
  ]
}
```

说明：

- `summary.model_count` 和 `summary.total_size_display` 直接对应 SSOT 口径；当前输入口径为 63 个模型、约 895G，不在此处写死为接口返回，由清单解析得到。
- 四层存储映射：`cold_nas`（冷备 NAS）、`warm_backup`（温备 `unit-mac-02`）、`warm_ready`（暖备 `unit-mac-04`）、`hot_local`（热备各机 `~/.lmstudio/models`）。
- `nodes` 与健康摘要来自 `evidence/model-fleet/health-*.json` 的最新可读快照；无快照或字段缺失时状态为 `unknown`，不推断健康。
- `svc:model-fleet` 保持独立，本接口不代理写操作；`verify` 跨机结果以 CLI 或已有健康快照为准。

#### 4.5.5 `GET /api/system`

**阶段**：Phase 1  
**用途**：系统页与总览的只读健康汇总。

响应示例：

```json
{
  "ok": true,
  "generated_at": "2026-12-17T00:00:00Z",
  "service": {
    "name": "doc-backup",
    "bind": "100.68.80.44:18500",
    "vip": "svc:doc-backup",
    "url": "http://doc-backup.starling-lungfish.ts.net/",
    "status": "ok",
    "version": null
  },
  "agents": [
    {
      "name": "com.fleetops.doc-backup-server",
      "scope": "infer-01",
      "status": "unknown",
      "source": "local"
    },
    {
      "name": "com.fleetops.doc-backup-run",
      "scope": "infer-01",
      "status": "unknown",
      "source": "local"
    },
    {
      "name": "com.fleetops.doc-backup-tunnel",
      "scope": "unit-mac-04",
      "status": "unknown",
      "source": "remote-unavailable"
    }
  ],
  "data_sources": [
    {
      "name": "state.json",
      "path": "~/.local/state/doc-backup/state.json",
      "status": "unknown",
      "updated_at": null
    },
    {
      "name": "archive-index",
      "path": "/home/xiamingxing/backups/archive/index.jsonl",
      "status": "unknown",
      "updated_at": null
    },
    {
      "name": "model-ssot",
      "path": "tools/model_fleet/ssot/models-inventory.yaml",
      "status": "unknown",
      "updated_at": null
    }
  ],
  "checks": [
    {
      "id": "service-health",
      "name": "服务存活",
      "status": "ok",
      "message": "服务响应正常",
      "checked_at": "2026-12-17T00:00:00Z"
    }
  ],
  "security": {
    "token_configured": true,
    "public_exposure": false,
    "assets_self_contained": true
  }
}
```

规则：

- `status` 枚举：`ok / degraded / fail / unknown`；整体 `status` 由子检查聚合，但不能用一个 `fail` 掩盖其他可读模块。
- 远端 `unit-mac-04` 隧道状态如不能直接查询，返回 `unknown` 或根据当前 VIP 请求成功标注「路径可达」，并写明证据来源，不伪造 LaunchAgent 运行详情。
- `security.token_configured` 仅布尔值；`public_exposure` 依据配置/证据判断；不确定时返回 `unknown`。
- 所有检查必须带 `source` 或 `checked_at`，否则页面无法判断新鲜度。

### 4.6 错误码与错误响应

新增 API 统一错误结构：

```json
{
  "ok": false,
  "error": {
    "code": "INVALID_QUERY",
    "message": "limit 必须在 1 到 500 之间",
    "request_id": "req-..."
  }
}
```

| HTTP 状态 | 错误码 | 触发条件 | 处理建议 |
|---|---|---|---|
| 400 | `INVALID_QUERY` | `limit`、`offset`、`sort`、`q` 等参数非法 | 页面提示修正过滤条件；记录请求 ID |
| 400 | `INVALID_JSON` | POST body 非合法 JSON 或缺少必要字段 | 客户端修正请求体 |
| 401 | `UNAUTHORIZED` | 写 API 缺失/错误 Bearer token | 返回通用错误，不提示 token 是否存在 |
| 403 | `FORBIDDEN` | 明确策略拒绝（如未来禁用的操作） | 只读页面不应触发 |
| 404 | `NOT_FOUND` / `JOB_NOT_FOUND` | 未知页面路径、未知 job、未知资源 | 页面显示空态/返回导航 |
| 405 | `METHOD_NOT_ALLOWED` | 对只读端点使用写方法 | 返回允许方法说明 |
| 409 | `JOB_ALREADY_RUNNING` | 触发正在运行的备份 job（按现有语义） | 提示等待或稍后重试，不自动重试 |
| 413 | `PAYLOAD_TOO_LARGE` | POST body 超过限制（按实现配置） | 客户端缩减请求体 |
| 429 | `RATE_LIMITED` | Phase 4 启用的写接口限流 | 按响应提示等待；只读请求不因写限流被误伤 |
| 500 | `INTERNAL_ERROR` | 未预期异常 | 页面显示重试与 request_id；服务端记录堆栈但不返回客户端 |
| 503 | `DATA_SOURCE_UNAVAILABLE` | 索引/SSOT/state 不可读或尚未就绪 | 显示降级说明与最小补充需求，不显示伪造数据 |
| 504 | `UPSTREAM_TIMEOUT` | 预留：未来受限上游探测超时 | 返回 UNKNOWN/超时提示，不阻塞其他模块 |

兼容说明：现有 `/api/v1/run` 如使用既有错误格式，Phase 1 保留其既有响应，不为统一包破坏调用方；新增端点必须使用上述错误包。

### 4.7 调用示例

以下示例仅用于文档/运维验证；调用前需在 tailnet 内，且不得把 token 写入脚本历史或日志。

```bash
BASE="http://doc-backup.starling-lungfish.ts.net"

# 存活检查
curl -fsS "$BASE/healthz"

# 归档查询（只读）
curl -fsS "$BASE/api/archives?q=codex&limit=20&offset=0"

# 模型查询（只读）
curl -fsS "$BASE/api/models?tier=cold_nas&limit=20"

# 系统状态（只读）
curl -fsS "$BASE/api/system"

# 触发备份（写操作；需 Bearer token 与人工确认）
curl -fsS -X POST "$BASE/api/v1/run" \
  -H "Authorization: Bearer $(cat ~/.config/fleet-ops/doc-backup-token)" \
  -H "Content-Type: application/json" \
  -d '{"job":"documents"}'
```

---

## 5. UI/UX 规范

### 5.1 视觉方向

产品定位是「tailnet 内部的运维级文件控制台」，不是营销页。视觉目标：高信息密度但不拥挤、状态层级明确、长时间阅读舒适、暗色环境可用、所有交互可用键盘完成。信息优先级为：**状态与异常 > 当前位置与导航 > 统计数字 > 辅助说明**。

### 5.2 设计令牌

#### 颜色

| Token | Light | Dark | 用途 |
|---|---|---|---|
| `--bg` | `#F4F6FA` | `#0B1020` | 页面背景 |
| `--surface` | `#FFFFFF` | `#131B2E` | 卡片、表格、弹层 |
| `--surface-2` | `#EEF2F7` | `#1B2540` | 表头、hover、次级区域 |
| `--border` | `#DDE3EE` | `#2A3652` | 分割线、卡片边框 |
| `--text` | `#182234` | `#E8EDF7` | 主文字 |
| `--text-muted` | `#5F6B80` | `#A2AEC4` | 次要文字、辅助说明 |
| `--primary` | `#2563EB` | `#7AA2FF` | 链接、主按钮（若未来受控开放）、焦点 |
| `--primary-weak` | `#E8F0FF` | `#1B2D52` | 选中态、信息背景 |
| `--success` | `#16794C` | `#4ADE80` | 成功状态 |
| `--warning` | `#B45309` | `#FBBF24` | 降级、过期、待确认 |
| `--danger` | `#B42318` | `#F87171` | 失败、错误 |
| `--info` | `#1D4ED8` | `#93C5FD` | 提示、帮助 |
| `--focus-ring` | `#2563EB` | `#93C5FD` | 键盘焦点环 |

规则：

- 颜色不单独承载语义；状态 pill 必须同时显示文字（`正常 / 降级 / 失败 / 未知`）。
- 正文与背景对比度满足 WCAG AA；状态色在明暗主题中分别校准。
- 不使用渐变大面积装饰；不引入第三套品牌色。

#### 排版

| Token / 规则 | 值 |
|---|---|
| 字体 | `-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif` |
| 等宽字体 | `"SFMono-Regular", Menlo, Monaco, Consolas, "Liberation Mono", monospace` |
| 字号阶梯 | 12 / 13 / 14 / 16 / 18 / 24 / 32 px |
| 行高 | 正文 1.5–1.6；标题 1.25；表格 1.4 |
| 数字 | 统计数字可使用 `font-variant-numeric: tabular-nums`，便于对齐 |
| 字重 | 400 正文、500 强调、600 标题；不滥用 700 |
| 文本截断 | 单行省略必须提供 `title` 或详情；路径可换行或复制完整值 |

#### 间距、圆角、阴影、层次

| Token | 值 | 用途 |
|---|---|---|
| 间距基数 | 4 px | 所有间距为 4 的倍数 |
| 间距档位 | 4 / 8 / 12 / 16 / 24 / 32 / 48 px | 组件内边距、区块间距 |
| 圆角 | 6 / 10 / 14 / 999 px | 表单/标签、卡片、抽屉、pill |
| 阴影 sm | `0 1px 2px rgba(16,24,40,.06)` | 卡片 default |
| 阴影 md | `0 4px 12px rgba(16,24,40,.10)` | 浮层、toast |
| 阴影 lg | `0 16px 40px rgba(16,24,40,.18)` | 抽屉、确认弹窗 |
| 动效 | 120–200 ms ease-out | hover、展开、主题切换；遵守 `prefers-reduced-motion` |
| 布局尺寸 | 侧栏 240 px；顶栏 56 px；内容最大宽度 1440 px | 页面骨架 |

#### 断点

| 断点 | 布局 |
|---|---|
| `>= 1280px` | 固定侧栏 + 多列 KPI + 完整表格 |
| `1024–1279px` | 固定侧栏，卡片可降为两列 |
| `768–1023px` | 侧栏折叠为抽屉，表格允许横向滚动 |
| `< 768px` | 单列卡片、抽屉全屏、表格转卡片或横向滚动，触控目标不小于 44px |

### 5.3 组件清单

| 组件 | 用途 | 必要状态 / 规则 |
|---|---|---|
| `AppShell` | 侧栏、顶栏、主内容、跳转焦点 | 含 skip link、当前导航 aria-current、移动端导航抽屉 |
| `PageHeader` | 页面标题、描述、更新时间、刷新 | 不放大面积营销标题；长标题可换行 |
| `StatCard` | 总览 KPI | 标题、数值、单位、状态色、说明、深链；未知显示 `UNKNOWN` |
| `SearchInput` | 归档/模型/任务搜索 | label 可见、清除按钮、防抖、键盘可达 |
| `FilterBar` | 分类/层/状态过滤 | 可清除全部；移动端折叠 |
| `DataTable` | 归档、模型、节点、快照列表 | `th scope`、排序按钮 aria-sort、空态、行 hover、键盘焦点 |
| `StatusBadge` | 正常/降级/失败/未知 | 颜色 + 文本 + 可选图标；不可只靠颜色 |
| `Tabs` | 概览/明细或分类切换 | 方向键切换，aria-selected |
| `Drawer` | 归档/模型/系统详情 | 焦点陷阱、Esc 关闭、关闭后焦点回到触发元素 |
| `ConfirmDialog` | 未来受控写操作确认及危险操作提示 | 标题、影响说明、目标、取消/确认；默认焦点在取消；Phase 1–3 不在只读页面调用 |
| `Toast` | 复制成功、刷新完成、请求失败 | `aria-live="polite"`；成功/错误可区分；不遮挡导航；超时自动关闭但可手动关闭 |
| `Skeleton` | 加载态 | 与最终结构同形；尊重 reduced motion |
| `EmptyState` | 空结果 / 无权限 / 未配置 | 说明原因与下一步；不以空态冒充错误 |
| `ErrorState` | 数据源失败、网络失败 | 显示可读原因、request_id、重试按钮；不显示堆栈 |
| `Pagination` | 列表分页 | 当前页/总数、上一页/下一页、禁用状态、键盘可达 |
| `CapacityBar` | 存储容量与占比 | 文本百分比 + 进度条；未知显示说明；颜色不单独表意 |
| `CopyValue` | 路径、哈希、URL | 一键复制，失败时 toast；完整值可读 |
| `DetailList` | 详情抽屉键值对 | 长值换行；空值显示 `—` 或 `UNKNOWN` |
| `ThemeToggle` | 明暗主题 | 自动跟随系统 + 手动持久化；按钮有 accessible name |
| `InlineBanner` | 降级/过期/环境提示 | info/warning/error 三态；不遮挡主要操作 |

### 5.4 主题与响应式

- 主题通过 `data-theme="light|dark"` 与 CSS 变量切换；默认读取系统 `prefers-color-scheme`，用户选择保存在 `localStorage`（键名如 `fms-theme`），无闪烁初始化脚本内联且不连接网络。
- 所有颜色、间距、圆角、阴影必须引用 CSS 变量或统一 token，禁止在模板里散落硬编码颜色。
- 桌面端侧栏固定，宽屏内容居中；移动端侧栏改为抽屉，头部保留汉堡按钮与主题切换。
- 表格在窄屏优先允许横向滚动并保持列头可读；关键元数据可转为卡片。禁止页面级横向溢出。
- 抽屉在移动端全屏展示，桌面端右侧 480–560 px 宽；关闭后焦点归还。
- 固定表格列/操作列只使用复制、展开等非破坏性交互。

### 5.5 加载、空、错误、降级态

| 场景 | 视觉与行为 | 示例文案 |
|---|---|---|
| 页面初次加载 | 骨架屏 + 导航可用 | `正在读取归档索引…` |
| 列表空结果 | 空态图标、原因、清除过滤按钮 | `没有匹配的归档。可清除搜索条件后重试。` |
| 索引未生成/不可读 | 降级横幅 + ErrorState，不显示 0 条结果 | `归档索引暂不可用，无法确认归档数量。` |
| 模型健康快照缺失 | 节点/健康区显示 UNKNOWN，模型清单仍可读 | `缺少最新健康快照，节点状态未知。` |
| 网络断开/隧道不可达 | 全页 ErrorState + 重试；保留导航降级提示 | `无法连接文件管理服务。请确认 tailnet 与隧道状态。` |
| API 400 | 字段级/过滤条提示，保留已有输入 | `筛选参数无效，已保留当前结果。` |
| 复制成功 | toast | `已复制路径` |
| 请求失败 | 错误 toast + request_id 可复制 | `刷新失败，请稍后重试（request_id: …）` |

### 5.6 交互反馈与确认规范

- **Toast**：右下角或底部居中（移动端），最多堆叠 3 条；成功 3–4 秒自动关闭，错误需手动关闭或较长展示；不得遮挡导航与表格首行。
- **确认弹窗**：只用于未来受控写操作或需要明确后果的动作。必须包含：动作标题、目标对象（job/路径/模型）、影响范围、是否可回滚、取消与确认按钮；默认焦点在取消；确认按钮需明确文案（如「确认触发 documents 备份」），禁止只写「确定」；不得自动倒计时确认。
- **只读限制**：Phase 1–3 的所有页面不渲染写操作按钮；确认弹窗组件可先作为设计系统资产存在，但不得在只读页面绑定写 API。`POST /api/v1/run` 的调用入口在运维 CLI/文档与受控自动化中。
- **复制**：路径、SHA-256、URL、request_id 均有复制入口；复制失败显示错误 toast。
- **排序/搜索**：输入防抖、URL 同步、请求竞态丢弃旧响应；刷新按钮只重新 GET。

### 5.7 可访问性

- 语义化 HTML：`header`、`nav`、`main`、`section`、`table`、`button`、`dialog`。
- 首个可聚焦元素为「跳到主要内容」skip link；焦点顺序与视觉顺序一致。
- 所有输入有显式 `label`；搜索框不使用 placeholder 代替 label。
- 可见焦点环（2 px 以上对比色）；不通过 `outline: none` 移除焦点。
- 表格列头带 `scope`；排序按钮带 `aria-sort`；状态变化使用 `aria-live`。
- 抽屉/弹窗使用 `role="dialog"`、`aria-modal="true"`、焦点陷阱、Esc 关闭、关闭后恢复焦点。
- 文本对比度达到 AA；状态不只靠颜色；图标提供文字或 `aria-label`。
- 支持 200% 缩放；不固定行高截断文字；移动端触控目标不小于 44 px。
- 尊重 `prefers-reduced-motion`，关闭非必要动画。

### 5.8 资源自包含与安全

- 所有 CSS、JavaScript、SVG 图标随服务同源提供或内联；禁止外部 CDN、远程字体、第三方统计、外部图片、`<iframe>`。
- 若使用同源静态文件，带内容版本或指纹；页面 HTML 不引用不存在的外部资源。
- 建议响应头：
  - `Content-Security-Policy`：`default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'self'; frame-ancestors 'none'`
  - `X-Content-Type-Options: nosniff`
  - `Referrer-Policy: no-referrer`
  - `X-Frame-Options: DENY`（或由 CSP frame-ancestors 覆盖）
- 所有索引/状态内容输出前做 HTML 转义；不使用 `innerHTML` 拼接未清洗的用户/索引数据；优先 `textContent`。
- 不在页面写 token、不在 DOM 中预填 token，不在 `localStorage` 持久化 token。
- 页面不提供任意路径输入读取服务器文件；所有路径展示来自服务端白名单数据源。

---

## 6. 数据模型

### 6.1 `state.json` 逻辑结构

路径：`~/.local/state/doc-backup/state.json`。

以下为逻辑字段规划，用于接口归一化与兼容说明；实际现实现字段名以服务代码为准，新增字段只追加、旧字段保持可读：

```json
{
  "schema_version": 1,
  "updated_at": "2026-12-17T00:00:00Z",
  "jobs": {
    "documents": {
      "source_paths": ["~/Documents"],
      "dest": "/home/xiamingxing/backups/doc-backup/documents/snapshots/<ts>/",
      "schedule": "04:35",
      "keep": 7,
      "last_run": {
        "status": "success",
        "started_at": "2026-12-17T04:35:00Z",
        "finished_at": "2026-12-17T04:36:00Z",
        "snapshot": "<ts>",
        "error": null
      },
      "snapshots": []
    },
    "ai-history": {
      "source_paths": [
        "~/.codex",
        "~/.claude",
        "~/.local/share/opencode",
        "~/.gemini"
      ],
      "dest": "/home/xiamingxing/backups/doc-backup/ai-history/snapshots/<ts>/",
      "schedule": "04:35",
      "keep": 7,
      "last_run": null,
      "snapshots": []
    }
  }
}
```

字段约束：

- `schema_version`：整数；未来结构演进使用，不在 UI 暴露。
- `updated_at`：UTC ISO 8601；用于系统页判断状态新鲜度。
- `jobs.<name>.last_run.status`：`success / failed / running / unknown`；缺失字段按 `unknown` 处理。
- `jobs.<name>.last_run.error`：只保留适合运维摘要的短错误；不得包含 token 或敏感内容。
- `snapshots`：Phase 3 快照历史元数据的可选数组；每项包含 `ts`、`path`、`status`、`source`、`error`；数量按 `keep` 和有限历史控制。
- 兼容性：`/api/status` 可继续按既有结构读取；`/api/jobs` 做字段归一化与缺省值填充。

### 6.2 快照命名与保留策略

| 项目 | 规则 |
|---|---|
| 根路径 | `/home/xiamingxing/backups/doc-backup/<job>/snapshots/` |
| 快照目录 | `<ts>/`，保持现有实现的时间戳命名约定；规划要求 `<ts>` 在目录内可字典序排序，建议统一 UTC 可解析格式，不改变既有已生成目录 |
| 生成方式 | rsync 到 NAS，使用 `--link-dest` 指向上一个快照，实现硬链接增量快照 |
| 备份源 | `documents`：`~/Documents`；`ai-history`：`~/.codex`、`~/.claude`、`~/.local/share/opencode`、`~/.gemini`，其中 sqlite 使用 `.backup` |
| 保留 | `keep=7`；仅在新快照成功且校验通过后按策略清理旧快照；不得删除最新快照或当前运行中快照 |
| 失败处理 | 新备份失败时保留旧快照与上一状态；记录 `last_run.error`；不得把不完整快照展示为可回滚成功快照 |
| 回滚策略 | 回滚是从目标快照恢复数据的人工操作，不在页面执行；恢复前确认目标 `<ts>`、文件范围和可用空间；恢复操作需另行授权与验证 |
| 元数据 | Phase 3 将成功快照摘要写入 `state.json` 的 `snapshots` 或独立快照清单；Web 读取元数据，不实时枚举 NAS 目录 |

### 6.3 归档索引 schema 概要

位置：NAS `/home/xiamingxing/backups/archive/`。

| 文件 | 角色 | 说明 |
|---|---|---|
| `index.jsonl` | 机器可读主索引 | 每行一个 JSON 对象；`/api/archives` 的主要输入 |
| `index.csv` | 派生表格索引 | 便于人工/电子表格查看，不作为页面实时主数据源 |
| `INDEX.md` | 人工阅读索引 | 汇总与导航说明，可重新生成 |
| `sha256sums.txt` | 校验清单 | 记录文件路径与 sha256；用于离线/后台校验，不在页面加载时全量重算 |

`index.jsonl` 单条记录逻辑 schema：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string | 否 | 稳定标识；缺失时由服务端按相对路径确定性派生 |
| `name` | string | 是 | 归档显示名称 |
| `category` | string | 是 | 分类枚举；建议 `codex_session`、`agent_session`、`model_archive`、`workspace_archive`、`other`，最终以索引实际值为准 |
| `size_bytes` | int | 否 | 字节大小；缺失允许为 null，展示时降级 |
| `mtime` | string | 否 | ISO 8601 修改时间 |
| `path` | string | 是 | 归档根下的相对路径；页面展示与复制，不接受反向读取任意路径 |
| `sha256` | string | 否 | 哈希记录；不触发实时计算，缺失为 null |
| `hash_status` | string | 否 | `recorded / unverified / mismatch / unknown`；仅在索引/校验任务有证据时使用 |
| `source` | string | 否 | 来源批次或系统标识 |
| `tags` | array[string] | 否 | 可选标签，用于搜索增强 |
| `notes` | string | 否 | 可选备注 |

索引统计口径：

- 已知输入口径：归档约 105G；其中 codex 会话归档 26G+7.3G、其他 agent 会话归档 8G、模型/工作区归档 64G。页面不得以未测量的精确总和替代索引字段；索引无统计字段时明确标注「容量口径约 105G」。
- 索引入参以 NAS 文件为准；服务端只读，不修改索引文件。
- 索引缺失/损坏/过旧时 API 和 UI 必须呈现 `unknown/stale`，不回退为猜测数量。

### 6.4 模型库存 schema 概要

SSOT 路径：`tools/model_fleet/ssot/models-inventory.yaml`。  
健康快照：`evidence/model-fleet/health-*.json`。

**模型清单逻辑字段**

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema_version` / `version` | string / int | 清单结构版本 |
| `updated_at` | string | 清单最后更新时间（UTC ISO 8601） |
| `models` | array | 模型条目列表 |
| `models[].id` | string | 稳定模型标识 |
| `models[].name` | string | 模型名称 |
| `models[].publisher` / `family` | string | 发布方/系列（以 SSOT 字段为准，可空） |
| `models[].format` | string | 模型格式（如 GGUF/MLX 等，仅按 SSOT 值展示，不在文档虚构） |
| `models[].size_bytes` | int / null | 字节大小；无精确值时为空，展示可用 `size_display` |
| `models[].tier` / `locations[]` | string / array | 所在存储层与节点路径；支持四层定位 |
| `models[].status` | string | `healthy / degraded / unknown / missing`（来自健康快照或清单） |
| `models[].updated_at` | string | 模型条目更新时间 |

**四层存储映射**

| 层级标识 | 中文名称 | 节点 | 路径 |
|---|---|---|---|
| `cold_nas` | 冷备 | NAS | `/mnt/@usb/sdb/model-fleet-cold` |
| `warm_backup` | 温备 | `unit-mac-02` | `/Volumes/SHAREDMODEL/lmstudio` |
| `warm_ready` | 暖备 | `unit-mac-04` | `/Volumes/Model` |
| `hot_local` | 热备 | 各机 | `~/.lmstudio/models` |

**健康快照逻辑字段**

| 字段 | 类型 | 说明 |
|---|---|---|
| `generated_at` | string | 快照生成时间（UTC ISO 8601） |
| `summary` | object | 节点/模型健康汇总；可含总数、正常数、异常数、未知数 |
| `nodes[]` | array | 节点标识、状态、最近检查时间、错误摘要 |
| `checks[]` | array | 检查项与结果；包括可验证的跨机校验结论（若快照提供） |
| `source` | string | 采集来源/工具版本（可选） |

**口径说明**

- SSOT 当前输入口径为 63 个模型、约 895G；页面统计使用字段动态计算/显示，不写死在模板中。
- 健康快照有多个 `health-*.json` 时取最新可读快照；文件名时间戳与 `generated_at` 至少一项可验证，不可用顺序猜测。
- 跨机 `verify` 受 launchd SSH 上下文限制：HTTP 页面不阻塞发起跨机 verify；使用既有健康快照和 CLI `fleet.py verify` 的结果作为证据，没有结果时标 `unknown`。

---

## 7. 运维与安全

### 7.1 运行组件与 LaunchAgents

| 组件 | 位置 | 作用 | 调度/保活 | 日志与状态 |
|---|---|---|---|---|
| `doc-backup` HTTP 服务 | `infer-01` `100.68.80.44:18500` | 页面、API、只读模块聚合与备份控制 | `com.fleetops.doc-backup-server`，KeepAlive | `state.json`、`run.log` |
| 备份任务 | `infer-01` | 执行 `documents` / `ai-history` 备份 | `com.fleetops.doc-backup-run`，每日 04:35 | `state.json`、`run.log` |
| 隧道 | `unit-ops-01`（2026-12-22 起；历史 unit-mac-04） | 将 `svc:doc-backup` 的 `serve` 流量转发到 `infer-01:18500` | `doc-backup-tunnel.service`，systemd 常驻 | `journalctl -u doc-backup-tunnel.service` / LaunchAgent（历史） |
| `tailscale serve` | `unit-ops-01`（2026-12-22 起；历史 unit-mac-04） | 暴露 Tailscale Service `svc:doc-backup` | Tailscale 运行态 | 服务 URL / 注册表 |
| 独立模型服务 | `unit-mac-03` | `svc:model-fleet` 控制面 | 既有服务 | 模型健康快照与仓库 evidence |

运维原则：

- 任何新页面/API 不新增公网端口；继续使用 `svc:doc-backup` 与 `tailscale serve`。
- `unit-mac-04` 的隧道 LaunchAgent 是请求链路关键点；其健康状态在本服务端只能间接观察，需由外部巡检或运维命令补充验证。
- 变更 `config/tailscale-service-registry.toml` 时按 fleet-ops 既有检查流程验证（`make norm` 等服务规范检查），不在本文定义绕行手段。

### 7.2 日志与轮转

- 备份任务持续写入 `run.log`；UI 不放全文日志，`/api/system` 仅返回日志路径/更新时间/摘要检查项（如有）。
- 日志轮转建议：按大小或按日轮转，保留最近若干份；轮转阈值和保留份数写入运行配置，不把未标定的值冒充现状。轮转不得中断 rsync 运行；写文件使用 append + 安全轮转。
- 日志内容必须脱敏：禁止输出 Bearer token、Authorization header、密钥、完整敏感文件内容；job 启动/结束/失败摘要保留时间戳、job 名、状态与错误类别。
- 访问日志（若启用）记录方法、路径、状态码、耗时、request_id；不记录 query 中的敏感值或完整 token。

### 7.3 健康检查与告警

**检查分层**

| 检查 | 触发/频率 | 判定 | 响应 |
|---|---|---|---|
| 存活检查 | `GET /healthz`，由巡检/外部探针周期调用 | HTTP 200 且服务可响应 | 非 200 或超时告警 |
| 深度状态 | `GET /api/system`，页面刷新/巡检 | 聚合检查项；允许 `degraded` 时仍返回 200 并在 body 标明 | 页面展示降级；告警记录具体 check |
| 备份新鲜度 | 依据 `state.json` 最近成功时间 | 计划每日 04:35；建议 26 小时未成功为 warning，更长窗口为 critical（阈值实施时写入配置） | 提醒检查 LaunchAgent、NAS rsync、磁盘空间 |
| 归档索引 | 索引 `updated_at` 与文件可读性 | 缺失/过期显示 `stale/unknown`；索引损坏告警 | 页面降级，不显示空结果 |
| 模型健康 | 最新 `health-*.json` 时间与节点状态 | 过期/异常节点标 `unknown/degraded` | 页面展示；不自动触发跨机写/修复 |
| 隧道与 VIP 可达 | 从 tailnet 客户端/外部探针访问 VIP | 200 但本机正常视为路径可达；VIP 不可达为链路告警 | 检查 `com.fleetops.doc-backup-tunnel` 与 `tailscale serve` |
| 容量 | NAS 及关键存储使用情况（有数据源时） | 配置化 warning/critical 阈值 | 告警并提示清理需人工确认，不自动删 |

**告警原则**

- 告警必须包含：服务名、检查项、状态、证据时间/来源、request_id（如适用）、建议排查入口；不包含 token 或敏感数据。
- 同一故障去重/抑制，避免备份失败同时触发多条重复告警；恢复后发送恢复通知（按 fleet-ops 现有告警链约定接入）。
- 告警阈值不得写死在页面模板；页面只消费检查结果与状态。

### 7.4 安全控制

| 域 | 控制措施 | 验证方式 |
|---|---|---|
| 网络边界 | 仅 tailnet；Tailscale Service `svc:doc-backup`；不启用 Funnel；服务绑定 `100.68.80.44:18500` | 从 tailnet 访问 VIP 200；公网/非 tailnet 不可达 |
| ACL | 仅授权必要用户/节点读取；模型与归档页沿用同一入口；独立 `svc:model-fleet` 保持既有权限 | tailscale ACL 配置审阅与连通性测试 |
| 读接口 | GET 只读；无任意路径参数；不执行 shell 生成响应 | 代码审查 + 单测断言 GET 不写文件/不触发备份 |
| 写接口 | 仅 `POST /api/v1/run`；Bearer token；常量时间比较；job 白名单；人工确认 | 401 测试、非法 job 404/400、日志检查 |
| Token | 文件 `~/.config/fleet-ops/doc-backup-token`，本地权限收紧（建议 `600`）；不出现在仓库、文档、HTML、日志、URL；轮换后重启/重载服务 | 静态扫描、权限检查、响应字段检查 |
| 密钥与明文 | 不把任何密钥、私有 token、私钥写入仓库或页面；models/archives 不展示认证信息 | 仓库扫描与页面检查 |
| HTML/JS 安全 | 输出转义；禁止未清洗 `innerHTML`；CSP 与 nosniff；同源资源 | 模板审查、浏览器控制台/CSP 检查 |
| 请求限制 | 对 POST body 设大小上限；超时；错误 request_id；未来写接口限流 | 404/405/413 单测与压测 |
| 审计 | POST 触发生成审计日志摘要（时间、job、结果、request_id，不含 token） | 日志抽检；Phase 4 落地 |

### 7.5 NAS 写入与模型存储操作边界

- 对 NAS 的写入必须遵循既有约定：**通过 SSH 流式写入（`ssh ... 'cat > ...'`）**，不得在 Web 请求中把整个大文件读入内存，也不得暴露任意写入路径。
- Phase 1–3 的 `/archives`、`/models`、`/system` 页面与其 GET API **不执行任何 NAS 写入**；归档与模型只读展示。
- 未来如增加归档上传/模型同步等写能力，必须：
  1. 单独安全评审与授权；
  2. 使用 token/人工确认；
  3. 以流式传输、大小上限、目标白名单、校验和与失败清理为前置；
  4. 不与只读页面默认耦合。
- 模型操作（同步、迁移、清理）继续由 `tools/model_fleet/` 和独立 `svc:model-fleet` 承担；文件管理服务只展示和深链，不自行复制事实源。

### 7.6 备份、回滚与恢复

| 对象 | 备份/回滚方式 | 要求 |
|---|---|---|
| 服务代码与配置 | 部署前保留上一可运行版本；变更按 fleet-ops 既有流程验证；失败可切回上一版本 | 不改变现有备份目录布局和 LaunchAgent 标签 |
| 运行状态 | `state.json` 只追加兼容字段；升级前备份现有状态文件 | 新代码必须能读取旧状态；解析失败显示 `unknown` 而非覆盖 |
| 备份数据 | NAS 快照保留 `keep=7`；回滚参考旧 `<ts>` 快照 | 恢复为人工操作，先确认目标快照与空间；不在页面触发 |
| 归档索引 | 原始索引文件只读；异常时保留文件并报告，不自动重建覆盖 | 重建索引应按既有归档流程另行执行并核对 `sha256sums.txt` |
| 模型库存 | SSOT 与健康快照按现有流程维护 | 文件管理服务不自动写 SSOT |

回滚验证：回退后至少验证 `/healthz`、`/api/status`、`/`、`/api/archives`、`/api/models`、`/api/system` 的状态码与关键字段，执行 `make norm`，并从 tailnet 访问 VIP。

### 7.7 容量治理

- 归档根：`/home/xiamingxing/backups/` 下已有 `archive/`、`doc-backup/`、`monitoring/`、`office/`；容量页面分别展示，不假定四者共享同一增长模型。
- 已知容量：归档约 105G；模型库存约 895G，分布于四层存储；备份快照保留 `keep=7`。
- 治理规则：
  - 任何自动清理/保留缩容不在本规划内；容量告警只提示，删除需人工确认、单独执行并校验。
  - 避免重复文件：归档索引只读，不复制到服务本地；服务端仅缓存解析后的轻量结构。
  - 100G+ 校验任务离线/后台执行，不进入页面请求路径；按需分批、记录进度和失败项。
  - 模型四层存储容量和同步状态由模型管理流程负责；模型库页面只读展示。

### 7.8 部署与验证流程（规划）

1. 变更前检查：现有服务 `/healthz` 200、VIP 可达、`/api/status` 可解析。
2. 按 fleet-ops 既有流程准备变更与回滚点；不改变 LaunchAgent 标签和 NAS 快照布局。
3. 部署服务端（含同源静态资源）后重启 `com.fleetops.doc-backup-server`（由既有流程执行），必要时重载 `com.fleetops.doc-backup-run`。
4. 冒烟：tailnet 内访问五个页面与 API，检查状态码、JSON 字段、`make norm`、单测、无 token 泄露。
5. 故障回滚：按 7.6 执行；确认旧版本可启动、旧状态可读、GET 无副作用。

---

## 8. 分阶段落地计划

### 8.1 阶段总览

| 阶段 | 主题 | 主要产物 | 依赖 | 退出条件 |
|---|---|---|---|---|
| 在建 / 前置 | 归档与模型读取 | `/archives`、`/api/archives`、`/models`、`/api/models` + 索引/SSOT 解析 | coder 并行实现 | 接口可返回数据；字段可按本规划 adapter 对齐 |
| Phase 1 | 整合现有能力 | 五个路由、只读 API、jobs/archives/models/system 模块、兼容层 | 在建接口 + `state.json` + LaunchAgents | curl/单测/`make norm`/VIP 全部通过 |
| Phase 2 | 统一设计系统与总览 | 设计令牌、AppShell、Dashboard、组件与状态规范 | Phase 1 API 稳定 | 五页统一 UI、明暗主题、响应式、无外部 CDN 验收 |
| Phase 3 | 文件浏览/检索增强与快照历史 | 归档分页/排序/详情、job 快照历史、索引缓存 | Phase 1/2、状态历史元数据 | 搜索/过滤/分页/快照历史可验证且不重算大哈希 |
| Phase 4 | 运维自动化与高级能力 | 健康检查/告警、容量治理、审计、后台校验、运维文档 | Phase 1–3 稳定 | 可观测、可审计、可回滚，验收命令与演练通过 |

### 8.2 在建前置工作（Phase 1 输入）

由 coder 并行实现的能力按以下状态纳入：

- `/archives` 与 `/api/archives`：读取 NAS `/home/xiamingxing/backups/archive/` 索引（`index.jsonl` 等），服务归档页面。
- `/models` 与 `/api/models`：读取 `tools/model_fleet/` 的 SSOT `ssot/models-inventory.yaml`（63 模型 / 895G）和 `evidence/model-fleet/health-*.json`，展示四层存储与节点健康。
- 现有备份服务、LaunchAgents、token 文件、NAS 路径保持不动。
- 前置验收：先确认的接口字段与页面需求一致；如字段命名不同，通过服务端 adapter 对齐，不直接修改 NAS 索引或模型 SSOT。

### 8.3 Phase 1：整合现有 archives / models / system 页面

**目标**：把分散能力接入统一入口，先实现可靠只读，不改变设计系统与写入边界。

**任务**

1. 建立模块边界与路由：`/`、`/jobs`、`/archives`、`/models`、`/system`。
2. 实现 `GET /api/jobs`（从 `state.json` 归一化）、`GET /api/system`；接入在建 `/api/archives`、`/api/models`。
3. 保留 `/healthz`、`/api/status`、`/api/v1/run` 兼容；页面只读，写入口仅在 API/CLI。
4. 为归档/模型查询做参数校验、分页、错误包与数据源不可用处理。
5. 建立基础模板与同源资源；先不做复杂视觉升级（Phase 2 完成设计系统）。
6. 增加单元测试：路由、参数校验、token 401、数据源缺失、GET 无副作用、HTML 转义。
7. 验证 `make norm` 并确保服务规范检查通过。

**验收标准（可验证）**

- [x] `curl -fsS http://doc-backup.starling-lungfish.ts.net/healthz` 返回 HTTP 200。
- [x] `curl -fsS .../api/status` 返回 HTTP 200，现有字段不变（契约测试锁定）。
- [x] `curl -fsS .../api/jobs` 返回 HTTP 200，包含 `ok`、`generated_at`、`jobs`；包含 `documents`、`ai-history` 两个 job，缺失状态字段时归一化为 `unknown`/`null`。
- [x] `curl -fsS .../api/system` 返回 HTTP 200，包含 `ok`、`generated_at`、`service`、`agents`、`data_sources`、`checks` 中至少规定字段；未采集到的项为 `unknown`，不伪造。
- [x] `curl -fsS .../api/archives?q=codex&limit=10` 返回 HTTP 200，包含 `ok`、`generated_at`、`index`、`total`、`limit`、`offset`、`items`；索引不存在时返回 503 统一错误而非空列表。
- [x] `curl -fsS .../api/models?limit=10` 返回 HTTP 200，包含 `ok`、`summary`、`tiers`、`nodes`、`total`、`items`；模型数与 SSOT 当前条数一致（当前口径 63），健康缺失时状态为 `unknown`。
- [x] `curl -s .../api/archives?limit=0` 返回 400，`error.code` 为 `INVALID_QUERY`；非法 `sort`、非法 `offset` 同理。
- [x] 五个页面 `/`、`/jobs`、`/archives`、`/models`、`/system` 在 tailnet 内均返回 HTTP 200 HTML，且不包含 token 或外部 CDN 地址。
- [x] `POST /api/v1/run` 无 Bearer token 返回 401；有合法 token 时保持现有成功语义（测试使用隔离/不产生生产副作用的方式，避免误触发真实备份）。
- [x] GET 页面与 API 的单元测试断言没有任何写 `state.json`、NAS、模型目录的调用。
- [x] 新增模块单元测试全部通过；按仓内约定执行测试入口。
- [x] `make norm` 退出码 0。
- [ ] 从 tailnet 客户端访问 VIP，五个页面和上述 API 均可达；公网/非 tailnet 不可达。

### 8.4 Phase 2：统一设计系统与总览 Dashboard

**目标**：完成商业产品级 UI 基线，把五个页面统一在同一 AppShell 与设计令牌下，并让 `/` 成为真正的总览。

**任务**

1. 落地 5.2–5.3 设计令牌和组件：AppShell、PageHeader、StatCard、StatusBadge、DataTable、Drawer、Toast、Skeleton、Empty/ErrorState、Pagination、ThemeToggle。
2. `/` 改为聚合 Dashboard：服务、两个备份 job、归档摘要、模型库存与节点健康、系统检查；数据来自既有只读 API，支持部分模块降级。
3. 改造 `/jobs`、`/archives`、`/models`、`/system` 使用统一组件与状态。
4. 实现明暗主题（系统默认 + 本地持久化）、响应式断点与移动端导航。
5. 实现同源 CSP/安全头；移除/禁止所有外部资源引用。
6. 增加模板/静态资源测试：导航标签、无外部 URL、HTML 转义、无 JS 时首屏可读。

**验收标准**

- [x] `curl -fsS .../` 返回 HTTP 200 HTML，包含五个导航入口（`总览`、`备份任务`、`归档库`、`模型库`、`系统`）及当前时间/更新时间。
- [x] `/` 聚合显示：服务状态、两个 job 摘要、归档摘要（约 105G 口径说明或索引统计）、模型摘要（当前口径 63 / 约 895G 或动态 SSOT 值）、健康检查区。
- [x] 五个页面的 HTML 中无外部 `http://`/`https://` 资源引用（除文档中展示的自身 tailnet URL 外）；页面样式和脚本全部同源或内联。
- [x] 明暗主题切换后 `data-theme` 改变且刷新保持；系统主题默认生效。
- [ ] 在 1280、1024、768、375 px 视口无页面级横向溢出；移动端导航可打开/关闭。
- [x] 加载、空、错误、数据源不可用、部分降级五种状态均有对应 DOM/样式；错误态显示可重试按钮与 request_id。
- [x] 所有交互均可键盘操作：Tab 顺序、焦点可见、Esc 关闭抽屉、返回焦点正确。
- [x] 页面无 `token` 值、"Bearer " 明文或密钥字段泄漏；CSP 响应头存在。
- [x] `make norm` 退出码 0；单元测试通过；VIP 访问 `/` 返回 200。

### 8.5 Phase 3：文件浏览、检索增强与快照历史

**目标**：让归档与备份从「状态可见」升级为「可定位」，且不对 100G+ 数据做昂贵的实时扫描。

**任务**

1. `/archives`：服务端搜索、分类筛选、排序白名单、分页与索引缓存；详情抽屉；索引新鲜度提示；不触发 sha256 重算。
2. `/models`：增强 `q`、`tier`、`node`、`status` 过滤、模型详情、四层容量摘要；健康快照过期提示。
3. `/jobs`：实现 `GET /api/jobs/<job>/snapshots` 与快照历史表；备份成功后写入快照元数据到状态/快照清单，Web 请求不实时 SSH 列举 NAS。
4. 页面 URL 状态同步（`q`、`category`/`tier`、`sort`、`page`）、竞态保护与空结果区分。
5. 增加 fixture 单测：分页不重不漏、过滤正确、非法参数 400、未知 job 404、快照倒序、无哈希重算调用。

**验收标准**

- [x] `/archives` 页面通过 `?q=`、`category`、`sort`、`page` 刷新后状态保持；结果表分页与 API 的 `total/limit/offset` 一致。
- [x] 对测试 fixture 连续翻页无重复、无遗漏；非法 `sort` 或 `limit` 返回 400 `INVALID_QUERY`，页面显示可读错误。
- [x] 打开归档详情可看到路径、分类、大小、mtime、sha256（索引有则显示，无则 `unknown`），不发起全量哈希扫描。
- [x] `/api/jobs/documents/snapshots` 与 `/api/jobs/ai-history/snapshots` 返回 HTTP 200，按时间倒序，字段包含 `ts`、`path`、`status`；未知 job 返回 404 `JOB_NOT_FOUND`。
- [x] 状态历史缺失时返回 `history_available: false` 且不伪造快照；页面显示明确空态。
- [x] 归档索引文件不存在/不可读时返回 503，页面不显示「0 条归档」冒充成功。
- [x] 模型页筛选与 URL 同步；无健康快照时节点状态显示 `unknown`。
- [x] 单元测试覆盖上述分支；`make norm` 退出码 0；VIP 访问 `/archives`、`/models`、`/jobs` 及对应 API 均返回 200。

### 8.6 Phase 4：运维自动化与更高级能力

**目标**：从「可读」提升到「可观测、可审计、可预警、可验证」，同时继续保持写操作最小化。

**候选范围**

1. 系统检查深化：备份新鲜度、索引新鲜度、隧道可达性、容量趋势、模型健康过期；输出统一 `checks` 与告警摘要。
2. 审计日志：`POST /api/v1/run` 记录时间、job、结果、request_id（不含 token），支持运维查询。
3. 后台一致性校验：按需/分批校验 `sha256sums.txt`，流式读取文件，输出进度与失败项；不阻塞 HTTP 请求，不自动修复/删除。
4. 容量治理报表：NAS 根目录、归档、备份快照、模型四层容量摘要；阈值配置化，清理仍需人工确认。
5. 模型库与 `svc:model-fleet` 的关系收口：明确「展示深链」与「控制面职责」边界；跨机 verify 仍使用 CLI 或健康快照，不在 Web 同步探测。
6. 运维文档与演练：更新 runbook、故障回滚演练、token 轮换流程；页面与 API 的契约测试固化。

**验收标准**

- [x] `GET /api/system` 增加结构化检查列表（至少覆盖备份新鲜度、归档索引、模型健康、容量/服务项），每项含 `id`、`status`、`message`、`checked_at`、`source`；无证据项为 `unknown`。
- [ ] 用 fixture 模拟备份超时、索引缺失、模型快照过期，页面分别显示 `warn/fail/unknown`，不把 `unknown` 当成功。
- [x] `POST /api/v1/run` 审计记录包含 job、时间、结果、request_id，响应和日志中无 token 明文；401 请求不产生业务成功记录。
- [x] 后台校验任务支持分批/可中断，不将 100G+ 文件读入内存；HTTP API 在索引缓存就绪时不执行全量哈希。
- [x] 容量页显示 `/home/xiamingxing/backups/` 下已知根目录摘要与四层模型存储摘要；数据缺失显示 `unknown`。
- [x] 恢复/清理等写操作不进入默认页面；任何未来写接口均有 token、确认、路径白名单与回滚说明（若尚未实施，明确标记为非目标/未开放）。
- [ ] 运维演练记录一次只读验收与一次故障回滚验证；无未记录的操作。
- [x] 全部相关单测通过；`make norm` 退出码 0；tailnet VIP 访问全部页面/API 返回预期状态码。

---

## 9. 风险、边界与未决事项

### 9.1 风险与边界

| 编号 | 风险 / 边界 | 影响 | 缓解措施 | 状态 |
|---|---|---|---|---|
| R1 | 跨机 verify 受 launchd SSH 上下文限制；HTTP 服务在 launchd 进程内无法像交互式 SSH 那样执行跨机校验 | 模型节点实时校验可能全部 missing/unknown，页面显示不准确 | 页面读取已有健康快照；跨机校验使用 CLI `fleet.py verify`；缺失证据标 `unknown`，不把 HTTP 探测失败当作节点故障 | 已确认限制 / 设计规避 |
| R2 | NAS 写入必须走 SSH `cat` 流式路径 | 直接在 Web 请求中读入大文件会内存暴涨；任意路径写入会带来安全问题 | Phase 1–3 只读，不做 NAS 写操作；未来写能力必须流式、白名单、token + 确认 + 校验和 | 边界 |
| R3 | 100G+ 索引/归档全量 sha256 耗时，可能阻塞页面或消耗 NAS IO | 页面首屏超时、CPU/网络压力 | 索引随附 `sha256sums.txt`；页面请求不重算；后台/离线分批校验并缓存结果；失败或未校验标 `unknown` | 边界 |
| R4 | 隧道在 `unit-ops-01`（2026-12-22 起；历史 unit-mac-04），服务端无法直接读取远端详情；链路为请求单点 | 隧道异常时页面不可达或只能看到间接状态 | `doc-backup-tunnel.service` KeepAlive（systemd）；外部巡检访问 VIP；系统页明确区分「通过请求路径可达」与「远端未知」 | 已确认架构（2026-12-22 更新） |
| R5 | `svc:model-fleet` 独立运行在 `unit-mac-03`，模型事实源与展示页存在跨服务边界 | 两个入口状态不一致或重复建设 | 模型页面只读 SSOT/健康快照，控制操作深链到既有服务；不复制第二份模型清单 | 边界 |
| R6 | 只读页面禁止写操作，但运维有触发备份需求 | 误把 POST 按钮放进页面造成误触发或 token 泄露 | 页面只读；`POST /api/v1/run` 仅通过 token API/CLI；确认弹窗组件仅用于未来受控操作，默认不绑定只读页面 | 边界 |
| R7 | 归档/模型索引中的文件名、路径、备注可能含特殊字符或敏感文本 | HTML 注入、日志泄露或隐私暴露 | 输出 HTML 转义；同源 CSP；不执行索引内容；tailnet ACL；不记录敏感全文 | 设计约束 |
| R8 | 索引或健康快照过期/缺失 | 用户把旧数据当现状 | API 返回 `freshness/stale/unknown` 与 `unknown`；页面显示更新时间与降级横幅；不以 0 条或绿色冒充正常 | 设计约束 |
| R9 | Token 文件为本地明文文件，存在本机读取或轮换风险 | 未授权触发备份 | 文件权限收紧（建议 `600`），不进入仓库/日志/页面；支持人工轮换；Phase 4 评估更安全存储；保持最小权限 | 待加固 |
| R10 | `state.json` 现有结构与规划结构可能存在字段差异 | 页面/API 解析失败或破坏旧消费者 | adapter 兼容；字段只追加；旧 `/api/status` 保持；新增字段有默认值；单元测试锁定兼容 | 待验证 |
| R11 | 归档索引 schema 由在建实现落盘，可能与本文建议字段不同 | API 字段映射不一致 | Phase 1 前先对齐 schema；服务端 adapter 映射；不改写 NAS 索引；用 fixture 验证 | 未决 / Phase 1 前置 |
| R12 | `tailscale serve` / Live Tunnel 配置变更影响入口 | VIP 不可达 | 变更后按注册表和验收流程检查；保留现有 `svc:doc-backup`；不新增 Funnel | 变更控制 |

### 9.2 未决事项

| 编号 | 待决问题 | 当前建议 / 默认方案 | 决策人 | 阻塞阶段 |
|---|---|---|---|---|
| Q1 | 归档 API 是否返回 NAS 绝对路径？ | 默认返回相对路径 + 展示来源根；详情页可复制完整路径，但仅 tailnet 可见。需要在 Phase 1 与 coder 对齐 index schema | 安全 + 工程 | Phase 1 |
| Q2 | 归档详情是否展示完整 SHA-256？ | 默认展示截断值 + 复制完整值；完整性状态以 `sha256sums.txt`/校验任务为准，不在页面实时计算 | 工程 | Phase 3 |
| Q3 | 模型页是否直接代理 `svc:model-fleet`？ | Phase 1–3 不代理，只读 SSOT/健康快照 + 深链；避免复制职责与复杂鉴权 | 产品 + 工程 | Phase 1 |
| Q4 | 是否允许从页面下载归档文件？ | 默认不允许；不在本规划范围。如后续提出需求，需单独评审隐私、路径穿越、大文件流式与带宽 | 产品 + 安全 | 未定 |
| Q5 | 是否增加 Phase 4 之外的恢复/清理/写入界面？ | 默认不增加；任何写界面必须经过独立门禁、token 与确认弹窗评审 | 产品 + 工程 + 安全 | 未定 |
| Q6 | 容量告警阈值与日志轮转参数具体取值 | 在实施时写入配置并由运维评审；本文只给机制，不虚构当前阈值 | 运维 | Phase 4 |
| Q7 | 模型 SSOT 与健康快照的字段命名最终标准 | 以 `tools/model_fleet/ssot/models-inventory.yaml` 和 `evidence/model-fleet/health-*.json` 实际字段为准，API adapter 做归一化 | 工程 | Phase 1 |
| Q8 | 快照历史元数据存放方式（扩展 `state.json` 或独立清单） | 优先扩展兼容字段或独立只读清单，均不改动现有快照目录结构；Web 请求读取元数据，不实时列举 NAS | 工程 | Phase 3 |

**未勾选项原因（2026-12-18 台账复核，如实保留未勾）**

- Phase 1 最后一项（tailnet 可达 + 公网/非 tailnet 不可达）：tailnet VIP 五页与 API 已实测返回 200；公网/非 tailnet 不可达未在本轮复测，整项保持未勾。
- Phase 2 视口项（1280、1024、768、375 px 无横向溢出）：响应式断点与移动端导航已实现并有静态标记/样式；但 4 个视口逐一无溢出未做真实浏览器实测，整项保持未勾。
- Phase 4 备份超时 fixture 项：fixture 实测语义为备份陈旧→`degraded`（页面 warn）、索引缺失→`unknown`（非 fail）、模型快照过期→`degraded`（warn），与规划措辞 warn/fail/unknown 不完全一致，保持未勾（如需验收需先修订措辞或实现状态映射）。
- Phase 4 运维演练项：未记录一次完整只能读验收与一次故障回滚验证，保持未勾。

### 9.3 明确不做的事

- 不把 NAS 写入、模型同步、模型清理、跨机 verify 执行放进只读页面。
- 不在页面中嵌入任何 token、密钥、私有凭据或外部 CDN。
- 不在没有证据时把 `未检查` 写成 `正常`，不编造归档/模型/容量数字。
- 不绕过 Tailscale ACL，不启用公网暴露，不引入第二个对外入口。
- 不改变现有备份 job 名称、NAS 快照根路径与 LaunchAgent 标签。

---

## 10. 附录：参考文件路径清单

### 10.1 仓库内路径（fleet-ops）

| 路径 | 角色 | 状态 |
|---|---|---|
| `/Users/xiamingxing/Project/fleet-ops/hosts/infer-01/bin/doc-backup` | 现有 `doc-backup` 服务入口 | 已确认存在 |
| `/Users/xiamingxing/Project/fleet-ops/config/tailscale-service-registry.toml` | Tailscale Service 注册表（`svc:doc-backup`、`svc:model-fleet`） | 已确认存在 |
| `/Users/xiamingxing/Project/fleet-ops/tools/model_fleet/` | 模型舰队工具与健康/同步代码 | 已确认存在 |
| `/Users/xiamingxing/Project/fleet-ops/tools/model_fleet/ssot/models-inventory.yaml` | 模型 SSOT 清单（63 模型 / 895G 口径） | 已确认存在 |
| `/Users/xiamingxing/Project/fleet-ops/evidence/model-fleet/health-*.json` | 模型节点健康快照 | 已确认存在（`health-<timestamp>.json`） |
| `/Users/xiamingxing/Project/fleet-ops/Makefile` | 测试、`make norm` 等服务规范入口 | 已确认存在 |
| `/Users/xiamingxing/Project/fleet-ops/docs/` | 规划、runbook、安全与架构文档目录 | 已确认存在 |
| `/Users/xiamingxing/Project/fleet-ops/docs/PLAN-2026-12-17-file-management-service.md` | 本文档 | 新建 |

### 10.2 规划中的仓库内模块（尚未落盘）

| 路径 | 用途 | 状态 |
|---|---|---|
| `hosts/infer-01/lib/doc_backup/server.py` | HTTP 路由、请求解析、响应封装 | 规划 |
| `hosts/infer-01/lib/doc_backup/auth.py` | Bearer token 校验 | 规划 |
| `hosts/infer-01/lib/doc_backup/modules/jobs.py` | 备份任务只读视图 | 规划 |
| `hosts/infer-01/lib/doc_backup/modules/archives.py` | 归档索引查询模块 | 规划 |
| `hosts/infer-01/lib/doc_backup/modules/models.py` | 模型库存/健康只读模块 | 规划 |
| `hosts/infer-01/lib/doc_backup/modules/system.py` | 系统健康与检查汇总 | 规划 |
| `hosts/infer-01/lib/doc_backup/web/templates/` | 服务端渲染模板 | 规划 |
| `hosts/infer-01/lib/doc_backup/web/static/` | 同源自包含 CSS/JS/SVG | 规划 |

### 10.3 运行时与远端路径

| 路径 / 标识 | 说明 | 状态 |
|---|---|---|
| `http://doc-backup.starling-lungfish.ts.net/` | Tailscale Service `svc:doc-backup` 入口 | 已确认 |
| `100.68.80.44:18500` | `infer-01` 上 `doc-backup` 监听地址 | 已确认 |
| `com.fleetops.doc-backup-server` | 服务 KeepAlive LaunchAgent（`infer-01`） | 已确认 |
| `com.fleetops.doc-backup-run` | 每日 04:35 备份 LaunchAgent（`infer-01`） | 已确认 |
| `doc-backup-tunnel.service` | 隧道常驻（`unit-ops-01`，systemd；2026-12-22 起） | 已确认 |
| `~/.local/state/doc-backup/state.json` | 备份状态文件 | 已确认 |
| `run.log` | 服务运行日志（按部署与状态目录约定） | 已确认存在 |
| `~/.config/fleet-ops/doc-backup-token` | 写 API Bearer token 文件 | 已确认 |
| `/home/xiamingxing/backups/` | NAS 备份根目录；含 `archive/`、`doc-backup/`、`monitoring/`、`office/` | 已确认 |
| `/home/xiamingxing/backups/archive/` | 归档根目录（约 105G 口径） | 已确认 |
| `archive/index.jsonl` | 归档机器可读主索引 | 已确认 |
| `archive/index.csv` | 归档派生表格索引 | 已确认 |
| `archive/INDEX.md` | 归档人工索引 | 已确认 |
| `archive/sha256sums.txt` | 归档校验清单 | 已确认 |
| `/home/xiamingxing/backups/doc-backup/<job>/snapshots/<ts>/` | 备份快照路径；`documents` / `ai-history` | 已确认 |
| `/mnt/@usb/sdb/model-fleet-cold` | 模型冷备 NAS 路径 | 已确认 |
| `/Volumes/SHAREDMODEL/lmstudio` | 模型温备路径（`unit-mac-02`） | 已确认 |
| `/Volumes/Model` | 模型暖备路径（`unit-mac-04`） | 已确认 |
| `~/.lmstudio/models` | 模型热备路径（各机） | 已确认 |
| `unit-nas-01:18730` / `dest_lan` | rsync daemon 与 LAN 目标约定 | 已确认 |
| `svc:model-fleet`（`unit-mac-03`） | 独立模型控制面 API 服务 | 已确认 |

### 10.4 相关既有文档

| 文档 | 说明 |
|---|---|
| `docs/SECURITY.md` | 仓库安全基线参考 |
| `docs/NETWORK-ARCHITECTURE.md` / `docs/ARCHITECTURE-V7.0-SERVICE-GOVERNANCE.md` | 网络与服务治理背景参考 |
| `docs/OPS-HUB-RUNBOOK.md` | 运维与故障处理入口参考 |
| `docs/RUNBOOK-troubleshooting.md` | 通用排障参考 |

> 附录中未列出的远端文件路径（如 LaunchAgent plist 的绝对文件位置）未在本文事实输入中给出，实施时以对应机器的既有部署与运维记录为准，不在本文推测。

---

### 文档变更记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-12-17 | v0.1 | 初版规划：现状评估、架构、信息架构、API、UI/UX、数据模型、运维安全、Phase 1–4 验收与风险附录 |
## 11. 2026-12-22 实施订正（doc-backup 迁移 + 注册收口）

> 本节为追加记录，不改写上文历史规划口径；上文“unit-mac-04 serve/tunnel”描述保留为 2026-12-17 现状。

### 11.1 实际落地（已实测）

- **后端（不变）**：MBP `infer-01`（`100.68.80.44`）`doc-backup` 监听 `18500`，源目录仍为 `~/Documents`、`~/.codex` 等；备份数据落 NAS `/home/xiamingxing/backups/doc-backup/{documents,ai-history}`（NAS 仅存储，不承载服务）。
- **服务入口（已迁移）**：`svc:doc-backup` 由 `fleet-svc-b` 迁至 `unit-ops-01`（`100.111.221.105`）。
  - `unit-ops-01`：`/etc/systemd/system/doc-backup-tunnel.service`（enabled+active）执行  
    `ssh -N -T ... -i /home/ops/.ssh/id_ed25519_standby -L 127.0.0.1:18500:100.68.80.44:18500 xiamingxing@100.68.80.44`
  - `tailscale serve --service=svc:doc-backup --http=80 http://127.0.0.1:18500`（已生效）
  - 实测：ops-01 本地 `127.0.0.1:18500=200`，VIP `http://doc-backup.starling-lungfish.ts.net/`=200。
- **旧宿主收尾**：`fleet-svc-b` 已 `tailscale serve clear svc:doc-backup`，`doc-backup-tunnel.service` stop+disable（unit 文件保留可回滚）；`fleet-svc-a` 保留 disabled 热备 tunnel unit+key（已验证可 SSH 到 MBP）。

### 11.2 本次排障与前置修复（已落地）

- **Tailscale ACL**：grant25/28 补 `tag:ops`（允许 ops-01 到 MBP tcp/22 及 18500 相关），ACL POST 200 生效；另已补 `tag:genesis-svc` SSH/icmp 规则（fleet-svc-a/b、genesis-obs-01 管理）。
- **ops-01 -> MBP 不通根因**：`unit-ops-01` 的 `tailscaled` 受 `/etc/systemd/system/tailscaled.service.d/10-controlplane-proxy.conf` 代理影响，代理对 DERP CONNECT 返回 403，导致 ops-01 到 MBP（DERP 路径）不可达。已备份为 `10-controlplane-proxy.conf.bak-20261222-202521-mbp-derp`，改为无代理 drop-in 并重启 `tailscaled`（可回滚）。修后 ops-01 可 ping/SSH MBP。
- **SSH 收口**：`fleet-svc-a`/`fleet-svc-b` 密钥 SSH OK；`genesis-obs-01` 直连 SSH 已恢复（本机 pubkey 写入 `/root/.ssh/authorized_keys`）；备选管理路径 `unit-mac-03 -> 285H-01 -> pct exec 100`。

### 11.3 注册/文档同步

- `fleet-ops/config/tailscale-service-registry.toml`（本地 + ops-01 `/home/ops/Project/fleet-ops/config/tailscale-service-registry.toml` + `/home/ops/.local/lib/fleet-ops-selfheal/config/tailscale-service-registry.toml`）已同步更新：
  - `doc-backup` → `unit-ops-01/100.111.221.105`
  - `cockpit` 漂移订正 → `home-mac-01`（serve 实际）
  - `magpie-control-01`（svc:magpie）补 serve_target/manage，订正 serve
  - `lm-studio`（svc:lm-studio）订正为 `home-mac-01` serve 实际宿主
  - `kos`（svc:kos）订正为 `home-mac-01` serve 实际宿主（mac-04 仍有疑似重复进程，未动）
  - `genesis-metrics-exporter` 订正为 `unit-ops-01` node_exporter+serve

### 11.4 约束与待办

- **未执行**：doc-backup 不放 NAS（NAS 无 tailscale，且到 MBP 18500/22 不通）；未做监控栈盲切（obs-01 vs u04 双栈漂移待拍板）；`compute-i9-01` 暂不可开机；`home-mac-02` 退休离线不动。
- **安全**：TS API key 曾在聊天暴露，未落盘/未入仓，需立即轮换/吊销。
- **后续**：若要彻底去 Mac 侧单点，可在确认 ops-01->MBP 稳定后保留 ops-01 方案；并评估 MBP 侧 tunnel 常驻化/LaunchDaemon（仅文档/方案层，本次未改）。
