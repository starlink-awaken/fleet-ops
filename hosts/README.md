# hosts/ —— 各机"专属文件"的仓库落点

`inventory/hosts.toml` 记的是**事实**（这台机是谁、在哪、什么角色）；
`hosts/<host-id>/` 记的是**这台机专属的、要落到那台机上的文件**（脚本、配置、作业模板）。

为什么要单独一个目录：
- 这些文件**不属于车队通用配置**，不能塞进 `config/` 或 `probes.d/`（那些是所有机共用的口径）。
- 它们**原来只活在目标机上**（外接卷 / 手工 ssh 改的），一换盘或重装就整份丢失。
  2026-12-05 实测：unit-mac-04 卷上的 oMLX CLI 有两处致命失效（shebang 指向不存在的
  `/opt/homebrew/bin/python3`、`build_cmd` 用裸命令调 `mlx_lm.server`），修完之后如果还只
  留在卷上，下次换盘照样白修一遍。
- 放进仓库后，"仓库 = 真源、目标机 = 部署产物"，漂移可以用脚本查出来。

## 目录约定

```
hosts/<host-id>/
  README.md        这台机这份副本是什么、怎么同步、怎么校验
  bin/             要落到目标机 PATH 上的可执行文件
  conf/            配置文件(SSOT)
  gateway/         网关配置
  launchd/         launchd 作业模板(占位符 __HOME__ / __OMLX_ROOT__)
```

## 同步

每台机配一个同步脚本（本仓现有：`scripts/sync_omlx_volume.sh` 与 `scripts/sync_unit_mac03.sh`）：

```bash
scripts/sync_omlx_volume.sh --check    # 只查漂移，不写任何东西
scripts/sync_omlx_volume.sh             # 同步 + 装 launchd 作业

scripts/sync_unit_mac03.sh --check     # 同上(unit-mac-03 的 LM Studio 常驻守护)
scripts/sync_unit_mac03.sh              # 同步 + 装 launchd 作业
```

`--check` 有漂移时退出码为 1，可以挂到巡检里。

⚠ 落点的域不同：`scripts/sync_omlx_volume.sh` 装的是 unit-mac-04 的**系统域**作业（需要 sudo），
`scripts/sync_unit_mac03.sh` 装的是 unit-mac-03 的**用户域** LaunchAgent（`~/Library/LaunchAgents`，不需要 sudo）。
⇒ ⇒ 后者若 bootstrap 失败，脚本会明确报出需要人工执行的那一条命令，不会假装成功。

## 密钥

**密钥不进仓库**。需要真值的配置文件（如带云端 Provider api_key 的网关配置），
仓库里只放**占位符模板**，真值留在目标机上，由同步脚本从机-local 密钥文件渲染。
