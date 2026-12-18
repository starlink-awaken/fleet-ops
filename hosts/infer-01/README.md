# hosts/infer-01 — doc-backup 通用文档备份服务

本机 infer-01（随身 MacBook Pro，tailnet IP `100.68.80.44`）是 `doc-backup` 后端与执行者；
tailnet 服务 `svc:doc-backup` 由 tagged service host `unit-mac-04`（`100.106.3.109`）
`tailscale serve --service=svc:doc-backup --bg --http=80 http://127.0.0.1:18500` 对外代理。

服务端 `[server] bind = "100.68.80.44"`：只监听本机 tailnet IPv4，不监听 LAN/0.0.0.0；
这样 service host `unit-mac-04` 能经 tailnet 反代到 `100.68.80.44:18500`，同时不把端口暴露到局域网。

> 反代路径（2026-12-17 订正 · 属主裁定 P2）：mac04 的 `tailscale serve` 远程 dial
> `100.68.80.44:18500` 时源地址会落到 LAN IP（`192.168.77.204`）而非 utun0，导致 TCP 卡在
> `SYN_SENT`，因此走 SSH 隧道。**2026-12-17 起隧道改由 mac04 侧常驻守护；同日再迁系统域
> LaunchDaemon（开机无人登录即自启）**：
> unit-mac-04 系统域 LaunchDaemon `com.fleetops.doc-backup-tunnel`
> （`/Library/LaunchDaemons/com.fleetops.doc-backup-tunnel.plist`，模板
> `hosts/unit-mac-04/launchd-daemon/com.fleetops.doc-backup-tunnel.plist.tmpl`，
> 安装脚本 `scripts/install_unit_mac04_doc_backup_tunnel.sh`）以 `UserName=xiamingxing`
> 运行
> `ssh -N -o ExitOnForwardFailure=yes -i ~/.ssh/id_ed25519_standby -L
> 127.0.0.1:18500:100.68.80.44:18500 xiamingxing@100.68.80.44`，在 mac04 侧监听
> `127.0.0.1:18500`；mac04 的 `tailscale serve` target 为 `http://127.0.0.1:18500`
> （与其它 svc 的本地代理模式一致）。MBP 侧旧的反向隧道 LaunchAgent（`ssh -R`）已于同日
> 退役（会话级 `ssh -R` 依赖 MBP 侧常驻登录会话）。

## 组件

| 路径 | 作用 |
|---|---|
| `bin/doc-backup` | 单脚本：`run [--job NAME]` / `status [--json]` / `serve` |
| `conf/doc-backup.toml` | 部署到 `~/.config/fleet-ops/doc-backup.toml`（`documents` + `ai-history` 两个 job） |
| `launchd/com.fleetops.doc-backup-run.plist.tmpl` | 每日 04:35 定时备份 |
| `launchd/com.fleetops.doc-backup-archive-index.plist.tmpl` | 每日 05:10 刷新归档索引镜像 |
| `launchd/com.fleetops.doc-backup-archive-verify.plist.tmpl` | 每周日 05:20 归档一致性校验（`archive-verify`，日志写 `~/.local/state/doc-backup/`） |
| `launchd/com.fleetops.doc-backup-server.plist.tmpl` | HTTP 服务（仅监听 tailnet IPv4 `100.68.80.44:18500`，KeepAlive；`ProgramArguments` 显式固定 `__PYTHON__` → `/opt/homebrew/bin/python3.13`） |
| ~~`launchd/com.fleetops.doc-backup-tunnel.plist.tmpl`~~ | **2026-12-17 已退役**（反向隧道停用；模板移至 `hosts/unit-mac-04/launchd-daemon/`，改由 mac04 侧系统域 `ssh -L` LaunchDaemon 常驻守护） |
| `scripts/sync_infer01.sh` | 仓库内 `scripts/sync_infer01.sh`：幂等部署脚本 |

