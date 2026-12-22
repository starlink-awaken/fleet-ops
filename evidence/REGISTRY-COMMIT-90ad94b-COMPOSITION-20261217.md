# 提交 90ad94b 的双来源构成说明（2026-12-17，append-only）

> 目的：如实登记 `90ad94b`（B1.5 name 规范化）在并发会话中混入他轨 B15 补登内容的事实，
> 便于未来审计按来源归属拆解，**不重写已推送历史**。

## 事实（C）

`90ad94b fix(registry): B1.5第一批name规范化...` 实际含两部分改动，来源不同：

| 部分 | 行范围（registry.toml） | 来源 | 授权依据 |
|---|---|---|---|
| B1.5 第一批 name 规范化 + updated_at | :25 `:208` `:333` | 本轨（创造者"E 按推荐"裁定） | world-genesis `evidence/b15-name-normalization-diff-20261217/B1.5-NAME-DIFF-20261217.md` 执行回执 |
| B15 未登记服务补登 5 组（+88 行） | :774-853 | 他轨（并发写入，11:38） | 创造者"补登 6 组"授权；依据 `evidence/b15-unregistered-verification-20261217/CLOSEOUT.md`；备份 `.bak-20261217T033809Z`（见 `d364033`） |

同批附带 inventory endpoint id 改名 1 行（`hosts.toml:1232`，本轨）+ generated 生成物（两来源混合反映）。

## 为何不拆分历史

- 提交 `90ad94b` 已随 `2c19df8`、`d364033` 推送至 `origin/main`。拆分需 reset/rebase + force push —— 破坏共享历史，违反 git 纪律（不 force push、不在共享树 reset）。
- 两部分内容均合法且已验证（B15 补登有授权声明与逐项实测 note；B1.5 改名经 `inventory_gen.py --check`、TOML 校验、旧名清零）。
- 结论：**保留历史原样**，以本文 + commit message 双处留痕说明粒度混合事实。后续如需按归属拆分，须创造者单独授权 rebase/force-push。

## 教训（已纳入工作纪律）

- `git add <file>` 暂存整文件；并发会话中他轨对同一文件的在途写入会被一并暂存。多轨共享文件提交前必须 `git diff` 复核暂存区内容归属，而非只看自己的改动。
- 本次正是该陷阱的复现（与 world-genesis 看板 `be1a944a` 误带他轨改动同源）。

## 证据链

- `git show 90ad94b --stat`：4 files changed, 89 insertions（其中 registry 88 行来自他轨补登，5 行来自 B1.5 改名/updated_at）。
- `git log --oneline`：90ad94b（混合）→ d364033（备份留底）→ 2c19df8（漂移回写），均已在 origin/main。

---

## 订正：拆分已执行（2026-12-17 追加，append-only，不改写上文）

> 创造者在本文件写入后**明确授权"拆分90ad94b提交"**。上文"为何不拆分/保留历史原样"是拆分前的时点判断，已被授权覆盖；"90ad94b 已在 origin/main"已失实。按 append-only 追加订正。

- **已拆分**：隔离 worktree 从父 `a149ffe` 重建，`90ad94b` 拆为两笔：
  - `4d602a7` — B1.5 第一批 name 规范化（registry 3 处 + inventory endpoint id + generated）
  - `83e0601` — B15 补登 5 组（批次注释 + 6 条 + updated_at，本轨）
  - 两笔合并 tree=`e7b6f936` 与原 `90ad94b` 逐字节相等；cherry-pick `d364033`/`2c19df8`/`b051b7b` 后最终 tree=`66d1b63a` 与原链相等，内容零损失；force-with-lease 推送。
- **当前链**（origin/main）：`a1e5b4d`(防漂移) ← `3841b71` ← `c24b046` ← `83e0601` ← `4d602a7` ← `a149ffe`。**`90ad94b` 与 `b051b7b` 已不在历史链**。
- **本文仍成立的部分**：§事实（双来源构成）、§教训（git add 整文件陷阱）、§证据链中 `git show 90ad94b --stat` 的历史读数——均描述拆分前既成事实，作为历史记录保留；旧提交对象仍可通过哈希读取（git 对象未删），仅不在 main 链上。
- **外部系统引用检查（2026-12-17）**：全盘搜索旧哈希 `90ad94b`/`b051b7b`——脚本/CI/hooks/配置/看板/LifeOS/Orca/Workspace **均无引用**；仅文书留痕引用，除本文与 world-genesis `REGISTRATION-CLOSEOUT.md`（已 §八订正）、memory 事件记录（准确）外无其他。无活跃引用需修复。
