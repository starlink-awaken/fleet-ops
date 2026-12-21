# 外置卷角色台账（自动生成）

> 由 `tools/inventory_gen.py` 从 `inventory/hosts.toml` 生成 —— **请勿手改**。
> ⚠ **卷名不是身份，UUID 才是**；⚠ 挂载点会随卷改名而漂 ⇒ ⇒ 各机脚本按**角色**解析（`tools/volume_resolve.py`），不许写死 `/Volumes/<卷名>/`。

共 **8** 条卷登记。

| 卷 | 机器 | 角色 | UUID | 挂载点 | 协议 | 容量 | 状态 |
|---|---|---|---|---|---|---|---|
| `control-01-models` | `control-01` (home-mac-01) | `models` | `9AD4869E-03A0-4B0D-AE0E-FCFB81F5D739` | `/Volumes/Model` | USB | 1.0 TB | mounted |
| `infer-01-aux` | `infer-01` (mobile-mac-01) | `aux` | `C4FC43D7-9D3D-3BB5-BF99-02A89239B019` | `/Volumes/USBDISPLAY` | USB | 0.0 GB | mounted |
| `infer-01-store` | `infer-01` (mobile-mac-01) | `store` | `BE36F523-A385-4ABD-B469-283AD2AF05A3` | `/Volumes/MODEL-STORE` | USB | 2.0 TB | not-mounted |
| `infer-01-weights` | `infer-01` (mobile-mac-01) | `weights` | `A967C413-E7EC-4E4F-B195-577EE3AA8AAB` | `/System/Volumes/Data` | internal | 2.0 TB | mounted |
| `studio-01-models` | `studio-01` (unit-mac-01) | `models` | `7B762734-0E1B-4E2B-92EA-D32641384578` | `/Volumes/SHAREDMODEL` | — | — | not-mounted |
| `studio-01-weights` | `studio-01` (unit-mac-01) | `weights` | `69B4517B-C234-404A-B774-2D693E87EB33` | `/Volumes/Data` | USB | 2.0 TB | not-mounted |
| `unit-mac-04-aux` | `unit-mac-04` (unit-mac-04) | `aux` | `123E6409-F3CC-4154-B5C3-94952AF1DCDF` | `/Volumes/TimeMachine` | USB | 1000.0 GB | mounted |
| `infer-01-models` | `unit-mac-04` (unit-mac-04) | `models` | `74AFF121-F175-4001-BC1B-41108B19DB9B` | `/Volumes/Model` | PCI-Express | 2.0 TB | mounted |

## 每条卷的备注（含命名陷阱）