> 传输说明：`unit-nas-01` 的 UGREEN rsync server 模式拒绝 argv 路径（`invalid path`），
> 因此 `doc-backup` 会在 NAS 上按需启动用户态 rsync daemon（`~/.config/doc-backup/rsyncd.conf`，
> 监听 `100.78.228.91:18730`，`hosts allow = 100.68.80.44`，模块按 job 名生成）。
> daemon 会把文件写成 0600，故远端 rsync 使用 `--no-perms --numeric-ids` 保证 `--link-dest`
> 硬链接生效（不保留权限位元数据）。客户端优先 `/opt/homebrew/bin/rsync`（存在时），否则 `rsync`。
>
> LAN 优先（2026-12-18 订正）：未绑定源地址时，本机到 `192.168.77.235` 的路由可能落到默认
> 网关（如 en0）报 `No route to host`，导致探测失败回退 tailscale（ai-history 约 1651s vs LAN 约 237s）。
> 现在 `resolve_job_dest` 自动枚举本机 IPv4，筛选与 `dest_lan` 主机同网段的源地址（优先 en12/2.5G，
> 其次 `en*` 高序号，不硬编码单一网卡），逐个以 `source_address=(src, 0)` 绑定探测 `192.168.77.235:22`
> 与 `192.168.77.235:18730`（22 每候选最多 3 次、每次 5s、间隔 1s；18730 未启动即 `ECONNREFUSED`
> 视为待按需启动、接受该候选，其他错误换下一候选）。选中后 ssh 加 `-b <src>`、rsync daemon
> 直连（`rsync://<ip>:18730/...`）加 `--address=<src>`，远端 `rsyncd.conf` 的 `hosts allow` 同时写入
> 该源 IP；全部候选失败才回退 tailscale 并在 `run.log` 记录 `LAN 探测失败...`。传递路径日志格式
> `传输路径: lan(192.168.77.235) src=<src>`。系统路由不改动。
> 定时 run 的 launchd plist 显式调用 `/opt/homebrew/bin/python3.13`：Homebrew python3.15 在
> launchd 下访问 LAN 会返回 `EHOSTUNREACH`（No route to host），shell 手动执行不受影响。
>
> 控制台 server 同样固定 `/opt/homebrew/bin/python3.13`（2026-12-18 修复「请求卡死」）：实测
> python3.15.3（GIL 构建）在高并发 daemon 线程 + socket 场景存在线程启动死锁，`sample` 显示请求线程
> 卡在 `_PyThreadState_Attach`、主线程卡在 `Thread.start()`；`scripts/sync_infer01.sh` 以 `__PYTHON__`
> 占位符渲染（默认 `/opt/homebrew/bin/python3.13`，可用 `DOC_BACKUP_PYTHON` 覆盖）。此外 Handler 增
> `timeout = 60`、`handle_one_request` 静默吞掉 `BrokenPipeError`/`ConnectionResetError`/`TimeoutError`、
> 断开类异常不再写 500 响应、`request_queue_size = 128`。一次性 run/archive-index/archive-verify 维持原样。
> server plist 的 `ProcessType` 从 `Background` 改为 `Interactive`（2026-12-18 同日排查）：`Background`
> 下 `ps -o pri` 为 4，而 shell 手动进程为 31；宿主 CPU 繁忙时 Background 服务被调度饥饿，curl 5s
> 全超时、并发 70 请求触发 `Thread.start()` limbo lock 与 GIL 排队，健康后恢复但期间页面不可用。
> 改为 `Interactive` 后与交互进程同优先级（`pri=31`），并发压测全部 200。

## 部署

```bash
cd ~/Project/fleet-ops
# token（首次）
test -f ~/.config/fleet-ops/doc-backup-token || \
  (umask 077 && openssl rand -hex 24 > ~/.config/fleet-ops/doc-backup-token)
bash scripts/sync_infer01.sh          # 或 --check 只比对
```

## 验证

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://100.68.80.44:18500/healthz     # 首轮成功前 503
curl -s http://100.68.80.44:18500/api/status | python3 -m json.tool
curl --noproxy '*' -s -o /dev/null -w '%{http_code}\n' \
  http://doc-backup.starling-lungfish.ts.net/healthz
# 触发（token 从文件读）
curl -s -X POST -H "Authorization: Bearer $(cat ~/.config/fleet-ops/doc-backup-token)" \
  http://100.68.80.44:18500/api/v1/run
