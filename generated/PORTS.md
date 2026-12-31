# 端点台账（自动生成）

> 由 `tools/inventory_gen.py` 从 `inventory/hosts.toml` 生成 —— **请勿手改**。
> 端口的唯一登记处；改端口请改清单再 `make gen`。
> UDP 通配监听按地址族登记。全部接口描述绑定范围，实际可达性由网络策略决定。

共 **98** 条端点。

| 端点 | 机器 | 端口 | 服务 | 绑定地址 | 可达面 | 协议面 | 状态 |
|---|---|---|---|---|---|---|---|
| `control-01-aetherforge` | `control-01` | 4000 | aetherforge-gateway | `100.64.110.118` | 跨网(tailnet) | openai-v1 | active |
| `infer-01-aetherforge` | `infer-01` | 4000 | aetherforge-gateway | `100.68.80.44` | 跨网(tailnet) | openai-v1 | active |
| `infer-01-clash-dist-serve` | `infer-01` | 9843 | clash-dist-serve | `100.68.80.44` | 跨网(tailnet) | none | active |
| `control-01-clash-mixed` | `control-01` | 7890 | clash-meta | `127.0.0.1` | 仅本机 | none | active |
| `infer-01-clash-mixed` | `infer-01` | 7890 | clash-meta | `127.0.0.1` | 仅本机 | none | active |
| `unit-studio-01-mihomo-mixed` | `unit-studio-01` | 7890 | clash-meta | `*` | 全部接口 | none | active |
| `control-01-clash-api` | `control-01` | 9090 | clash-meta | `127.0.0.1` | 仅本机 | dash | active |
| `infer-01-clash-api` | `infer-01` | 9090 | clash-meta | `127.0.0.1` | 仅本机 | dash | active |
| `unit-studio-01-mihomo-controller` | `unit-studio-01` | 9090 | clash-meta-controller | `127.0.0.1` | 仅本机 | none | active |
| `infer-01-code-server` | `infer-01` | 3000 | code-server | `127.0.0.1` | 仅本机 | dash | active |
| `unit-studio-01-code-server` | `unit-studio-01` | 3000 | code-server | `100.124.50.75` | 跨网(tailnet) | none | active |
| `infra-net-01-coredns` | `infra-net-01` | 53 | coredns | `100.127.82.84` | 跨网(tailnet) | none | active |
| `infra-ops-01-coredns` | `infra-ops-01` | 53 | coredns | `100.111.221.105` | 跨网(tailnet) | none | active |
| `infer-01-decision-svc` | `infer-01` | 8890 | decision-svc | `127.0.0.1` | 仅本机 | dash | active |
| `unit-mac-03-hawkui-fleet` | `unit-mac-03` | 3000 | hawkui-fleet | `127.0.0.1` | 仅本机 | dash | active |
| `compute-i9-01-lb-worker` | `compute-i9-01` | 8080 | lb-worker | `100.99.19.109` | 跨网(tailnet) | none | active |
| `bot-01-lb-worker` | `bot-01` | 8080 | lb-worker | `*` | 全部接口 | none | active |
| `bot-02-lb-worker` | `bot-02` | 8080 | lb-worker | `*` | 全部接口 | none | active |
| `bot-03-lb-worker` | `bot-03` | 8080 | lb-worker | `*` | 全部接口 | none | active |
| `bot-04-lb-worker` | `bot-04` | 8080 | lb-worker | `*` | 全部接口 | none | active |
| `bot-06-lb-worker` | `bot-06` | 8080 | lb-worker | `*` | 全部接口 | none | active |
| `vm-code-01-lb-worker` | `vm-code-01` | 8080 | lb-worker | `192.168.77.11` | 同网段 | none | active |
| `vm-browser-01-lb-worker` | `vm-browser-01` | 8080 | lb-worker | `192.168.77.12` | 同网段 | none | active |
| `control-01-llm-gateway` | `control-01` | 9290 | llm-gateway | `100.64.110.118` | 跨网(tailnet) | openai-v1 | active |
| `infer-01-llm-gateway` | `infer-01` | 9290 | llm-gateway | `100.68.80.44` | 跨网(tailnet) | openai-v1 | active |
| `control-01-lm-studio` | `control-01` | 1234 | lm-studio | `*` | 全部接口 | lm-studio-native | active |
| `infer-01-lm-studio` | `infer-01` | 1234 | lm-studio | `127.0.0.1` | 仅本机 | lm-studio-native | active |
| `compute-i9-01-lm-studio` | `compute-i9-01` | 1234 | lm-studio | `100.99.19.109` | 跨网(tailnet) | lm-studio-native | planned |
| `y7000p-lm-studio` | `y7000p` | 1234 | lm-studio | `100.64.43.36` | 跨网(tailnet) | lm-studio-native | active |
| `infer-01-lmlink-co` | `infer-01` | 39855 | lmlink-co | `*` | 全部接口 | none | active |
| `infra-net-01-loopback-tcp-17800` | `infra-net-01` | 17800 | loopback-tcp-17800 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17801` | `infra-net-01` | 17801 | loopback-tcp-17801 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17802` | `infra-net-01` | 17802 | loopback-tcp-17802 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17803` | `infra-net-01` | 17803 | loopback-tcp-17803 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17804` | `infra-net-01` | 17804 | loopback-tcp-17804 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17805` | `infra-net-01` | 17805 | loopback-tcp-17805 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17806` | `infra-net-01` | 17806 | loopback-tcp-17806 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17807` | `infra-net-01` | 17807 | loopback-tcp-17807 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17808` | `infra-net-01` | 17808 | loopback-tcp-17808 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17809` | `infra-net-01` | 17809 | loopback-tcp-17809 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17810` | `infra-net-01` | 17810 | loopback-tcp-17810 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17811` | `infra-net-01` | 17811 | loopback-tcp-17811 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17812` | `infra-net-01` | 17812 | loopback-tcp-17812 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-17813` | `infra-net-01` | 17813 | loopback-tcp-17813 | `127.0.0.1` | 仅本机 | none | active |
| `infra-ops-01-loopback-tcp-18500` | `infra-ops-01` | 18500 | loopback-tcp-18500 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-18640` | `infra-net-01` | 18640 | loopback-tcp-18640 | `127.0.0.1` | 仅本机 | none | active |
| `infra-ops-01-loopback-tcp-18690` | `infra-ops-01` | 18690 | loopback-tcp-18690 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-6053` | `infra-net-01` | 6053 | loopback-tcp-6053 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-9090` | `infra-net-01` | 9090 | loopback-tcp-9090 | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-loopback-tcp-9210` | `infra-net-01` | 9210 | loopback-tcp-9210 | `127.0.0.1` | 仅本机 | none | active |
| `control-01-magpie` | `control-01` | 3425 | magpie | `*` | 全部接口 | openai-v1 | active |
| `infer-01-magpie` | `infer-01` | 3425 | magpie | `*` | 全部接口 | openai-v1 | active |
| `studio-01-magpie` | `studio-01` | 3425 | magpie | `*` | 全部接口 | openai-v1 | active |
| `control-01-magpie-plugin-host` | `control-01` | 3437 | magpie-bun | `127.0.0.1` | 仅本机 | none | active |
| `infer-01-magpie-bun` | `infer-01` | 3437 | magpie-bun | `127.0.0.1` | 仅本机 | none | active |
| `studio-01-magpie-plugin-host` | `studio-01` | 3437 | magpie-bun | `127.0.0.1` | 仅本机 | none | active |
| `control-01-magpie-webdav` | `control-01` | 8090 | magpie-webdav | `100.64.110.118` | 跨网(tailnet) | none | active |
| `infra-net-01-loopback-mixed-7890` | `infra-net-01` | 7890 | mihomo | `127.0.0.1` | 仅本机 | none | active |
| `nas-admin-api` | `nas` | 5000 | nas-admin-api | `192.168.31.180` | 同网段 | none | planned |
| `nas-web` | `nas` | 80 | nas-web | `192.168.31.180` | 同网段 | none | planned |
| `infra-net-01-lan-tcp-7890` | `infra-net-01` | 7890 | net01-lan-forward | `192.168.77.237` | 同网段 | none | active |
| `infra-ops-01-lan-tcp-9443` | `infra-ops-01` | 9443 | nginx | `192.168.77.31` | 同网段 | none | active |
| `infra-ops-01-tailnet-tcp-8080` | `infra-ops-01` | 8080 | ntfy | `100.111.221.105` | 跨网(tailnet) | none | active |
| `control-01-ollama` | `control-01` | 11434 | ollama | `*` | 全部接口 | openai-v1 | active |
| `infer-01-ollama` | `infer-01` | 11434 | ollama | `127.0.0.1` | 仅本机 | openai-v1 | active |
| `infer-01-omlx-server` | `infer-01` | 8000 | omlx | `127.0.0.1` | 仅本机 | omlx-app | active |
| `studio-01-omlx` | `studio-01` | 8000 | omlx | `100.85.78.34` | 跨网(tailnet) | omlx-app | active |
| `omlx-unit-mac-02` | `unit-studio-01` | 8000 | omlx | `*` | 全部接口 | omlx-app | active |
| `unit-mac-04-omlx` | `unit-mac-04` | 8000 | omlx | `127.0.0.1` | 仅本机 | omlx-app | active |
| `control-01-omlx-embed` | `control-01` | 18700 | omlx-embed | `*` | 全部接口 | none | active |
| `unit-mac-04-omlx-gateway` | `unit-mac-04` | 4000 | omlx-gateway | `100.106.3.109` | 跨网(tailnet) | openai-v1 | active |
| `unit-mac-04-omlx-router` | `unit-mac-04` | 9000 | omlx-router | `127.0.0.1` | 仅本机 | openai-v1 | active |
| `infer-01-omlx-smart-gateway` | `infer-01` | 18080 | omlx-smart-gateway | `127.0.0.1` | 仅本机 | lm-studio-native | active |
| `infer-01-omlx-tunnel-unit` | `infer-01` | 18081 | omlx-tunnel-unit | `127.0.0.1` | 仅本机 | none | active |
| `infra-net-01-ops-https` | `infra-net-01` | 9443 | ops-https | `*` | 全部接口 | none | active |
| `infra-ops-01-ops-origin` | `infra-ops-01` | 18080 | ops-origin | `100.111.221.105` | 跨网(tailnet) | none | active |
| `infra-ops-01-ops-origin-lan` | `infra-ops-01` | 18080 | ops-origin | `192.168.77.31` | 同网段 | none | active |
| `infra-ops-01-loopback-tcp-18080` | `infra-ops-01` | 18080 | ops-origin | `127.0.0.1` | 仅本机 | none | active |
| `bot-05-pbs` | `bot-05` | 8007 | pbs-api | `*` | 全部接口 | none | active |
| `infer-01-preseed-http` | `infer-01` | 8088 | preseed-http | `192.168.77.2` | 同网段 | none | active |
| `exec-host-01-pve-web-ui` | `exec-host-01` | 8006 | pve-web-ui | `192.168.77.10` | 同网段 | none | active |
| `compute-i9-01-respire-origin` | `compute-i9-01` | 8787 | respire-origin | `127.0.0.1` | 仅本机 | none | active |
| `studio-01-splash` | `studio-01` | 8001 | splash | `*` | 全部接口 | openai-v1 | active |
| `unit-studio-01-splash` | `unit-studio-01` | 8001 | splash | `100.124.50.75` | 跨网(tailnet) | openai-v1 | active |
| `studio-01-splash-8002` | `studio-01` | 8002 | splash | `*` | 全部接口 | openai-v1 | active |
| `unit-studio-01-splash-8002` | `unit-studio-01` | 8002 | splash | `100.124.50.75` | 跨网(tailnet) | openai-v1 | active |
| `bot-01-ssh` | `bot-01` | 22 | ssh | `100.99.63.14` | 跨网(tailnet) | none | active |
| `infra-ops-01-controlplane-proxy-local` | `infra-ops-01` | 17890 | ts-controlplane-proxy | `127.0.0.1` | 仅本机 | none | retired |
| `infra-ops-01-controlplane-proxy-lan` | `infra-ops-01` | 17890 | ts-controlplane-proxy | `192.168.77.31` | 同网段 | none | retired |
| `infra-ops-01-proxy-tunnel-sv` | `infra-ops-01` | 17891 | ts-proxy-tunnel-sv | `127.0.0.1` | 仅本机 | none | retired |
| `infra-ops-01-proxy-tunnel-wg-hk` | `infra-ops-01` | 17893 | ts-proxy-tunnel-wg-hk | `127.0.0.1` | 仅本机 | none | retired |
| `infra-ops-01-wireguard-v4` | `infra-ops-01` | 52513 | wireguard | `0.0.0.0` | 全部接口 | none | retired |
| `infra-ops-01-wireguard-v6` | `infra-ops-01` | 52513 | wireguard | `::` | 全部接口 | none | retired |
| `infra-ops-01-udp-43432-v4` | `infra-ops-01` | 43432 | wireguard-wg-tsproxy | `0.0.0.0` | 全部接口 | none | active |
| `infra-ops-01-udp-43432-v6` | `infra-ops-01` | 43432 | wireguard-wg-tsproxy | `::` | 全部接口 | none | active |
| `unit-mac-03-world-observatory` | `unit-mac-03` | 18633 | world-observatory | `127.0.0.1` | 仅本机 | dash | active |
| `control-01-zg-server` | `control-01` | 7999 | zg | `127.0.0.1` | 仅本机 | none | active |
| `infer-01-zg-server` | `infer-01` | 7999 | zg | `127.0.0.1` | 仅本机 | none | active |

## 端点备注（含命名陷阱与实测证据）

- **`control-01-clash-mixed`** —— ClashX Meta 内核 mixed-port。2026-11-08 实测 nc 通、curl 经代理到 github 200(6.7s; 同刻直连 1.0s ⇒ 代理反而更慢, 但海外站点仍需它)。
- **`control-01-clash-api`** —— ClashX Meta external-controller(secret 在 ~/.config/clash.meta/secret, 不进仓)。
- **`control-01-magpie`** —— magpie 网关, 绑全部接口(家里与单位同用)。
- **`control-01-magpie-webdav`** —— rclone serve webdav, 只绑 tailnet 地址 ⇒ 【不要用 127.0.0.1 测, 会得 000】。⚠⚠⚥ 2026-11-09 20:2x~21:1x 实测【订正】: 原记 status=active 是【过期登记】—— 【服务当前没在跑】: ⚠⚠⚥ 【但它不是『一直没跑』】—— ⚠ ~/.local/log/clash-publish-webdav.log 实录 2026-11-09 09:05:02~09:05:04 三个场景【已发布并回读校验一致】⇒ ⇒ 【11-09 09:05 它还在服役】⇒ ⇒ 是【跑过之后停了、且现在没人管它】⇒ ⇒ 【重建成本极低】: ⚠ ① mini 本机 PROPFIND http://100.64.110.118:8090 = http=000(⚠ 是【真绑定口】, 不是 127.0.0.1 ⇒ ⇒ 排除『地址写错』); ② 无 rclone 进程; ③ launchctl list 里【无 com.local.magpie-webdav 作业】; ④ ~/Library/LaunchAgents/ 里【无该 plist】(⚠ 注意: 该 plist 的【源】在 local-ops/launchd/mini/com.local.magpie-webdav.plist, ⚠ install.sh 只做【软链】⇒ ⇒ 软链没了 ＝ 没装); ⑤ ~/.local/log/magpie-webdav.log 【最后一行 2026-11-08 10:54:54】(⚠ 此前 11-08 01:0x 有每 30 秒一次的 'address already in use' ⇒ ⇒ 那正是本 plist 的 KeepAlive+ThrottleInterval=30 重试 ⇒ ⇒ 【11-08 它确实在跑, 之后停了】)。⚠ 依赖件【都还在】: rclone 已装(/opt/homebrew/bin/rclone)· htpasswd 在 ~/.config/magpie-webdav/htpasswd(600)· 数据目录 ~/.local/share/magpie-webdav 在 ⇒ ⇒ 【只是没装 plist / 没加载作业】⇒ ⇒ 【重建成本极低】(⚠ 装 plist + launchctl bootstrap gui/501)。⚠⚠⚥ 连带影响: work-agent 的 config/runtime-snapshot.json 仍把 com.local.magpie-webdav 列入 Mac-mini 的『已声明 LaunchAgent』名单 ⇒ ⇒ 【声明 ≠ 在跑】⇒ ⇒ 这正是工作台账治理要治的那类漂移(⚠ 快照只登记名字, 不登记在跑面)。⚠ 消费面: dotfiles/sharedconf/ClashConfig/scripts/clash-publish-webdav.sh 把 Clash 配置推到本端点(⚠ 推不上去 ⇒ ⇒ SSOT 分发链在 mini 这一环是断的)· menubar/nightly-patrol.sh 用 curl -u magpie:*** 读本端点(⚠ 读不到)。⚠ 另: magpie webdav 自报最后同步 = 2026-10-31 21:58 ⇒ ⇒ 与『11-08 在跑、之后停』不冲突(⚠ 那是【客户端侧】的同步记录, 不是服务端存活)。⚠ 处置待裁决(⚠ 归批次 4; ⚠ 重建 = 装 launchd 作业 ⇒ 属写动作 ⇒ 需放行)。⚠⚠⚥ 【2026-11-10 05:42 已重建 ⇒ ⇒ status 回填 active】(⚠ 用户裁决『重建』): ① 按 local-ops 的 install.sh 口径建软链 ~/Library/LaunchAgents/com.local.magpie-webdav.plist → local-ops/launchd/mini/com.local.magpie-webdav.plist; ② launchctl bootstrap gui/501 ⚠ 【bootstrap 后 runs=0 / not running ⇒ ⇒ 手动 kickstart -k 才起来】; ③ 日志实录 2026/11/10 05:42:29 WebDav Server started ⇒ ⇒ rclone PID 35628 · TCP 100.64.110.118:8090 (LISTEN)。⚠ 实测验收: 本机 PROPFIND(真实凭据) = http=207 Multi-Status · 3285B ⇒ ⇒ 返回 /clash/ /magpie/ /backups/ /nightly-patrol.json; 无鉴权 = 401; 错口令 = 401; 两台 studio(unit-studio-01 / studio-01)到 100.64.110.118:8090 = TCP OPEN + HTTP 401(⚠ 服务在应答)。⚠⚠⚥ 【但端到端还没通】: 两台 studio 都【没有】~/.config/clash.meta/webdav.creds(⚠ unit-studio-01 连 clash-pull-webdav.sh 都不在) ⇒ ⇒ 消费端还没接上 ⇒ ⇒ 属批次 4 层 B 分发链(T-B10 · 依赖 P-3 裁决)。⚠⚠⚥ 【两条必须记账的脆弱面】: ① plist 注释说『数据在内置盘』但实物是符号链接 ~/.local/share/magpie-webdav → **/Volumes/Data/magpie-webdav** ⇒ ⇒ /Volumes/Data = USB 协议 APFS SSD · 2.0TB · UUID 69B4517B-C234-404A-B774-2D693E87EB33(⚠ 与 unit-studio-01 的 /Volumes/Model 同类) ⇒ ⇒ 『USB 卷掉了就死』的面还在(⚠ 注释待改) · ⚠⚠⚥ **2026-11-10 14:47 原地改名**: ⚠ 用户拍板『原地改卷名, 内容不动』⇒ ⇒ /Volumes/Lex ⇒ /Volumes/Data(⚠ **UUID 不变** · ⚠ 数据指纹逐项相同: 759,099 文件 / 19,540,128 KB)⇒ ⇒ **软链已改指** ⇒ ⇒ **服务复验**: rclone 在听 100.64.110.118:8090 + PROPFIND=401 + 日志 14:48:06 启动 ⇒ ⇒ **本条改名的脆弱面(①)已处理**; ⚠ **但那条卷上还有 116G 推理权重(唯一副本, 无备份)** ⇒ ⇒ 腾空该卷的前置条件【不成立】 ⇒ ⇒ 见 work-agent docs/2026-11-10-FLEET-VOLUME-ROLE-INVENTORY.md; ② 它当初怎么停的仍未查明(⚠ 历史日志最后一次成功启动 = 11-08 10:54:54; ⚠ 11-08 00:52~01:02 那段每 30 秒一次的 address already in use = 本 plist 的 KeepAlive+ThrottleInterval=30 重试 ⇒ ⇒ 与 A-D20 同族; ⚠ 与 11-09 20:38 那次 plist 迁移是否同源仍未决)。
- **`control-01-lm-studio`** —— LM Studio 本机服务面。
- **`control-01-ollama`** —— Ollama.app 实机监听 *:11434，2026-12-05 回环及 MBP 经 Tailnet 的 /api/version 均通过。LAN 和公网可达性未测。
- **`control-01-zg-server`** —— zg server(0.3.0); 2026-11-08 --check-ready rc=0。
- **`control-01-magpie-plugin-host`** —— magpie 插件宿主(bun)。
- **`control-01-aetherforge`** —— 2026-11-08 实测 lsof: python3.1 同时在听 127.0.0.1:4000 与 100.64.110.118:4000 ⇒ 绑 tailnet 地址(跨机可达)。此处登记 tailnet 口。
- **`control-01-llm-gateway`** —— 2026-11-08 实测 lsof: python3.1 同时在听 127.0.0.1:9290 与 100.64.110.118:9290 ⇒ 绑 tailnet 地址(跨机可达)。此处登记 tailnet 口。
- **`control-01-omlx-embed`** —— 2026-11-08 实测 lsof: python3.1 *:18700 ⇒ 绑全部接口。embedding 面, 非推理端点 ⇒ 不填 kind(不进 omlxc 后端投影)。
- **`infer-01-omlx-server`** —— oMLX server 0.7.2 本机在跑; /v1/models 200, /api/status 200, /api/v1/models 404 ⇒ 适配器必须 kind=omlx_app(它打 /api/status), 用 lm_studio 会探活失败。
- **`infer-01-lm-studio`** —— LM Studio 0.4.28; /v1/models 200、/api/v1/models 200 ⇒ kind=lm_studio 正确。⚠ 2026-11-08 实测 /api/v1/models 返回 0 个模型(盘上无已下载模型)。
- **`infer-01-omlx-smart-gateway`** —— ★ 集群智能网关(~/.local/bin/omlx-smart-gateway.py, launchd 作业 com.user.omlx-smart-gateway, gui/501 域 KeepAlive)。/v1/models 与 /api/v1/models 都 200, 聚合 fleet 各机模型。⚠⚠ 2026-11-08 教训: 它【曾经】没在跑 ⇒ omlxc 三条后端全指向它 ⇒ 每轮探活失败 ≈ 100KB/分钟错误日志; 实测【配置是对的、服务是坏的】⇒ 修的是「保证它在」, 不是改端口。该脚本未入任何 git 仓(治理缺口)。
- **`infer-01-decision-svc`** —— 决策服务; /health → {status:ok, loaded:[laya-multilingual]}; 2026-11-08 实测真实推理成功。
- **`infer-01-magpie`** —— magpie 网关(绑全部接口)。
- **`infer-01-clash-mixed`** —— ★ 2026-11-08 修复前这里是 CLOSED: ClashX Meta 核心跑着一份 196 字节的空配置(无 mixed-port), 真正的配置在 ~/.config/clash.meta/config.yaml 却没被加载 ⇒ 凡是走 127.0.0.1:7890 的(git/curl/ssh github)全部失败。修法: PUT /configs?force=true {path: ~/.config/clash.meta/config.yaml}(仓内 sync-mac.sh 同款机制)。
- **`infer-01-clash-api`** —— ClashX Meta external-controller(secret 见 ssot/settings.yaml)。
- **`infer-01-clash-dist-serve`** —— Clash 配置的网内只读分发服务(/s/<TOKEN>/<name>.yaml, token 在 ~/.config/clash.meta/dist-token 不进仓)。2026-11-09 修: HOST 动态化(tailscale ip -4) ⇒ MBP(100.68.80.44)与 mini(100.64.110.118)双实例真冗余, MBP 拉 mini 实测 200/62ms; ~/.local/bin 曾有含明文 token 的实体副本(双源+泄密面)已灭, 现为 dotfiles 软链。mini 侧 launchd gui/501 bootstrap 顽固 125(本机怪癖, studio 同款), 分发面由 cron */5 保活兜底(已验证)。
- **`infer-01-code-server`** —— code-server。
- **`infer-01-ollama`** —— Ollama。
- **`infer-01-zg-server`** —— zg server。
- **`infer-01-magpie-bun`** —— 2026-11-08 实测 lsof: magpie-bun 127.0.0.1:3437 ⇒ 只绑回环 ⇒ 仅本机可达。
- **`infer-01-aetherforge`** —— 2026-11-08 实测 lsof: python3.1 同时在听 127.0.0.1:4000 与 100.68.80.44:4000 ⇒ 绑 tailnet 地址(跨机可达)。此处登记 tailnet 口。
- **`infer-01-llm-gateway`** —— 2026-11-08 实测 lsof: python3.1 同时在听 127.0.0.1:9290 与 100.68.80.44:9290 ⇒ 绑 tailnet 地址(跨机可达)。此处登记 tailnet 口。
- **`infer-01-preseed-http`** —— 2026-11-08 实测 lsof: python 192.168.77.2:8088 ⇒ 绑【单位实验网第二块地址】(en10, 已登记进 lan_ips)。同机 127.0.0.1 与 tailnet 100.68.80.44 均不可达 ⇒ 只能从同网段访问。
- **`infer-01-omlx-tunnel-unit`** —— 2026-11-08 实测 lsof: ssh 127.0.0.1:18081 ⇒ 跨机隧道端口(ssh 转发), 只绑回环 ⇒ 仅本机可达(别当服务端口对外登记)。
- **`infer-01-lmlink-co`** —— 2026-11-08 实测 lsof: lmlink-co *:39855 ⇒ 绑全部接口。
- **`studio-01-omlx`** —— 2026-11-08 实测 tcp open; /v1/models 401(要 key, 走 magpie 鉴权) ⇒ 服务在, 但要凭据。⚠⚠⚥ 2026-11-09 订正: 【该服务只绑 tailnet 地址】这句是【从路由层症状推出的结论】、不是绑定层的实测 —— ⚠ 2026-11-08/09 mini 侧实测 netstat 显示 *.8000 ⇒ 绑的是 0.0.0.0 全接口(lsof 实测 python3.1 PID 19702 TCP *:8000 LISTEN)⇒ ⇒ 【只绑 tailnet】不成立; ⚠ 当时从 MBP 侧看到的 No route to host 是路由/防火墙层现象, 不是绑定层 ⇒ ⇒ 智能网关里的 *-lan 变体探不通的真正原因在网络层, 不在绑定。⚠ 绑定参数: LaunchDaemon 与 cron 哨兵都用 --host 0.0.0.0。⚠ 另: 该机有【两个监管者抢同一个端口】(cron 哨兵 ＋ root 级 LaunchDaemon KeepAlive)⇒ 每 30 秒一次 EADDRINUSE(详见 hosts 表 studio-01 的 notes 与 work-agent docs/2026-11-08-STUDIO-OMLX-SUPERVISOR-DIAGNOSIS.md)。⚠⚠⚥ 2026-11-10 06:2x 订正(实测): 【上面那句「绑 0.0.0.0 全接口」已腐】—— ⚠ 2026-11-09 13:53 有人改写了 root 那个 daemon plist(mtime=Nov 9 13:53)⇒ ⇒ --host 从 0.0.0.0 收窄成 100.74.244.58 ⇒ ⇒ 现在的绑定面【真的只绑 tailnet 了】(lsof 实测 python3.1 PID 14116 TCP 100.74.244.58:8000 LISTEN)⇒ ⇒ mini 与 MBP 双向 curl 100.74.244.58:8000/v1/models = 401(要 key ⇒ 服务在应答)。⚠⚠⚥ 风暴【已自愈】: mlx.error.log 里 Errno 48 共 2066 条, 窗口 2026-11-08 20:24:05 → 2026-11-09 13:53:40 ⇒ ⇒ 结束点正是 daemon 改写 plist 后独占端口那一刻 ⇒ ⇒ daemon runs 从 277 变成 1(last exit = never exited)。⚠ 2026-11-10 P-5 裁决(用户拍板): 留 system LaunchDaemon, cron 哨兵【不再起 omlx】(零 sudo ⇒ 只摘掉哨兵对 8000 的管辖; 哨兵退成观测者, 仍管挂载外置阵列+保 Tailscale)⇒ ⇒ 观测面: ~/Library/Logs/WorkAgent/sentinel.log 每分钟一条。⚠ 遗留(需人工到场+sudo): daemon plist 里 HTTP(S)_PROXY=http://127.0.0.1:7890 而该机【无代理】(7890 不在听)⇒ omlx 出网走死代理; 且 KeepAlive{SuccessfulExit=false} ⇒ omlx 干净退出(exit 0)不再有人拉起(哨兵已不再兜底)。
- **`studio-01-magpie-plugin-host`** —— ⚠ 2026-11-08/09 mini 侧实测(netstat): 127.0.0.1.3437 在听 ⇒ magpie 插件宿主(bun) ⇒ ⚠ 只绑本机 ⇒ 不跨机可达。
- **`studio-01-magpie`** —— 2026-11-08 实测 tcp open、/v1/models 401(缺 key) ⇒ 端点健康, 只是要凭据。⚠⚠⚥ 2026-12-06 订正(实测): 现绑【全接口】(`tcp46 *.3425 LISTEN`, 2026-12-06 09:0x netstat)⇒ ⇒ 台账原值 100.74.244.58 既陈旧、又【不是绑定事实】⇒ ⇒ 改记 "*"。
- **`studio-01-splash`** —— 2026-11-30 实测: TCP *.8001 在听，http://100.74.244.58:8001/v1/models HTTP 200 (incoai/Qwen3.8-27B-Splash 等)，重启后已自恢复。
- **`studio-01-splash-8002`** —— 2026-12-07 从 MBP 实测: nc -z -G 2 100.85.78.34 8002 → rc=0 (OPEN)。⚠⚠⚥ 2026-12-07 07:2x 补登记(追加式, 不改上文正文): ⚠ 本条是 studio-01 的第二个 splash 端点(同机的 studio-01-splash = :8001 已在册)⇒ ⇒ 该机 Splash 是双模(⚠ 2026-12-01 17:00 复测: :8001 Dense / :8002 MoE HTTP 200)⇒ ⇒ 此前端点台账只登记了 :8001, 漏了 :8002 ⇒ ⇒ 补登记的原因: 端点池要由 ports.json 派生, 缺这两条(studio-01 与 unit-studio-01 各一条 :8002)会让派生结果丢掉两个口。⚠ bind 沿用兄弟条目 studio-01-splash = "*"(全接口), 不是 127.0.0.1。
- **`unit-studio-01-splash`** —— ★ 2026-11-08 实测: tailnet 口 100.124.50.75:8001 → /v1/models 200(模型 incoai/Qwen3.8-27B-Splash); 而 LAN 口 192.168.77.112:8001 → tcp closed ⇒ 【同一台机器两个地址, 只有 tailnet 口在服务】。omlxc 原来登记的是 LAN 口 ⇒ 探活永远失败 ⇒ 已改指 tailnet 口。⚠ 实测边界: 该端点只能走 tailnet 口 —— 同机 LAN 192.168.77.112:8001 实测 closed, 不可用。
- **`unit-studio-01-splash-8002`** —— 2026-12-07 从 MBP 实测: nc -z -G 2 100.124.50.75 8002 → rc=0 (OPEN)。⚠⚠⚥ 2026-12-07 07:2x 补登记(追加式, 不改上文正文): ⚠ 本条是 unit-studio-01 的第二个 splash 端点(同机的 unit-studio-01-splash = :8001 已在册)⇒ ⇒ 该机 2026-12-01 16:4x 收口记的是「:8001 active-moe + :8002 active-dense 双模正常服务」⇒ ⇒ 此前端点台账只登记了 :8001, 漏了 :8002 ⇒ ⇒ 补登记的原因: 端点池要由 ports.json 派生, 缺这两条(studio-01 与 unit-studio-01 各一条 :8002)会让派生结果丢掉两个口。⚠ bind 沿用兄弟条目 unit-studio-01-splash = 100.124.50.75(该机只绑 tailnet 口), 不是 "*"。
- **`unit-studio-01-mihomo-mixed`** —— ⚠ 2026-11-08/09 mini 侧实测(netstat): *.7890 与 127.0.0.1.7890 都在听 ⇒ mihomo 内核在役; ⚠ 该机同时是【Tailscale 出口/代理跳板】(有 gui 域 ⇒ 有人在用)⇒ ⇒ 它是单位实验网里唯一有代理出口的机器; ⚠ 凭据面: ~/.config/mihomo/config.yaml 644 且含 secret: ⇒ 权限待订正(批次 2)。
- **`unit-studio-01-mihomo-controller`** —— ⚠ 2026-11-08/09 mini 侧实测(netstat): 127.0.0.1.9090 在听 ⇒ mihomo 外部控制器; ⚠ 只绑本机 ⇒ 不跨机可达。
- **`omlx-unit-mac-02`** —— ⚠⚠⚥ 2026-11-08/09 mini 侧实测: omlx 进程在(PID 22189)但 *.8000 是 CLOSED、curl 000 ⇒ ⇒ 【进程活着 ≠ 端口在】⇒ ⇒ 按 fleet-ops 的既有口径登记为 planned(不是 active); ⚠ 端口不听的成因(监管者未查明)归批次 3 的只读诊断; ⚠ 该机两把凭据与 studio-01 同指纹(见 hosts 表 notes)。⚠ 计划口径: hosts.toml 原 note 写 oMLX :8000 在役, 本条按实测改判。⚠⚠⚥ 2026-11-10 06:27 二次订正: 【planned 已过期】—— ⚠ 2026-11-10 实测 lsof ⇒ python3.1 PID 79460 TCP *:8000 LISTEN(绑全接口)⇒ curl 100.124.50.75:8000/v1/models = 401(要 key ⇒ 服务在应答)⇒ ⇒ 改回 active, bind 改回 *。⚠ 该机也有【同名 system LaunchDaemon】com.local.work-agent.studio-omlx(runs=3 ⇒ 被重启过 2 次; ⚠ 谁写的、为什么重启仍未知)⇒ ⇒ 11-08 那条「该机由谁监管」的缺口算有了答案(但因果未查明)。⚠ 该机无哨兵 ⇒ ~/Library/Logs/WorkAgent/sentinel.log 读数是 absent(⇒ 不许折成「它坏了」)。
- **`unit-studio-01-code-server`** —— 2026-11-08 实测: 从 MBP(单位实验网内)nc 192.168.77.112:3000 = OPEN ⇒ code-server 在跑。绑全部接口 ⇒ 只在实验网内可达(家庭网 192.168.31.x 不可达)。⚠⚠⚥ 2026-11-10 06:27 订正: 【绑全部接口】已过期 —— ⚠ lsof 实测 node PID 78519 TCP 100.124.50.75:3000 LISTEN(只绑 tailnet)。⚠⚠⚥ 更要紧: 【端口在 ≠ 服务在应答】—— ⚠ 2026-11-10 06:27 实测 curl 100.124.50.75:3000/ = http=000(8s 超时, 0 字节)⇒ curl 127.0.0.1:3000/ = 000(0.0002s ⇒ 连不上, 因它只绑 tailnet)⇒ ⇒ A-D30(code-server TCP 通但 HTTP 0 字节)【二次复现】: ⚠ 2026-11-10 06:00:44 它又自动起了一次(PID 78519, ps lstart 实测)⇒ 仍然 0 字节 ⇒ ⇒ 从「可疑」变成「可稳定复现」⇒ ⇒ 根因仍未查明(Extension host agent 仍不启动)。⚠ status 保留 active(进程在、端口在听)⇒ ⇒ ⚠ 但【应用层不应答】这一面记在这里 ⇒ ⇒ 不许把两层折成一句「在跑」。
- **`unit-mac-04-omlx-gateway`** —— 2026-12-05 正式上线: LiteLLM 网关, launchd 作业 com.omlx.gateway, 20 条 model_name 路由(coder/coder-fast/coder-next/reasoner/reasoner-lite/vision/vision-large/mythos/mythos-fast/embed + unit-mac-03 与 y7000p 的跨节点路由 + nvidia/glm/longcat 三个云端 Provider)。⚠ 实测监听 127.0.0.1:4000, 对外由 tailscale serve 代理(⚠ 按 MagicDNS 名做 Host 路由 ⇒ 裸 IP 访问得 404)。⚠ 实测端到端: MBP → serve → :9000 按需代理 → mlx_lm 后端 8082 ⇒ 真实回答, 1.14 s。⚠ 配置真身在卷上 /Volumes/Model/omlx/gateway/litellm-config.yaml(含云端 Provider 真 key ⇒ 不进仓库); 仓库只留占位符模板 hosts/unit-mac-04/omlx/gateway/litellm-config.template.yaml。⚠ 网关本身绑回环, 裸 4000 端口不是对外入口。⚠⚠⚥ 2026-12-06 09:0x 订正(实测, 一次真修复): ⚠【serve 配置在 2026-12-05 的 CLI 节点迁移中丢失】—— 迁移换了 tailscaled state ⇒ `tailscale serve status` 变空 ⇒ ⇒ 本条的【对外入口实际中断】(网关绑回环 ⇒ 没有 serve 就只有本机可达)⇒ ⇒ 已按 12-05 原口径复原: `tailscale serve --bg --http=4000 http://127.0.0.1:4000`(仅 tailnet, 未开 funnel)⇒ ⇒ 四项复验: ① 04 自身经 100.106.3.109:4000 → HTTP 200; ② mbp(100.68.80.44)经 http://unit-mac-04.starling-lungfish.ts.net:4000/v1/models → HTTP 200 / 0.16 s / 返回 20 条 model_name; ③ 同端裸 IP 访问 → HTTP 404(Host 路由语义与本条 note 一致); ④ 真实推理 chat/completions(model=coder) → HTTP 200 / 1.90 s / 回答正常 ⇒ ⇒ 端到端与 12-05 记录(1.14 s)同量级。⚠ 遗留(待用户在管理台裁定): ACL 侧 tag:inference 与 tag:client-limited 到 04 只放行 8000/8001/8002/11434,【不含 4000】⇒ ⇒ 舰队自身节点与 mbp-5-rex 用不了这个网关(实测 mini → 04:4000 超时); 目前只有 R1 那三台个人设备(home-mac-02 / mobile-phone-01 / mobile-mac-01)能进 ⇒ ⇒ 另: 本条 bind 旧值 100.73.85.45 是迁移前 IP ⇒ 已改记 100.106.3.109。⚠ 回滚: `tailscale serve --http=4000 off`。⚠⚠⚥ 2026-12-06 09:4x 逐因坐实(把「不通」拆成两个独立的因): ⚠【监听归属已核清】—— netstat 实测本机在听 `100.106.3.109:4000` + `fd7a:…::.4000`(= tailscaled 持有的 serve 监听, root 进程 ⇒ 非 root 的 lsof 查不到) + `127.0.0.1:4000`(LiteLLM 网关, 用户态 python3.1); 而 oMLX 只听 `127.0.0.1:8000` ⇒ ⇒ 【tailnet IP 上只有 4000 在听, 8000 无任何监听】。⚠【ACL 侧 8000 其实已放行】—— 读 04 自己 netmap 的 PacketFilter: 源含 mini(100.93.88.38) 的那条放行 22/8000/8001/8002/11434 ⇒ ⇒ mini → 04:8000 断的因是【绑定】不是 ACL; 而【全部规则里没有任何一条含 4000】⇒ ⇒ mini → 04:4000 断的因是【ACL】不是没服务 ⇒ ⇒ 两条修法各补一半: F7-a=只加 ACL 放行 4000(零节点改动、零重启, 因 serve 已在监听); F7-b=把 oMLX 改绑 100.106.3.109:8000(命中已放行的 8000, 但绕过网关 ⇒ 失去 model_name)。⚠ 绑定面三台三种口径(实测): 01=100.85.78.34:8000 / 02=*:8000 / 04=127.0.0.1:8000。⚠ 详见 work-agent docs/2026-12-06-TAILNET-ACL-EVALUATION.md §F7。⚠⚠⚥ 2026-12-06 09:5x 订正(追加式, ⚠ 不改上文正文): 上文「① 04 自身经 100.106.3.109:4000 → HTTP 200」⚠ **在当前口径下不成立** —— 同一条命令复测 = **HTTP 404**; ⚠ 实测三种形态: **裸 IP = 404、短名 unit-mac-04:4000 = 200、FQDN unit-mac-04.starling-lungfish.ts.net:4000 = 200** ⇒ ⇒ **可达形态 = MagicDNS 名**（⚠ serve 按 Host 做路由; ⚠ 已回原始转录核对: 当时确实跑的是「04 自身 + 裸 IP」且当时返 200 ⇒ ⇒ 不是记错, 是两次测量之间这个行为变了 ⇒ ⚠ serve 配置未动, ⚠ 具体成因未查实 ⇒ ⇒ 以当前实测为准)。⚠ 本条已直接影响巡检设计: work-agent scripts/fleet_connectivity_check.py 新增的 serve_e2e 面**必须用 FQDN**（⚠ 用裸 IP 会永远报 404 ⇒ 假 DOWN）。⚠⚠⚥ 2026-12-06 19:5x 订正(追加式): ⚠【/health 端点自身要 60 秒】—— 实测 `GET http://127.0.0.1:4000/health` = http=200 但 **t=60.007s** ⇒ 短超时的调用方(实测 serve_e2e 用 `-m 4`)会先放弃 ⇒ access 行永不落地 ⇒ 监控上像「没人调用」。⚠ 根因逐条坐实: ① 只有**非本地路由**会被健康检查探测(10 条本地按需槽位带 disable_background_health_check: true ⇒ 被跳过); ② 其中 **5 条指向 :1234**(mini-chat/ocr/vision-lite → 中枢 100.93.88.38:1234; fast/mid → y7000p 100.64.43.36:1234) ⇒ 从 04 实测这两条 :1234 一律 **http=000 / 10 s 超时**, 而中枢本机 127.0.0.1:1234 / 100.93.88.38:1234 / 192.168.77.203:1234 **都在听** ⇒ ⇒ 是 **tailnet ACL 不放行 :1234**(与本条上文 4000 的 ACL 缺口同一族, 不是服务没起); ③ embed-bge 因 litellm 按 **chat** 模式探嵌入模型 ⇒ 必然 400(「bge-m3:latest does not support chat」); ④ 另 2 条是硬错(nvidia 的 deepseek-v4-flash-0731 = **410 已 EOL** / glm-4.7-flash = **401 认证失败**); ⑤ litellm 默认 `HEALTH_CHECK_TIMEOUT_SECONDS=60` ⇒ 整端点被拖到 60 s。⚠ 治理(2026-12-06 19:55 真机生效并复验): 10 条非本地路由的 `model_info` 统一加 `health_check_timeout: 10`, embed-bge 再加 `mode: embedding` ⇒ ⇒ **/health 从 60.007 s → 10.273 s**、`healthy_count` 2→3(embed-bge 转 healthy)、且 **10 个本地槽位水位线零推进 / 加载态 2 模型 32 GB 不变**(F29 口径未破); 模板与真身同步(真身含真 key 不进仓库, 由 scripts/sync_omlx_volume.sh --render-gateway 渲染)。⚠ 未被治理掉的根因仍在: **:1234 的 ACL 缺口**(与 F7 同族, 需管理台)与 **nvidia/glm 两条路由自身失效**(下线或修 key 待用户裁定)。⚠⚠⚥ 2026-12-07 07:2x 订正(追加式, 不改上文正文): ⚠⚠⚥ **上文「② 是 tailnet ACL 不放行 :1234」与「未被治理掉的根因仍在: :1234 的 ACL 缺口」这两个根因判定已被 2026-12-07 实测推翻**。⚠ 订正后的结论: :1234 从 04 不可达**不是 tailnet ACL 缺口**(中枢侧 netmap 已放行 fleet → 中枢 0-65535), **不是 macOS 应用防火墙**(LM Studio 在白名单), **也不是 tailnet 链路**(直连 1ms)⇒ ⇒ 真实阻塞是**「源相关」且「按口」的 tailnet 入站投递过滤** —— 同一中枢, MBP(个人设备全放行那条规则)通, fleet 组(04)不通; ⚠ 04 → 中枢走 LAN 时三口全通, 走 tailnet 时只有 :11434 通 ⇒ ⇒ 这一族「服务没起/没绑/ACL 没放行」的解释已全部排除。⚠ 实测事实(全部 2026-12-07 取得): ① 中枢侧 ACL 其实已放行 —— 中枢 `tailscale --socket=/var/run/tailscale.brew.sock debug netmap` 的 PacketFilter/PacketFilterRules 里 rule 5 的 SrcIPs 含 100.106.3.109(unit-mac-04)/100.124.50.75/100.64.43.36/100.85.78.34/100.93.88.38 ⇒ DstPorts = 100.93.88.38 ports 0-65535; ② 04 → 中枢走 LAN 时全通 —— 04 上 `nc -z -G 2 192.168.77.203 22/1234/11434` 三口 rc=0; ③ 04 → 中枢走 tailnet 时只有 :11434 通 —— 04 上 `nc -z -G 2 100.93.88.38 <port>` 各连 10 次: :11434 10/10, :22 0/10, :1234 0/10, :4000 0/10, :8000/:8001/:8002 0/10; ④ tailnet 路径本身健康 —— 04 上 `tailscale ping --timeout=3s -c 3 100.93.88.38` = `pong from unit-mac-03 (100.93.88.38) via 192.168.77.203:41642 in 1ms`(直连); ⑤ 不是应用防火墙 —— 中枢 `/usr/libexec/ApplicationFirewall/socketfilterfw --listapps` 第 20 项 = `/Applications/LM Studio.app`(Allow incoming connections), LM Studio 实际进程 = `/Applications/LM Studio.app/Contents/MacOS/LM Studio --run-as-service`, 监听 `*:1234`; ⑥ 中枢本机自连正常 —— 中枢 `curl -s --noproxy "*" -m 5 http://100.93.88.38:1234/v1/models` = http=200 t=0.010816s; ⑦ 同目标换源就通 ⇒ 源相关 —— MBP → 中枢 `curl http://100.93.88.38:1234/v1/models` = http=404 t=0.102754s(裸 IP 走 tailscale serve 的 Host 路由), MBP → `http://unit-mac-03.starling-lungfish.ts.net:1234/v1/models`(serve) = http=200 t=0.109161s; ⑧ 中枢已为 :1234 建 serve —— 中枢 `tailscale serve --bg --http=1234 http://127.0.0.1:1234` = `http://unit-mac-03.starling-lungfish.ts.net:1234/ (tailnet only) → proxy http://127.0.0.1:1234`, 回滚 = `tailscale serve --http=1234 off`。⚠ 遗留: 再往下切分需要**root 级抓包/防火墙内省**(中枢无免密 sudo), 当前无法在仓内进一步定位; ⚠ 控制台侧最省事的验证手段: 在 Tailscale ACL 里**改动任意一条规则**(哪怕语义冗余, 例如显式加一条 04 → 中枢 :1234)会**强制全网节点刷新 netmap** ⇒ 若中枢那份 netmap 是陈旧的, 这一步即可解除阻塞。⚠ 详见 fleet-ops docs/PLAN-2026-12-05-unit-site-reliability.md 的 §0.14 §一。 ⚠⚠⚥ 2026-12-07 09:4x 订正(追加式, 不改上文正文): ⚠⚠⚥ **上文那两处根因判定撤回** —— 「② 是 tailnet ACL 不放行 :1234」与「未被治理掉的根因仍在: :1234 的 ACL 缺口」这两个判定本身是对的, 但随后又被「中枢侧 ACL 其实已放行 fleet → 中枢 0-65535」这句话**推翻** ⇒ ⇒ 而那句话**是错的** ⇒ ⇒ 故本条**恢复**「是 ACL 缺口」的判定。
⚠ 错在哪: 上文引的那条 netmap 规则是 `PacketFilter[5]`, 它的 `IPProto = [1]`(**ICMP**) ⇒ 那句 0-65535 **只对 ICMP 生效**; 管 TCP 的是 `PacketFilter[6]`(`IPProto = [6]`), 那里**只有 8000 / 8001 / 8002 / 11434 / 4000 五个单端口** ⇒ ⇒ **无 22, 无 1234** ⇒ ⇒ 上文「中枢侧 ACL 其实已放行 fleet → 中枢 0-65535」这句**撤回**。
⚠ 错因: Tailscale 过滤器**按协议族分规则**, ICMP 规则的 0-65535 **不代表** TCP 的 0-65535 ⇒ ⇒ 上文把一条 ICMP 规则当成了 TCP 规则 ⇒ ⇒ 下面各条证据均为 2026-12-07 09:3x-09:4x 实测。

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| rule[0] = 个人设备组 → 全网全口 | 中枢 `tailscale --socket=/var/run/tailscale.brew.sock debug netmap` ⇒ `PacketFilter[0]` | `IPProto=[6,17,1,58]`; `Srcs` = 100.107.21.123 / 100.65.44.118 / **100.68.80.44**(MBP) + 3 个 v6; `Dsts` = **0.0.0.0/0:0-65535** + **::/0:0-65535** |
| rule[1] = control-01 + 中枢自身 → 中枢(ICMP) | 同上 ⇒ `PacketFilter[1]` | `IPProto=[1]`; `Srcs` = 100.64.110.118(control-01) + 100.93.88.38(中枢自身) + 2 个 v6; `Dsts` = 100.93.88.38:**0-65535** |
| rule[2] = 同源组 → 中枢(TCP) | 同上 ⇒ `PacketFilter[2]` | `IPProto=[6]`; `Srcs` 同 rule[1]; `Dsts` = 100.93.88.38:**22 / 8000 / 8001 / 8002 / 11434** |
| rule[3] = unit-ops-01 → 中枢(ICMP) | 同上 ⇒ `PacketFilter[3]` | `IPProto=[1]`; `Srcs` = 100.111.221.105 + 1 个 v6; `Dsts` = 100.93.88.38:**0-65535** |
| rule[4] = 同源组 → 中枢(TCP) | 同上 ⇒ `PacketFilter[4]` | `IPProto=[6]`; `Srcs` 同 rule[3]; `Dsts` = 100.93.88.38:**22 / 8000 / 8001 / 8002 / 11434** |
| **rule[5] = 舰队组 → 中枢(ICMP only)** ← 上文误读成 TCP 的就是这条 | 同上 ⇒ `PacketFilter[5]` | **`IPProto=[1]`**; `Srcs` = **100.106.3.109**(04) / 100.124.50.75(02) / 100.64.43.36(y7000p) / 100.85.78.34(01) / 100.93.88.38(中枢) + 5 个 v6; `Dsts` = 100.93.88.38:**0-65535** ⇒ ⇒ **这个 0-65535 只对 ICMP 生效** |
| **rule[6] = 同一舰队组 → 中枢(TCP)** ← 真正管 TCP 的那条 | 同上 ⇒ `PacketFilter[6]` | **`IPProto=[6]`**; `Srcs` = **与 rule[5] 完全是同一组**; `Dsts` = 100.93.88.38:**8000 / 8001 / 8002 / 11434 / 4000** ⇒ ⇒ **无 22, 无 1234** |

