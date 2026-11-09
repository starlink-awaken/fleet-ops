# RUNBOOK 11｜源码、安装位、运行态漂移核查

- Read root `AGENTS.md/ARCHITECTURE.md`, `git rev-parse HEAD`, `git submodule status`, `git status --short`（只读）。
- 读取 `python3 bin/lib/repo_root.py --json`，明确 `code_root`, `state_root`, `install_root`；不要将仓库目录名或 GitHub main 当生产安装路径。
- 从实际 launchd/cron/systemd/PVE 运行进程读取可审计的启动配置/生效依赖文件/版本 hash；旧位仍在运行要单独标记。
- 读取 OMO native ledger / lease 状态的授权接口，确认写者数量和真实最后事件时间；compare snapshot/producer 生成时间、上游数据更新时间。
- 缺证据则 `UNKNOWN`；冲突则 `CONFLICT/STOP`，生成 ADR /修复候选而非擅自纠正生产。