```

状态文件 `~/.local/state/doc-backup/state.json`，日志 `~/.local/state/doc-backup/run.log`。
NAS 目标根 `/home/xiamingxing/backups/doc-backup/<job>/snapshots/<UTC ts>/`，`latest` 指向最新成功快照。
保留最近 7 个快照，`min_age_seconds=3600` 排除最近修改中的文件（避免拷贝活动大文件）。

## 回滚

```bash
launchctl bootout gui/$(id -u)/com.fleetops.doc-backup-server || true
launchctl bootout gui/$(id -u)/com.fleetops.doc-backup-run || true
launchctl bootout gui/$(id -u)/com.fleetops.doc-backup-archive-index || true
launchctl bootout gui/$(id -u)/com.fleetops.doc-backup-archive-verify || true
rm -f ~/Library/LaunchAgents/com.fleetops.doc-backup-{server,run,archive-index,archive-verify}.plist
rm -f ~/.local/bin/doc-backup ~/.config/fleet-ops/doc-backup.toml
rm -rf ~/.local/lib/doc_backup
```

## 只读文件管理控制台（2026-12-17）

在原有备份/状态面板之上，`doc-backup serve` 提供统一的只读控制台（规划见
`docs/PLAN-2026-12-17-file-management-service.md`）：

| 页面 | 路径 | 说明 |
|---|---|---|
| 总览 | `/` | 服务状态、备份任务、归档摘要、模型摘要、健康检查 |
| 备份任务 | `/jobs` | `state.json` 归一化的作业状态、保留策略与快照历史（只读） |
| 归档库 | `/archives` | NAS 归档索引搜索/分类/排序/分页；详情抽屉展示路径与 SHA-256（不重算哈希） |
| 模型库 | `/models` | 模型 SSOT、筛选/排序/分页、详情抽屉、四层容量与健康快照新鲜度（只读） |
| 系统 | `/system` | 组件、数据源、检查项、容量缓存、最近审计与安全摘要；无证据项标 `unknown` |

只读 JSON API（GET，无需 token；写操作仍仅 `POST /api/v1/run`，Bearer）：

- `GET /api/jobs`（`?job=`）、`GET /api/jobs/<job>/snapshots`
- `GET /api/archives`（`q` / `category` / `sort` / `order` / `limit` / `offset` / `page`）
- `GET /api/models`（`q` / `tier` / `node` / `status` / `sort` / `order` / `limit` / `offset` / `page`）
- `GET /api/system`（checks / 容量缓存 / 最近审计；`service.version` 为服务自报 `VERSION`，当前 `2.0.0`）
- `GET /api/status`（含 `version` 字段）
- `/system` 页面「版本」卡片显示同一真实版本号（HTTP `Server` 头 `doc-backup/<VERSION>`）。
- `GET /api/audit`（`?limit=`，只读审计，不含 token）
- `GET /api/archives/verify`（最近一次 `sha256sum -c` 摘要结果，无记录时 `available:false`，200 不伪造）
- `GET /api/status` 追加 `archives` / `models` 摘要（旧字段不变）
- `GET /archives/INDEX.md` 返回归档索引说明原文
- `GET /livez`：进程存活探针，进程可响应即返回 200 `{"ok":true}`，不读取 state、不做健康判定。
  `GET /healthz` 保持就绪（readiness）语义：所有配置 job 最近成功且未过期才 200；运行中、过期、
  失败或尚未运行返回 503 并列出 `failing`。`/livez` 不替代 `/healthz`。

参数非法返回 `400`（`error.code=INVALID_QUERY`）；归档索引或模型 SSOT 缺失返回
`503`（`error.code=DATA_SOURCE_UNAVAILABLE`）统一错误包 `{ok:false,error:{code,message,request_id}}`。
HTML 页面错误态同样显示重试按钮与 `request_id`（`err-code` 行：`CODE · request_id: …`）。

实现模块：`hosts/infer-01/lib/doc_backup/{common,jobs,archives,models,system,web}.py`，
部署到 `~/.local/lib/doc_backup/`（与 `~/.local/bin/doc-backup` 相对布局一致）。

### 数据源与刷新

- 归档索引本地镜像：`~/.local/state/doc-backup/archive-index.jsonl`、`archive-index.md`、
  `archive-index-meta.json`。刷新命令：
  `~/.local/bin/doc-backup archive-index-refresh`（经 SSH 从 `unit-nas-01`
  `/home/xiamingxing/backups/archive/{index.jsonl,INDEX.md}` 拉取并原子写）；LaunchAgent
  `com.fleetops.doc-backup-archive-index` 每日 05:10 执行（避开 04:35 备份）。
- 模型清单与健康快照：`tools/model_fleet/ssot/models-inventory.yaml` 与
  `evidence/model-fleet/health-*.json`（仓库路径由 `[server] fleet_ops_repo` 指定，只读）。
- 归档新鲜度阈值：`[server] archive_index_max_age_hours`（默认 36h），超过标 `stale`。
- 模型健康新鲜度阈值：`[server] model_health_max_age_hours`（默认 48h）。
- 审计日志：`~/.local/state/doc-backup/audit.jsonl`（只记 `time/job/result/request_id`，不含 token；401 不写）。
- 容量缓存：`~/.local/state/doc-backup/capacity.json`；`~/.local/bin/doc-backup capacity-refresh` 经 SSH 刷新 NAS 四根目录（archive/doc-backup/monitoring/office），HTTP 请求路径只读缓存、缺失标 `unknown`。
- 快照历史：`state.json` 的 `jobs.<name>.snapshots`（最近最多 50 条，按时间倒序）；Web 不实时 SSH 列举 NAS。
- 归档一致性校验：`~/.local/bin/doc-backup archive-verify` 经 SSH 流式执行 NAS 本机
  `cd /home/xiamingxing/backups/archive && sha256sum -c sha256sums.txt`，结果摘要写入
  `~/.local/state/doc-backup/archive-verify.json`（含 `started_at/finished_at/duration_s/total/ok/failed/missing/ok_boolean/sha256sums_sha256/failures` 等；不保存全量输出）。
  HTTP 请求只读该结果文件；阈值 `[server] archive_integrity_max_age_hours`（默认 168h=7 天），
  `/api/system` 的 `archive-integrity` check 在最近一次 ok 且未过期时为 `ok`，过期/无记录为
  `unknown`，失败或缺失文件为 `fail`，绝不把 `unknown` 当 `ok`。校验按需运行，不阻塞 HTTP；
  周期调度由 `com.fleetops.doc-backup-archive-verify` 每周日 05:20 执行（stdout/stderr 日志在
  `~/.local/state/doc-backup/archive-verify.launchd.{out,err}.log`）。

### Runbook（备份 / 索引 / 校验 / 恢复 / 回滚）

1. **备份**：`~/.local/bin/doc-backup run --job documents|ai-history`；状态
   `~/.local/state/doc-backup/state.json`，日志 `run.log`；NAS 快照根
   `/home/xiamingxing/backups/doc-backup/<job>/snapshots/<UTC ts>/`，保留最近 7 个。
2. **索引刷新**：`~/.local/bin/doc-backup archive-index-refresh`（也可由
   `com.fleetops.doc-backup-archive-index` 每日 05:10 执行）；本地镜像位于
   `~/.local/state/doc-backup/archive-index.{jsonl,md}`，`/api/archives` 只读本地镜像，不重算哈希。
3. **容量缓存**：`~/.local/bin/doc-backup capacity-refresh`；写 `capacity.json`，HTTP 只读缓存。
4. **一致性校验**：`~/.local/bin/doc-backup archive-verify`（后台/可中断；可观察
   `archive-verify.json` 的 running 进度）。查看 `GET /api/archives/verify` 或 `/system`。
   校验失败不自动修复；先定位 `failures`，从冷备/另一层副本恢复该文件，再重跑校验。
5. **恢复演练（只读临时副本）**：
   - 先在临时目录（如 `mktemp -d`）从 NAS 拉一个小归档文件，例如
     `ssh unit-nas-01 'cat /home/xiamingxing/backups/archive/<rel>' > /tmp/.../<name>`；
   - 用 `sha256sum` 比对 `archive/index.jsonl` 中该 `path` 的 `sha256`（没有 sha256 标 `unknown`）；
   - 压缩/归档文件做完整性检查：`.zst` 用 `zstd -t`，`.tar.gz` 用 `tar -tzf`；
   - 从最新 doc-backup 快照（如 `/home/xiamingxing/backups/doc-backup/ai-history/snapshots/<latest>/`）
     只读校验一个文件可读（`ssh unit-nas-01 'head -c ...'` 或 `stat`），不写 NAS；
   - 演练完成清理临时目录，并在 manifest 记录 `action: restore-drill`。
6. **回滚**：停 `com.fleetops.doc-backup-{server,run,archive-index,archive-verify}`，恢复
   `~/.local/state/session-summary/doc-backup-console-20261218-phase4-backup/`（或对应阶段备份）
   中的 `bin/doc-backup` 与 `lib/doc_backup/*.py`，重跑 `scripts/sync_infer01.sh` 并重启；
   模型/归档本体均在 NAS 冷备，不改动任何 NAS 快照。回滚只涉及本机服务文件与配置，不改变
   `tailscale serve`/ACL。

### 验证（控制台）

```bash
for p in / /jobs /archives /models /system /api/jobs /api/archives /api/models /api/system /api/status; do
  curl --noproxy '*' -s -o /dev/null -w "$p %{http_code}\n" \
    "http://doc-backup.starling-lungfish.ts.net$p"
done
curl --noproxy '*' -s -o /dev/null -w '%{http_code}\n' \
  'http://doc-backup.starling-lungfish.ts.net/api/archives?limit=0'   # 400
curl --noproxy '*' -s http://doc-backup.starling-lungfish.ts.net/api/archives/verify
curl --noproxy '*' -s http://doc-backup.starling-lungfish.ts.net/api/system | \
  python3 -c 'import json,sys; d=json.load(sys.stdin); print([c for c in d["checks"] if c["id"]=="archive-integrity"])'
```

