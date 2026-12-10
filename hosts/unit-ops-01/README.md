# hosts/unit-ops-01 —— 单位基础设施机, 以及**已退役的旧控制面代理实例**

## 这台机在单位实验网里的角色

unit-ops-01(台账 id `infra-ops-01` / access_name `unit-ops-01`,见 `inventory/hosts.toml`)
是单位实验网的基础设施机(`role = "infra-ops"`,`lan_ip = "192.168.77.31"`,`os = "linux"`)。

⚠⚠⚥ **它上面曾经跑着第二个「控制面代理」实例, 2026-12-10 已退役** ⇒⇒ 本节存在的意义
就是**别再往 `.31` 指**(它曾经是半数站点机的代理地址, 详见 `docs/PLAN-2026-12-05-unit-site-reliability.md`
的 §0.65 / §0.66)。

## 旧代理实例: 为什么它是个**黑洞**, 为什么必须退役

| 事实 | 命令 / 位置 | 结果 |
|---|---|---|
| ⚠⚠⚥ 它监听 `192.168.77.31:17890`, 但**没有任何上游** | 旧 unit 文件 `ExecStart=… --bind 192.168.77.31 --bind 127.0.0.1 --port 17890 --upstream 127.0.0.1:17891 --upstream 127.0.0.1:17893 --no-direct-fallback` | 实测 `ss -lntp` ⇒ **只有 17890 在听**;`17891`/`17893`(隧道上行)在该机**不存在** ⇒⇒ 于是它**代理不出任何东西** |
| ⚠⚠⚥ 实测: 它是**纯黑洞** | 从 MBP `curl -x http://192.168.77.31:17890 --max-time 10 https://controlplane.tailscale.com/` | **000**(对照现役 `.10` = **302**);`https://integrate.api.nvidia.com/v1/models` 也是 000(现役 `.10` = 200) |
| ⚠⚠⚥ 而且它是**旧构建**, 白名单**拒绝公共 DERP** | 现场文件 sha = `0baf105f…`(Dec 3)vs 仓内当前 `a1fc1fd6…`;日志 `[DENY] req='CONNECT derp4f.tailscale.com:443'` | ⇒⇒ 没有「白名单第三层/第四层」、没有 DNS 缓存、没有 fd 自抬 ⇒⇒ 即使有上游也不该再用 |
| ⇒⇒ 后果 | 站点机群一半的 drop-in 指着 `.31` | ⇒⇒ tailscaled 连控制面**连不上**(黑洞)⇒⇒ `bot-05/06/07/08` 等**集体掉出 tailnet**(LastSeen 停在 18:26)⇒⇒ ⇒ 这就是「站点尾巴集体熄火」的**具体那一下** |
| ⚠⚠⚥ 本机自己的 tailscaled 也指着它 | 旧 drop-in: `HTTP_PROXY=http://127.0.0.1:17890` + NO_PROXY 带 DERP | ⇒⇒ `unit-ops-01` 自己也是离线节点(`LastSeen 2026-12-10T10:26:04Z`) |

## 现状(2026-12-10 处置之后)

| 事实 | 结果 |
|---|---|
| ✅ 旧代理实例**退役** | `systemctl stop + disable ts-controlplane-proxy` ⇒⇒ `inactive` + `disabled`,`127.0.0.1:17890` / `192.168.77.31:17890` **端口已关** ⇒⇒ 顺手**收掉一个暴露面** |
| ✅ 本机 tailscaled **改指现役代理** | drop-in 换成仓内 `tools/enable-unit-tailscale-proxy.sh` 的标准形态:`HTTP_PROXY/HTTPS_PROXY=http://192.168.77.10:17890`,NO_PROXY 只留 本地/局域网/tailnet/MagicDNS(**不含 DERP** ⇒ §0.60 的坑不复发)⇒⇒ 脚本自检 `Online=True, Health=[]` ⇒⇒ **unit-ops-01 回到 tailnet** |
| ✅ 备份 | `/etc/systemd/system/tailscaled.service.d/10-controlplane-proxy.conf.bak-<ts>`(回滚 = 复原 + `systemctl daemon-reload && systemctl restart tailscaled`) |
| ✅ 站点代理 **SSOT 只有一个** | **`exec-host-01` = `192.168.77.10:17890`**(见 `hosts/exec-host-01/README.md`);⚠ **`192.168.77.31:17890` 已退役, 不许再指向它** |

## 站点的代理指向(唯一口径)

| 事实 | 值 |
|---|---|
| 站点的 tailscaled 控制面代理 | **`http://192.168.77.10:17890`**(= exec-host-01) |
| 谁在用 | `bot-01~08` / `unit-hv-03` / `unit-vm-01/02` / `unit-ops-01` 等站点 Linux 机的 `/etc/systemd/system/tailscaled.service.d/10-controlplane-proxy.conf` |
| 怎么统一 | `sudo bash tools/enable-unit-tailscale-proxy.sh`(幂等;自带 `Online=True && Health=[]` 自检) |
| ⚠⚠⚥ **macOS 节点要用另一份脚本** | `sudo bash tools/enable-macos-tailscale-proxy.sh`(写 LaunchDaemon plist 的 `EnvironmentVariables`;备份在 `/var/backups/fleet-ops/`)⇒⇒ **两边的 NO_PROXY 都必须不含 DERP 端点** |

## 遗留

| ⚠ | 事项 |
|---|---|
| ⚠ | 本机到 `.31:17890` 的**旧 unit 文件**还留在 `/etc/systemd/system/`(服务已 disabled ⇒ 不再起来)⇒⇒ 想彻底清干净可以删掉 unit 文件;保留是为了留证 |
| ⚠ | `unit-vm-01/02` 的 tailscaled **没有身份文件**(`/var/lib/tailscale/` 里无 `tailscaled.state`)⇒⇒ 需要 `tailscale up` 授权键;⚠ 且从 VM 里到两个代理地址都 timeout ⇒⇒ VM→代理的路径还要单独查 |
