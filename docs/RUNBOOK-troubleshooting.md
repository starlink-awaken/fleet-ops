# 排查 Runbook —— 大案排查路径卡(2026-11-07 沉淀)

> 每张卡 = 症状 → 快速分诊 → 根因判别 → 修复与验证。来源于 2026-11-06/07 实战。
> 原则: **先视角隔离, 再动配置; 验产物不信退出码; 哈希/声明从实算粘贴。**

## 1. "X 机器失联" 案(视角隔离三步法)

**症状**: 面板/菜单栏某机器 down, 或 ssh 不通。

**第一步永远是视角隔离**(2026-11-06 mini"失联"案教训——真凶是 MBP 自己):

1. 它的出站活吗? → 看心跳/产物文件(hub: `~/.local/state/fleet-ops/heartbeats/`, 看门狗机: `~/.fleet-ops/hb/`)
2. 第三方看它活吗? → 从另一台机器 ping/ssh/tailscale status 它
3. 都活着 → **查你自己**(本机 tailscaled/路由/代理), 别动目标机

**tailscale 僵尸 daemon 判别**: `tailscale status` 报 "failed to connect to local tailscaled (pid X)" → daemon 半死(数据面苟活控制面阵亡)。修: 改 plist 后 **bootout+bootstrap 完整重载**(kickstart 用内存旧定义, 不重读 plist!); bootout 窗口期 KeepAlive 会抢跑占位(bootstrap 报 5), 留足 sleep。

**NO_PROXY 陷阱**: plist 里 `*.tailscale.com` 进直连白名单 = controlplane 被墙 = 次日僵死。自建域(derp.fshwjw.top)留直连, 官方域走代理。

## 2. sqlite-backup REPORT_TRANSPORT_FAILED 案

**症状**: MBP launchd 日志 `REPORT_TRANSPORT_FAILED`, 本地快照 SUCCESS。

**根因判别**: ssh 层 rc 来自**远端代码 exit(1)**(静默吞错) —— 给远端码临时加 traceback 重跑, 看死在哪行。
本案真凶: runner 的依赖哈希锁(remote_code 校验 hub 上 fleetlib/notify/heartbeat 的 SHA256)与升级后的文件漂移。

**修复 SOP**: 两台实算 `shasum -a 256 tools/{fleetlib,notify,heartbeat}.py` → **完整 64 位直接粘贴进锁表**(前 16 位像≠全等, 手抄必错) → 手跑 runner 验 `report_status: REPORTED` → hub 侧心跳文件 ts 更新。
**升级依赖时必查**: 动了 fleetlib/notify/heartbeat 任何一行 → 重登记锁表, 否则下轮 TRANSPORT_FAILED。

## 3. bwg2(proud-bird-1) 卡住/月重置案

**网络层**: v4 全被墙(22/443/8444)。主路 = **v6 直连**(2607:8700:5501:b294::2, 不被墙); 办公室电信 v6 到 HE 段黑洞 → MBP 走 `ProxyJump mini`。备份路 `bwg2-relay`(Clash)。
probe 从 7258ms → 2367ms 为健康基线(剩余 ~1.5s 是探针 sleep 采样地板)。

**每月 23 日 KiwiVM 重置**: 主机名/HostKey/配置全变。症状 = 突然 noaccess + ssh 报 HostKey 变更。
SOP: ① KiwiVM 面板确认 ② `ssh-keygen -R bwg2`(三处旧 key 全清) ③ `ssh -o StrictHostKeyChecking=accept-new bwg2` 重种 ④ 检查 derper/看门狗是否需要重部署。fleet 的 drift_check 重置哨兵会自动提示。

## 4. netcheck 不列自建 DERP ≠ 服务故障

**判别法**: 分环境看 —— 家宽 UDP 通 → 900/901/903 应有 latency; 办公室封 UDP → 全 unknown 不显示(显示逻辑: 无 latency 不列)。
**服务端验证**: 本机带 SNI openssl(`-servername` 必带, 裸连会被 derper 正确拒绝) + 跨云交叉 + tailscale 真客户端 probe(tcpdump 3478 看往返)。
**curl 对北京阿里云 8443 会被 DPI RST** —— 民用链路特性, 测试用 openssl/tailscale, 云内互探正常。