- **`control-01-models`** —— ⚠ 2026-11-10 14:2x 实测（mini · APFS · USB · 1.0 TB · SSD）。⚠ ⚠ 同名不同物：MBP 上那块是 Lexar NM1090 PRO 2 TB PCIe（登记见 infer-01-models）。⚠ ⚠ mini-retained-20261019/ 实测 0 B（文档记的 82.6 G 不在 ⇒ 待裁决）。⚠ ⚠ 这块盘没有 LMStudio/ ⇒ ⇒ omostation-omlxc 的 30 条 git 跟踪软链在 mini 上 30/30 全断。
- **`studio-01-weights`** —— ⚠ 2026-12-02 台账迁移（原 id=control-01-weights · host=control-01 · UUID 69B4517B… 不变）：按 2026-11-14 用户裁决，2 TB 盘已挪离 mini、计划直接挂给 studio-01 ⇒ 本条迁到 studio-01 名下（host=studio-01 · id=studio-01-weights · role 保持 weights ⇒ 避开 (studio-01,models) 唯一性冲突）。⚠ 挂上后须按 UUID 69B4517B… 认身份并重估 role/deps（⚠ 116 G 唯一副本的风险在挂上并校验前不解除）。⚠ 2026-12-02 复核：studio 侧 /Volumes 仍只有内置盘 ⇒ 本卷仍未挂 ⇒ 维持 not-mounted（⚠ 读不到 ≠ 坏了）。⚠ 2026-11-10 14:47 用户拍板「原地改卷名, 内容不动」⇒ /Volumes/Lex ⇒ /Volumes/Data（⚠ UUID 不变 · ⚠ 数据指纹逐项相同：759,099 文件 / 19,540,128 KB）。⚠⚠⚥ 【⚠ 腾空前置条件不成立】：⚠ omlx-weights 116 G 是 mini 推理权重的唯一副本，而 MBP 的 MODEL-STORE/macmini-lex-backup 里【没有它】⇒ ⇒ 无备份 ⇒ ⇒ 「先删后补」会丢 116 G。⚠ ⚠ 活依赖只有一条：~/.local/share/magpie-webdav ⇒ ⇒ 改软链即可，不必改 plist。⚠ ⚠ rsrs/credentials.txt 躺在可拔卷上（⚠ 凭据纪律问题，待处置）。⚠⚠ 2026-11-12 21:3x 实测：换机后此卷不在 mini（/Volumes 无 Data ⇒ state 改 not-mounted · ⚠ 读不到 ≠ 坏了）。⚠⚠ 2026-11-14 用户裁决：盘已挪离 mini，计划【直接挂给 studio-01】⇒ ⇒ 挂上后按 UUID 69B4517B… 认身份，届时把这条迁到 studio-01 名下并重估 role/deps（⚠ 116 G 唯一副本的风险在挂上并校验前不解除）。
- **`infer-01-models`** —— 2026-12-04 从 MBP 安全弹出后接入 unit-mac-04。Studio 实测 APFS 挂载和卷 UUID，Qwen 外置模型 13 个文件摘要一致，独立 oMLX 真实推理通过。正式 oMLX 后台仍需 macOS 可移除宗卷授权。保留原卷登记 ID 和 UUID。
- **`unit-mac-04-aux`** —— ⚠ 2026-12-05 实测（unit-mac-04 · disk4 物理盘 EZEX-60WN4A2 · 1.0 TB USB 固定盘 · 非磁带 → APFS 容器 disk5 → 卷 TimeMachine · UUID 123E6409-F3CC-4154-B5C3-94952AF1DCDF）。⚠ 实测占用仅 964 KiB（只有 .Spotlight-V100 索引与 .fseventsd, 无任何备份数据）⇒ ⇒ 它【不是】Time Machine 目标盘, 只是卷名恰为 TimeMachine：tmutil destinationinfo = 'No destinations configured' + /Library/Preferences/com.apple.TimeMachine 仅 PreferencesVersion=6。⚠ 接入痕迹 = 12-04 14:28（Spotlight 索引）/ 16:11（fseventsd）⇒ 与 2026-12-04 模型盘迁往 unit-mac-04 同日。⚠ 登记它是为了消解面板『现场多出未登记卷(TIMEMACHINE)』告警（该告警为真：台账确实漏登记了现场在挂的外置盘）⇒ ⇒ 登记 ≠ 承认它有业务角色。⚠ 若日后拿它做备份目标盘, 需先 tmutil destinationinfo 确认已配置, 再改 capacity_managed。
- **`infer-01-weights`** —— 2026-12-20 magpie 池治理: 本机 splash 常驻需要 weights 角色可解析, 此前 infer-01 未登记该角色导致 lms-resident 每轮让路
- **`infer-01-store`** —— ⚠ 2026-11-10 实测（MBP · disk5s1 · APFS · USB · 2.0 TB · SSD）。⚠⚠⚥ 【⚠ 它不是 mini 那块盘的备份】：⚠ macmini-lex-backup 里【没有 omlx-weights】（⇒ mini 的 116 G 权重无备份）· ⚠ 且它的 magpie-webdav 是 38 G 旧快照（mini 侧现 19 G）⇒ ⇒ 【先删后补】会丢 116 G。⚠ ⚠ §5.79 记过这块盘也 open() 挂死（2026-11-07 实测）· ⚠ 物理盘 = RTL9210B-CG（⚠ 设备号会漂 ⇒ 判身份按 UUID）。⚠⚠ 2026-11-14 实测：盘不在 MBP 系统视野（external physical 只有 USBDISPLAY 与 Model 的物理盘）⇒ state 改 not-mounted（⚠ 读不到 ≠ 坏了 · ⚠ 可能没插 ⇒ ⇒ macmini-lex-backup 此刻也不可达）。
- **`infer-01-aux`** —— ⚠ 2026-11-10 实测（MBP · disk8 · USB · 8.3 MB）。⚠ ⚠ 它在 2026-11-07 与两块 2TB SSD 一起出现 open() 挂死（⇒ 那次故障在【物理外置介质这一层】，不是「盘坏了」）⇒ ⇒ 登记它是为了【别把它当成一块大盘】。
- **`studio-01-models`** —— ⚠ UUID 与挂载点来自 work-agent 仓 config/studio.json 的 volume_uuid 声明（2026-10-20 核验快照）。⚠ 2026-11-10 实测：studio 的外置卷【全部未挂载】（/Volumes 只有内置盘）⇒ daemon plist 里的 /Volumes/SHAREDMODEL/lmstudio 读不到 ⇒ omlx 跳过它仍正常起（内置 87 G 兜底 ⇒ D5）。⚠ protocol 与 size_bytes 未实测 ⇒ 不登记（⚠ 不凭空补全）。⚠⚠ 2026-11-14 计划变化：mini 的 2 TB 权重盘（⚠ 2026-12-02 起该条目已迁为 studio-01-weights）将挂到本机 ⇒ ⇒ 届时外置卷格局重估（⚠ 与本卷【不是同一块】）。⚠⚠ 2026-11-14 探测：studio 经 tailnet（studio-ts/studio-home-01 ⇒ 100.74.244.58）SSH 超时 ⇒ ⇒ 无法实测（⚠ 探不到 ≠ 卷状态变了 ⇒ 维持 2026-11-10 读数）。⚠⚠ 2026-12-01 复测（studio 已在线，SSH 经 studio-ts 实测）：/Volumes 仍只有内置盘、external physical 为空 ⇒ 外置卷【仍未挂】（含 SHAREDMODEL 与计划挂入的 2TB 权重盘）⇒ 维持 not-mounted。

