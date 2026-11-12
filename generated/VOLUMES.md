# 外置卷角色台账（自动生成）

> 由 `tools/inventory_gen.py` 从 `inventory/hosts.toml` 生成 —— **请勿手改**。
> ⚠ **卷名不是身份，UUID 才是**；⚠ 挂载点会随卷改名而漂 ⇒ ⇒ 各机脚本按**角色**解析（`tools/volume_resolve.py`），不许写死 `/Volumes/<卷名>/`。

共 **5** 条卷登记。

| 卷 | 机器 | 角色 | UUID | 挂载点 | 协议 | 容量 | 状态 |
|---|---|---|---|---|---|---|---|
| `control-01-models` | `control-01` (mini-home-01) | `models` | `9AD4869E-03A0-4B0D-AE0E-FCFB81F5D739` | `/Volumes/Model` | USB | 1.0 TB | mounted |
| `control-01-weights` | `control-01` (mini-home-01) | `weights` | `69B4517B-C234-404A-B774-2D693E87EB33` | `/Volumes/Data` | USB | 2.0 TB | mounted |
| `infer-01-aux` | `infer-01` (mbp-master) | `aux` | `C4FC43D7-9D3D-3BB5-BF99-02A89239B019` | `/Volumes/USBDISPLAY` | USB | 0.0 GB | mounted |
| `infer-01-models` | `infer-01` (mbp-master) | `models` | `74AFF121-F175-4001-BC1B-41108B19DB9B` | `/Volumes/Model` | PCI-Express | 2.0 TB | mounted |
| `infer-01-store` | `infer-01` (mbp-master) | `store` | `BE36F523-A385-4ABD-B469-283AD2AF05A3` | `/Volumes/MODEL-STORE` | USB | 2.0 TB | mounted |

## 每条卷的备注（含命名陷阱）

- **`control-01-models`** —— ⚠ 2026-11-10 14:2x 实测（mini · APFS · USB · 1.0 TB · SSD）。⚠ ⚠ 同名不同物：MBP 上那块是 Lexar NM1090 PRO 2 TB PCIe（登记见 infer-01-models）。⚠ ⚠ mini-retained-20261019/ 实测 0 B（文档记的 82.6 G 不在 ⇒ 待裁决）。⚠ ⚠ 这块盘没有 LMStudio/ ⇒ ⇒ omostation-omlxc 的 30 条 git 跟踪软链在 mini 上 30/30 全断。
- **`control-01-weights`** —— ⚠ 2026-11-10 14:47 用户拍板「原地改卷名, 内容不动」⇒ /Volumes/Lex ⇒ /Volumes/Data（⚠ UUID 不变 · ⚠ 数据指纹逐项相同：759,099 文件 / 19,540,128 KB）。⚠⚠⚥ 【⚠ 腾空前置条件不成立】：⚠ omlx-weights 116 G 是 mini 推理权重的唯一副本，而 MBP 的 MODEL-STORE/macmini-lex-backup 里【没有它】⇒ ⇒ 无备份 ⇒ ⇒ 「先删后补」会丢 116 G。⚠ ⚠ 活依赖只有一条：~/.local/share/magpie-webdav ⇒ ⇒ 改软链即可，不必改 plist。⚠ ⚠ rsrs/credentials.txt 躺在可拔卷上（⚠ 凭据纪律问题，待处置）。
- **`infer-01-models`** —— ⚠⚠⚥ 2026-11-10 实测（MBP · disk7s1 · APFS · PCI-Express · 2.0 TB · SSD）：⚠ UUID 74AFF121-F175-4001-BC1B-41108B19DB9B。⚠ ⚠ 【同名不同物】：mini 那块是 1.0 TB USB SSD（UUID 9AD4869E…），这块是 2 TB PCIe ⇒ ⇒ 【别按名字判身份】。⚠ ⚠ LMStudio/ 可读（39 项）· 1.9 Ti 用了 89%。⚠ ⚠ §5.79 记过这块盘会 open() 挂死（⚠ 2026-11-07 实测）⇒ ⇒ 那批软链指向它。
- **`infer-01-store`** —— ⚠ 2026-11-10 实测（MBP · disk5s1 · APFS · USB · 2.0 TB · SSD）。⚠⚠⚥ 【⚠ 它不是 mini 那块盘的备份】：⚠ macmini-lex-backup 里【没有 omlx-weights】（⇒ mini 的 116 G 权重无备份）· ⚠ 且它的 magpie-webdav 是 38 G 旧快照（mini 侧现 19 G）⇒ ⇒ 【先删后补】会丢 116 G。⚠ ⚠ §5.79 记过这块盘也 open() 挂死（2026-11-07 实测）· ⚠ 物理盘 = RTL9210B-CG（⚠ 设备号会漂 ⇒ 判身份按 UUID）。
- **`infer-01-aux`** —— ⚠ 2026-11-10 实测（MBP · disk8 · USB · 8.3 MB）。⚠ ⚠ 它在 2026-11-07 与两块 2TB SSD 一起出现 open() 挂死（⇒ 那次故障在【物理外置介质这一层】，不是「盘坏了」）⇒ ⇒ 登记它是为了【别把它当成一块大盘】。

## 依赖面（挂在卷上的活依赖）

| 卷 | 类型 | 路径 | 期望 | 为什么 |
|---|---|---|---|---|
| `control-01-models` | dir | `<挂载点>/models` | `—` | 模型主库的实体 |
| `control-01-weights` | symlink | `~/.local/share/magpie-webdav` | `{mount}/magpie-webdav` | rclone serve webdav 的数据根 ⇒ ⚠ 卷改名后它是最先断的一条 |
| `control-01-weights` | contains | `~/.config/omlxc/config.toml` | `{mount}/omlx-weights` | omlxc 的权重 placement（⚠ 那 116G 的地址） |
| `control-01-weights` | dir | `<挂载点>/omlx-weights/lmstudio` | `—` | mini 推理权重的实际根 |
| `control-01-weights` | dir | `<挂载点>/magpie-webdav` | `—` | WebDAV 数据的实体 |
| `infer-01-models` | dir | `<挂载点>/LMStudio` | `—` | MBP 的模型库实体（⚠ 那 30 条 git 跟踪软链指向它里面） |