⇒ ⇒ **TCP 侧对舰队组只放行 5 个口**, `:1234` 与 `:22` **都不在内** ⇒ ⇒ 上文那句「中枢侧 netmap 已放行 fleet → 中枢 0-65535」**只对 ICMP 成立**。

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| **在** TCP 表内的口通 | 04 上 `nc -z -G 2 100.93.88.38 11434` ×10 | **rc=0, 10/10** |
| **不在** TCP 表内的口不通, 且是**静默丢弃**(无 RST ⇒ 不是主机拒绝) | 04 上 `nc -v -z -G 3 100.93.88.38 1234` | **rc=1**; `nc: connectx to 100.93.88.38 port 1234 (tcp) failed: Operation timed out` |
| `:22` 同样不通(中枢**确实在听** sshd ⇒ 排除「服务没起」) | 04 上 `nc -v -z -G 3 100.93.88.38 22` | **rc=1**; `Operation timed out` |
| **换源**就通 ⇒ 源相关由 rule[0] / rule[6] 的差别解释 | MBP 上 `nc -v -G 6 100.93.88.38 1234` | **succeeded**(rc=0) |
| 换源 `:22` 也通 ⇒ 中枢 sshd 活着, 04 的不通**只**因为 ACL | MBP 上 `nc -v -G 4 100.93.88.38 22` | **succeeded**; 回包 `SSH-2.0-OpenSSH_10.3` |
| 走 **LAN**(不过 Tailscale 过滤器)全通 ⇒ 服务侧无问题 | 04 上 `nc -z -G 2 192.168.77.203 1234` | **rc=0** |