## 依赖面（挂在卷上的活依赖）

| 卷 | 类型 | 路径 | 期望 | 为什么 |
|---|---|---|---|---|
| `control-01-models` | dir | `<挂载点>/models` | `—` | 模型主库的实体 |
| `studio-01-weights` | symlink | `~/.local/share/magpie-webdav` | `{mount}/magpie-webdav` | rclone serve webdav 的数据根 ⇒ ⚠ 卷改名后它是最先断的一条 |
| `studio-01-weights` | contains | `~/.config/omlxc/config.toml` | `{mount}/omlx-weights` | omlxc 的权重 placement（⚠ 那 116G 的地址） |
| `studio-01-weights` | dir | `<挂载点>/omlx-weights/lmstudio` | `—` | 推理权重的实际根（⚠ 挂载后归 studio-01 名下） |
| `studio-01-weights` | dir | `<挂载点>/magpie-webdav` | `—` | WebDAV 数据的实体 |
| `infer-01-models` | dir | `<挂载点>/LMStudio/lmstudio-community/Qwen3-4B-Instruct-2507-MLX-4bit` | `—` | Studio 已验证文件内容及外置盘原生推理的目标模型 |
| `studio-01-models` | contains | `/Library/LaunchDaemons/com.local.work-agent.studio-omlx.plist` | `{mount}/lmstudio` | omlx daemon 的外置模型目录（D5 · 卷不在时 omlx 跳过它仍起） |
