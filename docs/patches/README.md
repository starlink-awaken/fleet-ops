# 给其他仓库的补丁(未应用)

这些补丁针对**不属于 fleet-ops** 的仓库,fleet-ops 不替它们做主。由对应仓库的负责人审阅后应用。

## sync-drift-fleet.patch → `~/dotfiles/bin/sync-drift.py`
新增规则⑤:`check` 时读取 `~/.local/state/fleet-ops/drift.json`(hub 上由 `tools/drift_check.py` 每小时写出),把 warn/crit 级的清单漂移并入 drift-report;文件过期(>3h)也报。机器上没有该文件则跳过,所以在非 hub 机器上无副作用。

- 基于 2026-10-24 MBP 上的 `bin/sync-drift.py`(178 行)生成,`patch -p1 --dry-run` 验证可应用,补丁后 `ast.parse` 通过。
- 应用:`cd ~/dotfiles && patch -p1 < <本文件>`;回滚:`patch -R`。
- 为什么不直接改:MBP 的 dotfiles 与 origin 分叉(ahead 53)且有未提交的子模块改动,mini 上也有别人做到一半的暂存删除——不替他们提交。