⇒ ⇒ 同宿, 同服务, 同源的两条观测只差「口在不在 rule[6] 的 TCP 端口表里」⇒ ⇒ 这就是 **ACL 丢包**, 不是主机拒绝, 不是服务没起, 不是链路问题。

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| 中枢 **在听** :1234 | 中枢 `netstat -an -p tcp` + `grep LISTEN` | `100.93.88.38.1234`(tailscale serve 持有) / `*.1234`(LM Studio) / `fd7a:115c:a1e0::.1234` |
| 中枢 **在听** :11434 / :22 | 同上 | `*.11434`(ollama) / `*.22`(sshd) |
| 中枢 **不在听** :4000 / :8000 / :8001 / :8002 | 同上 + `grep -E '4000|8000|8001|8002'` | **一条都没有**(命中 0 行) |
| ⚠ **连带订正**: 04 → 中枢这 4 个口的 0/10 **不是 ACL 问题**(它们在 rule[6] 的 TCP 表内), 而是**中枢本机无监听** | 04 上 `nc -z -G 2 100.93.88.38 <port>` ×10 | `:4000` **0/10**; `:8000` **0/10**; `:8001` **0/10**; `:8002` **0/10**; ⚠ 而 MBP(走 rule[0] 全放行)打这 4 个口**同样 0/10**(rc=1) ⇒ ⇒ 两条源都不通 ⇒ ⇒ 归因是**中枢本机无监听**, 与 ACL 无关 |
| 中枢应用防火墙**不是**阻塞点 | 中枢 `socketfilterfw --listapps` | 白名单**第 20 项** = `/Applications/LM Studio.app`(Allow incoming connections) ⇒ ⇒ LM Studio 在白名单, 不是它拦的 |

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| **rule[6] = 同一舰队组 → y7000p(TCP)** 同型 | y7000p `tailscale.exe debug netmap` ⇒ `PacketFilter[6]` | `Srcs` = 与中枢 rule[6] 同一组(100.106.3.109 / 100.124.50.75 / 100.64.43.36 / 100.85.78.34 / 100.93.88.38 + 5 个 v6); `Dsts` = 100.64.43.36:**8000 / 8001 / 8002 / 11434 / 4000** ⇒ ⇒ **同样无 1234, 无 22** |
| 04 → y7000p 与 04 → 中枢**完全同型** | 04 上 `nc -z -G 2 100.64.43.36 <port>` | `:1234` **0/10**; `:11434` **3/3** |

