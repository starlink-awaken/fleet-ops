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
| `launchd/com.fleetops.doc-backup-server.plist.tmpl` | HTTP 服务（仅监听 tailnet IPv4 `100.68.80.44:18500`，KeepAlive） |
| ~~`launchd/com.fleetops.doc-backup-tunnel.plist.tmpl`~~ | **2026-12-17 已退役**（反向隧道停用；模板移至 `hosts/unit-mac-04/launchd-daemon/`，改由 mac04 侧系统域 `ssh -L` LaunchDaemon 常驻守护） |
| `scripts/sync_infer01.sh` | 仓库内 `scripts/sync_infer01.sh`：幂等部署脚本 |

> 传输说明：`unit-nas-01` 的 UGREEN rsync server 模式拒绝 argv 路径（`invalid path`），
> 因此 `doc-backup` 会在 NAS 上按需启动用户态 rsync daemon（`~/.config/doc-backup/rsyncd.conf`，
> 监听 `100.78.228.91:18730`，`hosts allow = 100.68.80.44`，模块按 job 名生成）。
> daemon 会把文件写成 0600，故远端 rsync 使用 `--no-perms --numeric-ids` 保证 `--link-dest`
> 硬链接生效（不保留权限位元数据）。客户端优先 `/opt/homebrew/bin/rsync`（存在时），否则 `rsync`。
>
> LAN 优先：`dest_lan` 探测（`192.168.77.235:22`，最多 3 次、每次 5s、间隔 1s）成功则用 LAN
> `192.168.77.235:18730`，否则回退 tailscale 并在 `run.log` 记录 `LAN 探测失败...`。
> 定时 run 的 launchd plist 显式调用 `/opt/homebrew/bin/python3.13`：Homebrew python3.15 在
> launchd 下访问 LAN 会返回 `EHOSTUNREACH`（No route to host），shell 手动执行不受影响。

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
rm -f ~/Library/LaunchAgents/com.fleetops.doc-backup-{server,run}.plist
rm -f ~/.local/bin/doc-backup ~/.config/fleet-ops/doc-backup.toml
```