## 5. v6 暴露处置(infer-01 案)

**发现**: v6_exposure 探测(EXPOSED 告警)。2026-11-06 封 22(pf), 2026-11-07 发现 3425(magpie)。

**pf 挡板 SOP**(立即可用, 需 sudo):
```sh
sudo sh -c 'printf "block return-rst in quick inet6 proto tcp from ! fd7a::/48 to any port = <PORT>\n" >> /etc/pf.anchors/fleet-v6ssh && pfctl -f /etc/pf.conf'
```
验证: pfctl -a fleet-v6ssh -vsr 看 Packets 计数, 外部探测点复测。
**根治**: 应用绑定改 127.0.0.1(magpie 的 3425 绑定键在 app 内部设置, MAGPIE_ADDR 环境变量**不生效**——待界面改)。
**注意**: v6 地址随网络变(家=联通/单位=电信), 本机 pf 是唯一全天候方案; DROP 语义下 v6_exposure 显示 unknown(非 closed)属诚实行为。

## 6. DNS 污染案(google→Twitter IP, 2026-11-09)

**症状**: 浏览器连不上 google; `dig www.google.com` 回 104.244.42.197(Twitter 网段=经典 GFW 投毒假 IP)。
**诊断三步**:
1. `dig +short @127.0.0.1 -p 6053 www.google.com` — 命中 104.244.4*/31.13.*/69.171.* 等特征段 → 污染实锤
2. 查 `~/.config/clash/repo/ssot/settings.yaml` 的 dns.nameserver — 国内 DoH(alidns/doh.pub) 混在通用段 = 抢答投毒源; 国外 DoH 无 `#组名` detour = 直连被墙全灭
3. `curl 127.0.0.1:9090/dns/query?name=...`(带 Bearer) 交叉验证内核视角
**修复**(2026-11-09 已落地): 通用 nameserver 只留国外 DoH 且带 `#智能路由` detour; cn/apple 域走 nameserver-policy 223 兜底; build.py --deploy + API PUT 重载。
**防复发三件套**: ① build.py lint_dns_structure 门禁(通用段无 detour/混国内 DNS → 拒绝构建) ② probes.d/dns_poison.sh 哨兵(fleet 每 5min, 命中特征段或解析空 → dns_poison_fail=1 告警) ③ 本卡。
**坑**: 修复窗口期 clash-health 日志会出现 google=000 暂态(节点抖动同款, 07:30/09:30 均见), dig 出真 IP + curl 200 才是判据, 别被半程日志带偏。

## 7. 远程 ssh 操作用户 launchd 域 125 案(2026-11-09 破案)

**症状**: ssh 到 Mac 后 `launchctl bootstrap/kickstart/print gui/501/...` 全部报 `125: Domain does not support specified action`, 同一 plist 在本机终端正常。mini(studio 同款"怪癖")曾烧 6 发。
**诊断一步**: `launchctl managername` —— ssh 会话 = **Background**(系统后台域), 不在 Aqua 用户域; gui/501 的操作资格根本没有。本机终端成功是因挂在 GUI 登录会话(Aqua)内。

**2026-11-09 当晚定案升级**: mini 在 **Aqua 会话内**(远程桌面终端, managername=Aqua 实测) bootout/bootstrap gui/501 仍 125 —— ssh 上下文只解释了一半, **mini(及 studio, 同症状)的 per-user launchd 域本身有问题**(疑 SIP/MDM/launchd 损伤, 未深挖——收益不值)。结论: 本机队远程操作用户域 launchd 一律别指望, 保活走 cron(ssh 可达即可)。
**出路**(按优先):
1. 本机 GUI 终端跑 bootstrap(下次人在 mini 前时顺手, KeepAlive 随后接管)
2. `sudo launchctl asuser 501 launchctl bootstrap gui/501 ...`(需 sudo, mini 无免密)
3. **cron 保活 = 正式设计非临时**(mini 已定案: */5 检查端口没监听就拉起; crontab 行带"勿撤"注释——2026-11-09 曾被误当临时兜底撤掉, 服务空窗 15 分钟)
**注意**: osascript 提权弹窗在无人值守时段会卡死会话(2026-11-07 教训), 远程时段别用。