⇒ ⇒ **两台目标机是同一个缺口**: 舰队组的 TCP 规则里没有 `1234`(也没有 `22`)。

| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| y7000p **可 ssh** ⇒ 此前「y7000p 无 ssh 入口」不成立 | `ssh -o BatchMode=yes y7000p` + `cmd /c hostname & ver` | 主机名 `xia-y7000p`, Windows 11 build **10.0.26300.9974** |
| 别名**不在** fleet 生成配置里, 而在默认 `~/.ssh/config` | `ssh -G y7000p` | hostname **100.64.43.36** / user **xia** / port 22; ⚠ `grep -c y7000p generated/ssh_config.fleet` = **0** |
| y7000p 的 :1234 在听, 且 MBP **已经连上** | y7000p `netstat -ano` + `findstr 1234` | `0.0.0.0:1234 LISTENING` PID **36276**; ⚠ 多条 `100.68.80.44 → 100.64.43.36:1234` 处于 TIME_WAIT ⇒ MBP 已连上 |
| y7000p 本机 :1234 返回**真实模型清单** | MBP `curl -m 8 http://100.64.43.36:1234/v1/models` | **http=200** / 0.103104 s / **64** 个 model id, 含 `google/gemma-4-e4b` / `glm-ocr` / `qwen/qwen3-vl-4b` / `qwen/qwen3.5-9b` / `google/gemma-4-12b-qat` |

