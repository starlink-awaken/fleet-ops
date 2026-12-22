# 贡献与协作规范

本仓库为单主专有项目（见 [`LICENSE`](LICENSE)）。"贡献"主要是所有者本人及受其明确委托、在授权边界内工作的 Agent；不接受外部公开 PR。

## 开始之前

- **默认拒绝、首轮只读**：未经明确有效授权，不做生产变更、费用支出、对外发布、权限变更或跨信任域外发。
- **事实源唯一**：`inventory/hosts.toml` 是机器清单的唯一事实源；ssh 配置、Ansible 清单、看板节点均为生成物，禁止手写第二份。
- **每个东西只有一个写者**：生成物只由 `tools/inventory_gen.py` 写，运行时状态写 `~/.local/state/fleet-ops/`，不写进仓库。

## 标准开发循环

```sh
# 改 inventory/hosts.toml 后：
make gen        # 重新生成 generated/
make check      # 清单同步检查
make test       # 唯一测试入口
```

完整命令与架构见 [`README.md`](README.md) 和 [`docs/INDEX.md`](docs/INDEX.md)。

## 测试纪律（强制）

- `make test` 是本仓**唯一**测试入口，与 `.github/workflows/ci.yml` 两步逐字对应；改动命令必须同步改两处。
- **跑全套测试期间不得并发其他重活**（SSH 批量探测、curl 压测、编译等）。本仓基线：干净环境 194s / 1609 passed / 0 failed；并发负载下 384s / 1 failed。诊断见 `evidence/WATCHDOG-TIMEOUT-DIAGNOSIS-20261217.md`。
- **归因不能替代修复**："他轨问题""环境竞态""与本次改动无关"可写进报告，但不能作为收工理由；声称全绿前必须在零并发干净环境重跑全套。
- **先定位根因再动测试**：怀疑超时/竞态先做受控对照（干净基线 vs 故障负载 A/B），不直接调大 timeout 或跳过用例凑绿。

## 提交规范

- 未经要求不 `commit`、不 `push`；需要时用 Conventional Commits：`type(scope): 中文描述`。
- 不绕过钩子（`--no-verify` 等）；钩子失败就修根因。
- 并行任务用隔离 worktree，不在共享主树做 `reset` / `clean`。
- 重写已推送历史（rebase / force-push）需所有者**显式授权**，且必须在隔离 worktree 重建 + tree 哈希验等 + `force-with-lease` 推送。

## 安全

仓库里可以有什么、不能有什么，见 [`docs/SECURITY.md`](docs/SECURITY.md) 与顶层 [`SECURITY.md`](SECURITY.md)。发现疑似密钥泄露提醒所有者轮换，不打印、不提交密钥值。