⇒ ⇒ y7000p 侧**服务好, 监听在, 模型清单真实** ⇒ ⇒ 缺的**只有**那条 TCP 1234 的 ACL 放行。

⇒ ⇒ **`:1234` 从舰队节点不可达的唯一原因是 Tailscale ACL**: TCP 规则对「舰队组」未放行 `1234`(也不含 `22`)⇒ ⇒ SYN 被包过滤器**静默丢弃**(`Operation timed out`, 无 RST)⇒ ⇒ **修法唯一且简单**: 在 Tailscale 控制台给「舰队组 → 中枢 / y7000p」的 **TCP** 规则补上 `1234`(若要 ssh 则补 `22`)⇒ ⇒ **用户最初的裁决「`:1234` 放开吧」是对的** ⇒ ⇒ ⚠ 这是**控制台动作**(本机无 Tailscale API token, 也无 ACL 策略源)⇒ ⇒ **需用户执行**。
⚠⚠⚥ **撤回 root 级抓包挂起项**: 上文把「再往下切分」挂到中枢 root 级抓包/防火墙内省(中枢**无免密 sudo**)⇒ ⇒ **该挂起项撤回** ⇒ ⇒ 根因已在**控制台 ACL 的 TCP 规则**这一层定位(rule[6] + A/B 对照), **不需要** root 级抓包 ⇒ ⇒ 需要的是**控制台动作**, 不是现场内省。

⚠⚠⚥ **中枢 LM Studio 的现状更正(2026-12-07 新增事实, 补记)**:
| 事实 | 命令 / 行号 | 结果 |
|---|---|---|
| 中枢 LM Studio **本地零模型** | 中枢 `lms ls` | `You have not downloaded any models yet.` |
| 模型目录**无任何已下载模型** | 中枢 `ls -la ~/.lmstudio/models` | 只有 `ggml-org/GLM-OCR-GGUF/downloading_*.part` 两个**半成品**(下载中), 无一个完整模型 ⇒ ⇒ 早前观察到的 56 个模型**全部来自 LM Link 远程池**, 不是本地权重 |
| LM Link 远程池**反复掉线** | 中枢 `grep -c peer_keepalive_timeout ~/.lmstudio/server-logs/2026-12/2026-12-07.1.log` | **10**; 原文 `LM Link connection entered error state peer_keepalive_timeout` |
| `downloadsFolder` 原指向的 `/Volumes/Lex` **已物理移除** | 中枢 `diskutil list external` / `ls -d /Volumes/Lex` | `diskutil list external` **输出为空**; `ls: /Volumes/Lex: No such file or directory` ⇒ ⇒ 原路径的下载必然 `EACCES: permission denied, mkdir ...` |
| 已改指本地目录 | 中枢 `grep downloadsFolder ~/.lmstudio/settings.json` | `"downloadsFolder": "/Users/xiamingxing/.lmstudio/models"`; 备份 `~/.lmstudio/settings.json.bak-20261207T013054Z` ⇒ ⇒ ⚠ 改指后下载已能落盘(见「模型目录」那一行的 `.part` 半成品) |
| ⚠ 中枢的应用防火墙**不是**阻塞点 | 中枢 `socketfilterfw --listapps` | LM Studio 在白名单**第 20 项**(Allow incoming connections) ⇒ ⇒ 不是它拦的 |

⚠ 详见 fleet-ops docs/PLAN-2026-12-05-unit-site-reliability.md 的 §0.14 §一(同批事实的第二版口径)。
- **`unit-mac-04-omlx-router`** —— 2026-12-05 正式上线: oMLX 按需自启代理, launchd 作业 com.omlx.autostart。网关把 oMLX 路由指到 http://127.0.0.1:9000/<key>/v1; 代理收到请求时若对应模型后端没起就自动 omlx serve <key> 并等加载好(冷启动 60-90 s)。⚠ 23 个槽位的实际端口是 8081-8089 / 8181-8194(由 models.json 的 models.<key>.port 定义), 全部按需拉起不常驻(128 GB 装不下全常驻); 常驻集 = coding + reasoning(约 32 GB, 由 com.omlx.resident 保活)。⚠ 只绑回环 ⇒ 仅本机可达(不登记为对外服务端口)。
- **`compute-i9-01-lm-studio`** —— ⚠ 2026-11-08 实测: tcp closed(该机 22 通但 1234 没在听) ⇒ 登记为 planned; 真要用它得先把 LM Studio 拉起来。
- **`compute-i9-01-respire-origin`** —— unit-node-04 的 Respire 本地 HTTP 源站，现场 /ready 返回数据库就绪。
- **`compute-i9-01-lb-worker`** —— 2026-12-05 实测仅监听 Tailnet 地址的 TCP 8080。i9 本机通过该地址及家庭 M6 经 Tailnet 请求 /health 均返回 HTTP 200，回环连接被拒。
- **`y7000p-lm-studio`** —— 2026-11-08 实测 /v1/models 200 ⇒ 推理可用(ollxc 的 y7000p 后端正是它)。
- **`bot-01-ssh`** —— 2026-11-08 实测 tcp open ⇒ 实验网网关在位(LAN 口 192.168.77.21 亦通)。
- **`bot-01-lb-worker`** —— 2026-12-04 单位有线核验：TCP 0.0.0.0:8080 监听，M4 的 GET /health 返回 lb-task/0.1、worker_id=bot-01 和 ok=true。此登记仅记录服务端点，派工沿既有独立准入。
- **`bot-02-lb-worker`** —— 2026-12-04 单位有线核验：TCP 0.0.0.0:8080 监听，M4 的 GET /health 返回 lb-task/0.1、worker_id=bot-02 和 ok=true。此登记仅记录服务端点，派工沿既有独立准入。
- **`bot-03-lb-worker`** —— 2026-12-04 单位有线核验：TCP 0.0.0.0:8080 监听，M4 的 GET /health 返回 lb-task/0.1、worker_id=bot-03 和 ok=true。此登记仅记录服务端点，派工沿既有独立准入。
- **`bot-04-lb-worker`** —— 2026-12-04 单位有线核验：TCP 0.0.0.0:8080 监听，M4 的 GET /health 返回 lb-task/0.1、worker_id=bot-04 和 ok=true。此登记仅记录服务端点，派工沿既有独立准入。
- **`bot-06-lb-worker`** —— 2026-12-04 单位有线核验：TCP 0.0.0.0:8080 监听，M4 的 GET /health 返回 lb-task/0.1、worker_id=bot-06 和 ok=true。此登记仅记录服务端点，派工沿既有独立准入。
- **`bot-05-pbs`** —— 2026-12-04 单位有线核验：TCP *:8007 监听，固定 bot-05 证书和地址验证 TLS 后，受保护的 PBS API 返回 HTTP 401。UM870 仍通过既有访问使用 backup1。
- **`exec-host-01-pve-web-ui`** —— ⚠ 2026-11-08 实测: 从 MBP(单位实验网内)nc 192.168.77.10:8006 = OPEN; 从 mini(家庭网 192.168.31.x)不可达 ⇒ 【只在实验网内可达】, 家里不要直连。
- **`vm-code-01-lb-worker`** —— 单位实验 LAN 内的代码工作器。应用访问限于已有业务准入。运维中枢 infra-ops-01 的固定 unit-lan 采集键 vm-code-01 请求 GET /health，2026-11-27 实测 HTTP 200。此登记仅覆盖 LAN 应用入口。
- **`vm-browser-01-lb-worker`** —— 单位实验 LAN 内的浏览器工作器。应用访问限于已有业务准入。运维中枢 infra-ops-01 的固定 unit-lan 采集键 vm-browser-01 请求 GET /health，2026-11-27 实测 HTTP 200。此登记仅覆盖 LAN 应用入口。
- **`nas-web`** —— 2026-10-22 盘点: nginx 1.24.0 在听(web 管理面, 曾 HTTP_VERIFIED)。⚠ 2026-11-08 从同 LAN 的 mini 实测 80 端口 closed ⇒ 登记为 planned; 【不可达 ≠ 不存在】(疑关机/离线), 待实物确认。
- **`nas-admin-api`** —— 2026-10-22 盘点: 有管理 API(HTTP 容量接口曾返回 451)。⚠ 2026-11-08 从同 LAN 的 mini 实测 5000 端口 closed ⇒ 登记为 planned; 【不可达 ≠ 不存在】(疑关机/离线), 待实物确认。
- **`infra-net-01-coredns`** —— 235H 试点权威 DNS 主节点。通过本机 Tailnet 地址检查私有区域的 A 记录与 SOA 序列。
- **`infra-ops-01-coredns`** —— 235H 试点权威 DNS 副节点。通过本机 Tailnet 地址检查私有区域的 A 记录与 SOA 序列。
- **`infra-ops-01-ops-origin`** —— 运维中枢摘要源站。网络中枢经 Tailnet 读取 /healthz 与 /summary，并在现有私有 HTTPS 上提供 /readyz 和 /ops/summary。源站按来源限制，消费端使用代理入口。
- **`infra-ops-01-ops-origin-lan`** —— 运维中枢的单位 LAN 只读摘要源站，提供 /healthz 和 /summary，沿用现役来源限制。
- **`infra-ops-01-controlplane-proxy-local`** —— Tailscale 控制面代理回环前端，仅供本机使用。
- **`infra-ops-01-controlplane-proxy-lan`** —— Tailscale 控制面代理单位 LAN 前端，按现役来源白名单限制访问。
- **`infra-ops-01-proxy-tunnel-sv`** —— 控制面代理的本机回环隧道，由 ts-proxy-tunnel-sv.service 管理。
- **`infra-ops-01-proxy-tunnel-wg-hk`** —— 控制面代理的本机回环隧道，由 ts-proxy-tunnel-wg-hk.service 管理。
- **`unit-mac-04-omlx`** —— oMLX 原生 API 仅监听本机回环。现场未认证请求返回 401，认证成功返回 200。外置 Model 卷未接入时已验证由内置模型提供备用推理。
- **`infra-ops-01-wireguard-v4`** —— A 现有 WireGuard 的 IPv4 UDP 监听，由本机监听审计核对。
- **`infra-ops-01-wireguard-v6`** —— A 现有 WireGuard 的 IPv6 UDP 监听，由本机监听审计核对。
- **`infra-net-01-ops-https`** —— 235H 私有运维入口。健康检查校验系统解析、登记证书、网关存活、中央采集就绪和摘要来源 unit-mac-03。
- **`unit-mac-03-hawkui-fleet`** —— HawkUI-Fleet 多机运维面板宿主。unit-mac-03 是 fleet-ops 采集中枢(state.json 真源写方), 本端点与采集同源, 面板读数不跨机复制。2026-12-09 实测绑定 127.0.0.1:3000, 对外经 Tailscale Serve 以 svc:hawkui-fleet 发布(tailnet only), 不开公网端口。⚠ 面板自带 /api/exec 写端点, Serve 发布面沿用该鉴权边界, 后续如需收口须另做决策。
- **`unit-mac-03-world-observatory`** —— 世界观察台 V0.1(只读战略驾驶舱)宿主。unit-mac-03 上有 genesis-collaboration 工作区副本, 观察台直接读取本机 mailbox/evidence/status, 不经跨机拉取。2026-12-09 实测绑定 127.0.0.1:18633, GET-ONLY + Host 白名单(仅 127.0.0.1/localhost); 对外经 Tailscale Serve 以 svc:world-observatory 发布时由 Serve 按 MagicDNS 名回写 Host 以通过白名单。⚠ 观察台无写端点, 符合只读边界。
- **`infra-ops-01-loopback-tcp-18080`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-ops-01-loopback-tcp-18500`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-ops-01-loopback-tcp-18690`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-6053`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-9090`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-9210`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17800`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17801`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17802`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17803`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17804`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17805`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17806`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17807`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17808`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17809`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17810`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17811`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17812`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-17813`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-net-01-loopback-tcp-18640`** —— 2026-12-30 listener 对账补登：本机已在听的纯回环 TCP 端口（仅 127.0.0.1，不新增任何对外暴露；A 实验安全补登）。service 参考同端口已登记项。
- **`infra-ops-01-tailnet-tcp-8080`** —— 2026-12-31 listener 对账补登：经 ss 核实进程归属后的本机已监听绑定（不新增暴露，仅补齐清单声明）。
- **`infra-ops-01-lan-tcp-9443`** —— 2026-12-31 listener 对账补登：经 ss 核实进程归属后的本机已监听绑定（不新增暴露，仅补齐清单声明）。
- **`infra-ops-01-udp-43432-v4`** —— 2026-12-31 listener 对账补登：经 ss 核实进程归属后的本机已监听绑定（不新增暴露，仅补齐清单声明）。
- **`infra-ops-01-udp-43432-v6`** —— 2026-12-31 listener 对账补登：经 ss 核实进程归属后的本机已监听绑定（不新增暴露，仅补齐清单声明）。
- **`infra-net-01-lan-tcp-7890`** —— 2026-12-31 listener 对账补登：经 ss 核实进程归属后的本机已监听绑定（不新增暴露，仅补齐清单声明）。
- **`infra-net-01-loopback-mixed-7890`** —— 2026-12-31 listener 对账补登：经 ss 核实进程归属后的本机已监听绑定（不新增暴露，仅补齐清单声明）。
